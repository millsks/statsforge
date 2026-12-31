"""How results were made: what was read and saved, by which run or notebook, with which code and packages.

The data gateway tells the hub what it did itself. Sessions add what only they can know, such as SAS files and reports,
and those records say so. Nobody can change a record. PostgreSQL only stores them.
"""

import hashlib
import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    func,
    insert,
    select,
    update,
)

from .job_store import now
from .settings import Settings, Team, storage_folder

PREFIX = "statsforge_history"  # the names of these tables start with this, so the hub's copy leaves them alone
JOB, BY_HAND = "job", "by hand"
READ, SAVE, REPORT = "read", "save", "report"
KINDS = (READ, SAVE, REPORT)
MOST_SHOWN = 50

metadata = MetaData()
MAKERS = Table(
    "statsforge_history_makers",
    metadata,
    Column("id", String(16), primary_key=True),  # of a job, its run's
    Column("team", String(100), nullable=False, index=True),
    Column("person", String(255), nullable=False),
    Column("kind", String(12), nullable=False),
    Column("created", DateTime, nullable=False),
    # What the hub knows itself.
    Column("job", String(40), nullable=False),
    Column("due", DateTime),
    Column("release", String(100), nullable=False),
    Column("commit", String(64), nullable=False),
    Column("source", String(500), nullable=False),
    Column("code_hash", String(64), nullable=False),
    Column("lock_hash", String(64), nullable=False),
    Column("pack", String(100), nullable=False),  # with its version
    Column("image", String(500), nullable=False),
    Column("platform", String(40), nullable=False),  # the version of Statsforge
    # The notebook or program. For a job the hub knows it, and otherwise the session says so.
    Column("file", String(500), nullable=False),
    Column("about", Text, nullable=False),
)
EVENTS = Table(
    "statsforge_history_events",
    metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True),
    Column("maker", String(16), nullable=False, index=True),
    Column("team", String(100), nullable=False),
    Column("kind", String(12), nullable=False),
    Column("place", String(700), nullable=False),  # the schema or folder and the table, whatever a team calls it
    Column("name", String(500), nullable=False),  # what the team calls it
    Column("asked", Text, nullable=False),
    Column("asked_hash", String(32), nullable=False),
    Column("rows", BigInteger),
    Column("fingerprint", String(100), nullable=False),
    Column("limited", Boolean, nullable=False),  # by a data rule, so others may see more
    Column("reported", Boolean, nullable=False),  # by the session, and not seen by the gateway
    Column("at", DateTime, nullable=False),
    Column("last_at", DateTime, nullable=False),
    Column("times", Integer, nullable=False),
    Index("statsforge_history_by_place", "team", "place", "id"),
    Index("statsforge_history_by_fingerprint", "team", "fingerprint"),
)


def table_place(team: Team, library: str, table: str) -> str:
    found = team.libraries.get(library)
    if not found:
        return f"unknown:{library}/{table.lower()}"
    if found["kind"] == "postgres":
        return f"postgres:{found['schema']}/{table.lower()}"
    if found["kind"] == "s3":
        return f"s3:{storage_folder(found)}/{table.lower()}"
    return f"sas:{found.get('path') or found.get('claim')}/{table.lower()}"


def by_hand_id(team: str, person: str, server: str, started: str, program: str) -> str:
    """One for each program or notebook in a session, so what one of them read says nothing about another."""
    parts = json.dumps([team, person, server, started, program])
    return hashlib.sha256(parts.encode()).hexdigest()[:16]


class HistoryStore:
    def __init__(self, url: str, settings: Settings):
        self.settings = settings
        options = {} if url.startswith("sqlite") else {"pool_size": 2, "max_overflow": 2}
        self.engine = create_engine(url, pool_pre_ping=True, **options)
        metadata.create_all(self.engine)

    # --- Adding ---------------------------------------------------------------------

    def add(self, maker: dict, events: list[dict]):
        """Add what one maker did, in order. The first time decides what is known about it."""
        with self.engine.begin() as connection:
            if connection.execute(select(MAKERS.c.id).where(MAKERS.c.id == maker["id"])).first() is None:
                connection.execute(insert(MAKERS).values(created=now(), **maker))
            for event in events:
                self._add(connection, maker, event)

    @staticmethod
    def _add(connection, maker: dict, event: dict):
        # The gateway says when a read began and a save was done. Its message can come after one from the session.
        moment = event.get("at") or now()
        values = event | {"at": moment, "last_at": moment, "times": 1} | {"maker": maker["id"], "team": maker["team"]}
        if event["kind"] == READ:  # a notebook may read the same thing a hundred times
            same = [EVENTS.c[name] == values[name] for name in ("maker", "kind", "place", "asked_hash", "fingerprint")]
            again = update(EVENTS).where(*same).values(last_at=moment, times=EVENTS.c.times + 1)
            if connection.execute(again).rowcount:
                return
        connection.execute(insert(EVENTS).values(**values))

    def describe(self, maker_id: str, team: str, file: str, about: dict):
        """What a session says about its own notebook or program, once. The hub's own records of jobs stay."""
        wanted = MAKERS.c.id == maker_id, MAKERS.c.team == team, MAKERS.c.kind == BY_HAND, MAKERS.c.file == ""
        with self.engine.begin() as connection:
            connection.execute(update(MAKERS).where(*wanted).values(file=file[:500], about=json.dumps(about)))

    def forget_old(self):
        """Delete records that are older than a team's settings say. Usually none, because 0 keeps them."""
        for organization in self.settings.organizations.values():
            for team in organization.teams.values():
                if not team.history_days:
                    continue
                old = now() - timedelta(days=team.history_days)
                with self.engine.begin() as connection:
                    mine = EVENTS.c.team == team.key
                    connection.execute(delete(EVENTS).where(mine, EVENTS.c.last_at < old))
                    used = select(EVENTS.c.maker).where(mine)
                    gone = MAKERS.c.team == team.key, MAKERS.c.created < old, MAKERS.c.id.not_in(used)
                    connection.execute(delete(MAKERS).where(*gone))

    # --- Looking --------------------------------------------------------------------

    def _events(self, connection, *wanted, newest=True, most=MOST_SHOWN) -> list[dict]:
        order = (EVENTS.c.at.desc(), EVENTS.c.id.desc()) if newest else (EVENTS.c.at, EVENTS.c.id)
        return [
            dict(row)
            for row in connection.execute(select(EVENTS).where(*wanted).order_by(*order).limit(most)).mappings()
        ]

    def _maker(self, connection, maker_id: str) -> dict:
        found = connection.execute(select(MAKERS).where(MAKERS.c.id == maker_id)).mappings().first()
        return dict(found) if found else {}

    def _read_before(self, connection, event: dict) -> list[dict]:
        """What the maker had read when it saved this. For each read, whether that has been saved again since."""
        wanted = EVENTS.c.maker == event["maker"], EVENTS.c.kind == READ, EVENTS.c.at <= event["at"]
        found = {}
        for read in self._events(connection, *wanted, newest=False, most=1000):
            before = found.get(read["place"])
            found[read["place"]] = read if before is None else before | {"parts": before.get("parts", 1) + 1}
        for read in found.values():
            mine = EVENTS.c.team == event["team"], EVENTS.c.place == read["place"], EVENTS.c.kind == SAVE
            later = select(func.count()).select_from(EVENTS).where(*mine, EVENTS.c.at > read["at"])
            read["saved_since"] = connection.execute(later).scalar()
        return list(found.values())

    def made(self, team: str, *, place: str = "", fingerprint: str = "", maker: str = "", most: int = 10) -> list[dict]:
        """How something was made, the newest first: a table, a file with this content, or whatever one run saved."""
        wanted = [EVENTS.c.team == team, EVENTS.c.kind.in_((SAVE, REPORT))]
        wanted += [EVENTS.c.place == place] if place else []
        wanted += [EVENTS.c.fingerprint == fingerprint] if fingerprint else []
        wanted += [EVENTS.c.maker == maker] if maker else []
        with self.engine.connect() as connection:
            return [
                event | {"by": self._maker(connection, event["maker"]), "read": self._read_before(connection, event)}
                for event in self._events(connection, *wanted, most=most)
            ]

    def used(self, team: str, place: str) -> list[dict]:
        """What was made by whoever had read this before. Someone who only looked at it isn't listed."""
        with self.engine.connect() as connection:
            reads = self._events(
                connection, EVENTS.c.team == team, EVENTS.c.place == place, EVENTS.c.kind == READ, most=500
            )
            first = {}
            for read in reads:
                first[read["maker"]] = min(read["at"], first.get(read["maker"], read["at"]))
            found = {}
            for maker, start in first.items():
                wanted = EVENTS.c.maker == maker, EVENTS.c.kind.in_((SAVE, REPORT)), EVENTS.c.at >= start
                for event in self._events(connection, *wanted, EVENTS.c.place != place):
                    before = found.get(event["place"])
                    if before is None or before["at"] < event["at"]:
                        found[event["place"]] = event | {"by": self._maker(connection, maker)}
            return sorted(found.values(), key=lambda event: event["at"], reverse=True)[:MOST_SHOWN]


def parse_moment(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC).replace(tzinfo=None)
