"""How results were made: what was read and saved, by which run or notebook, with which code and packages.

The data gateway tells the hub what it did itself. Sessions add what only they can know, such as SAS files and reports,
and those records say so. Nobody can change a record. PostgreSQL only stores them.
"""

import contextlib
import hashlib
import json
import logging
import zlib
from datetime import UTC, datetime, timedelta
from importlib.metadata import version

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    false,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from yaml import YAMLError

from .job_releases import lock_of, unpack
from .job_store import add_columns, now
from .package_lists import packages_of
from .settings import Settings, Team, storage_folder

log = logging.getLogger("statsforge.history")
PREFIX = "statsforge_history"  # the names of these tables start with this, so the hub's copy leaves them alone
JOB, BY_HAND = "job", "by hand"
READ, SAVE, REPORT = "read", "save", "report"
CHECK = "check"  # what a repeated run would have saved. Nothing was, so it never counts as how something was made.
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
    # What it takes to do a job's run again.
    Column("code_ref", String(64), nullable=False, server_default="", index=True),
    Column("bundled", Boolean, nullable=False, server_default=false()),  # all files of a release, and not one file
    Column("project", String(200), nullable=False, server_default=""),
    Column("parameters", Text, nullable=False, server_default="{}"),
    Column("time_zone", String(64), nullable=False, server_default=""),
    Column("claims", Text, nullable=False, server_default="[]"),
    Column("repeat_of", String(16), nullable=False, server_default="", index=True),
    Column("inputs", String(8), nullable=False, server_default=""),
    Column("packages", String(64), nullable=False, server_default="", index=True),  # exactly what was installed
)
CODE = Table(
    "statsforge_history_code",
    metadata,
    Column("ref", String(64), primary_key=True),  # its SHA-256, so the same code is kept once
    Column("content", LargeBinary, nullable=False),
)
PACKAGE_SETS = Table(
    "statsforge_history_package_sets",
    metadata,
    Column("ref", String(64), primary_key=True),  # its SHA-256, so the same packages are kept once
    Column("content", LargeBinary, nullable=False),  # a lock file, or what a session said is installed, compressed
)
PACKAGES = Table(
    "statsforge_history_packages",
    metadata,
    Column("ref", String(64), primary_key=True),
    Column("kind", String(8), primary_key=True),
    Column("name", String(200), primary_key=True, index=True),
    Column("version", String(200), nullable=False),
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
    Column("copy", String(64), nullable=False, server_default="", index=True),  # SHA-256 of what was read, if kept
    Column("rules", String(64), nullable=False, server_default=""),  # which data rules applied to that copy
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
        add_columns(self.engine, metadata)

    # --- Adding ---------------------------------------------------------------------

    def add(self, maker: dict, events: list[dict]):
        """Add what one maker did, in order. The first time decides what is known about it."""
        self.add_all([(maker, event) for event in events], [maker])

    def add_all(self, pairs: list[tuple[dict, dict]], makers=()):
        """The same for many makers, all or nothing. ``makers`` are kept even if they did nothing yet."""
        with self.engine.begin() as connection:
            makers = {maker["id"]: maker for maker in (*makers, *(maker for maker, _ in pairs))}
            known = set(connection.execute(select(MAKERS.c.id).where(MAKERS.c.id.in_(makers))).scalars())
            new = [{"created": now(), **maker} for key, maker in makers.items() if key not in known]
            for one in new:  # they don't all have the same fields
                # A session and the gateway can say at the same moment that the same program did something.
                with contextlib.suppress(IntegrityError), connection.begin_nested():
                    connection.execute(insert(MAKERS).values(**one))
            for maker, event in pairs:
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

    # --- Packages -------------------------------------------------------------------

    def used_packages(self, maker_id: str, content: bytes):
        """Remember exactly which packages a run has, once. Later code of the run can't change that."""
        try:
            packages = packages_of(content)
        except KeyError, TypeError, ValueError, AttributeError, YAMLError:
            log.warning("Can't read which packages the run %s has", maker_id)
            return
        ref = hashlib.sha256(content).hexdigest()
        with self.engine.begin() as connection:
            if connection.execute(select(PACKAGE_SETS.c.ref).where(PACKAGE_SETS.c.ref == ref)).first() is None:
                connection.execute(insert(PACKAGE_SETS).values(ref=ref, content=zlib.compress(content)))
                rows = {(one["kind"], one["name"][:200]): one["version"][:200] for one in packages}
                rows = [{"ref": ref, "kind": kind, "name": name, "version": rows[kind, name]} for kind, name in rows]
                if rows:
                    connection.execute(insert(PACKAGES), rows)
            mine = MAKERS.c.id == maker_id, MAKERS.c.packages == ""
            connection.execute(update(MAKERS).where(*mine).values(packages=ref))

    def packages_of(self, ref: str) -> bytes:
        with self.engine.connect() as connection:
            found = connection.execute(select(PACKAGE_SETS.c.content).where(PACKAGE_SETS.c.ref == ref)).scalar()
        return zlib.decompress(found) if found else b""

    def package_sets(self, since: datetime) -> list[dict]:
        """Each different set of packages that a job has used since then, with how often and when last."""
        about = MAKERS.c.team, MAKERS.c.job, MAKERS.c.packages
        counted = func.count().label("runs"), func.max(MAKERS.c.created).label("last")
        wanted = MAKERS.c.packages != "", MAKERS.c.created >= since
        query = select(*about, *counted).where(*wanted).group_by(*about).order_by(*about)
        with self.engine.connect() as connection:
            return [dict(row) for row in connection.execute(query).mappings()]

    def who_used(self, name: str, version: str = "") -> list[dict]:
        """Which jobs had a package, the latest first."""
        about = PACKAGES.c.name, PACKAGES.c.version, PACKAGES.c.kind, MAKERS.c.team, MAKERS.c.job
        last = func.max(MAKERS.c.created).label("last")
        counted = func.count().label("runs"), func.min(MAKERS.c.created).label("first"), last
        wanted = [PACKAGES.c.name == name, MAKERS.c.packages == PACKAGES.c.ref]
        wanted += [PACKAGES.c.version == version] if version else []
        query = select(*about, *counted).where(*wanted).group_by(*about).order_by(last.desc())
        with self.engine.connect() as connection:
            return [dict(row) for row in connection.execute(query).mappings()]

    # --- Doing a run again ----------------------------------------------------------

    def start(self, run: dict, release: dict | None, image: str):
        """Remember what this run runs, before it does anything."""
        code, bundled = (release["bundle"], True) if release else (run["code"] or b"", False)
        earlier = {}
        if run["repeat_of"]:
            earlier = self.maker(run["repeat_of"])
            bundled = earlier["bundled"]
        ref = earlier.get("code_ref") or hashlib.sha256(code).hexdigest()
        with self.engine.begin() as connection:
            if connection.execute(select(CODE.c.ref).where(CODE.c.ref == ref)).first() is None:
                connection.execute(insert(CODE).values(ref=ref, content=code))
        self.add(self.maker_of(run, release, image, earlier) | {"code_ref": ref, "bundled": bundled}, [])
        if run["lock_hash"] and (bundle := self.bundle_of(run["id"])):
            self.used_packages(run["id"], unpack(bundle)[lock_of(run["project"])])

    def maker_of(self, run: dict, release: dict | None, image: str, earlier: dict | None = None) -> dict:
        """What the hub itself knows about a run."""
        kept = (
            "team",
            "release",
            "code_hash",
            "lock_hash",
            "file",
            "due",
            "project",
            "time_zone",
            "repeat_of",
            "inputs",
        )
        where = release or earlier or {}
        return {name: run[name] for name in kept} | {
            "id": run["id"],
            "person": f"job:{run['team'].replace('/', ':')}",
            "kind": JOB,
            "job": run["job_name"],
            "pack": self.pack(run["pack"]),
            "commit": where.get("commit", ""),
            "source": where.get("source", ""),
            "image": image or "",
            "platform": version("statsforge-hub"),
            "parameters": json.dumps(run["parameters"]),
            "claims": json.dumps(sorted(run["claims"])),
            "about": "{}",
        }

    def pack(self, name: str) -> str:
        found = self.settings.packs.get(name)
        return f"{name} {found.version}" if found else name

    def maker(self, maker_id: str) -> dict:
        with self.engine.connect() as connection:
            return self._maker(connection, maker_id)

    def claims_of(self, maker_id: str) -> frozenset[str]:
        return frozenset(json.loads(self.maker(maker_id).get("claims", "[]")))

    def code_of(self, maker_id: str) -> bytes:
        with self.engine.connect() as connection:
            ref = select(MAKERS.c.code_ref).where(MAKERS.c.id == maker_id).scalar_subquery()
            return connection.execute(select(CODE.c.content).where(CODE.c.ref == ref)).scalar() or b""

    def bundle_of(self, maker_id: str) -> bytes:
        return self.code_of(maker_id) if self.maker(maker_id).get("bundled") else b""

    def reads_of(self, maker_id: str) -> list[dict]:
        """What a run read, for the gateway to give a repeated one the same."""
        wanted = EVENTS.c.maker == maker_id, EVENTS.c.kind == READ
        with self.engine.connect() as connection:
            return self._events(connection, *wanted, newest=False, most=10_000)

    def compare(self, repeat: dict) -> dict:
        """What was the same this time, and what wasn't. Fingerprints stay here."""
        with self.engine.connect() as connection:

            def done(maker, kind):
                wanted = EVENTS.c.maker == maker, EVENTS.c.kind == kind
                return self._events(connection, *wanted, newest=False, most=10_000)

            def read(maker, saved):
                """Without what a run saved itself and read again. That shows among what it saved."""
                since = {event["name"]: event["at"] for event in reversed(saved)}
                return [one for one in done(maker, READ) if one["name"] not in since or one["at"] < since[one["name"]]]

            earlier = self._maker(connection, repeat["repeat_of"])
            saves = done(repeat["repeat_of"], SAVE), [one for one in done(repeat["id"], CHECK) if not one["reported"]]
            reads = read(repeat["repeat_of"], saves[0]), read(repeat["id"], saves[1])
        return {
            "read": _side_by_side(*reads, lambda event: (event["name"], event["asked_hash"])),
            "saved": _side_by_side(*saves, lambda event: (event["name"],)),
            "earlier": earlier,
            "now": repeat,
        }

    def not_needed(self, team: Team, copies: list[str]) -> list[str]:
        """Copies that no record leads to any more, or that are older than the team has to keep them."""
        if not team.keep_inputs_days:  # turned off, which is no reason to delete what someone may still need
            return []
        with self.engine.connect() as connection:
            recent = EVENTS.c.last_at > now() - timedelta(days=team.keep_inputs_days)
            wanted = EVENTS.c.team == team.key, EVENTS.c.copy.in_(copies), recent
            needed = {row[0] for row in connection.execute(select(EVENTS.c.copy).where(*wanted).distinct())}
        return [copy for copy in copies if copy not in needed]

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
        with self.engine.begin() as connection:
            connection.execute(delete(CODE).where(CODE.c.ref.not_in(select(MAKERS.c.code_ref))))
            for table in (PACKAGES, PACKAGE_SETS):
                connection.execute(delete(table).where(table.c.ref.not_in(select(MAKERS.c.packages))))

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


def _side_by_side(earlier: list[dict], later: list[dict], key) -> list[dict]:
    """Pairs of what two runs did, in the order of the first. A run can do the same thing several times."""
    left, found = {}, []
    for event in later:
        left.setdefault(key(event), []).append(event)
    for event in earlier:
        others = left.get(key(event))
        other = others.pop(0) if others else None
        if other is None:
            result = "missing"
        elif other["fingerprint"] == event["fingerprint"]:
            result = "same"
        else:  # an earlier version can have worked them out in another way, and that says nothing about the data
            kinds = {one["fingerprint"].rpartition(":")[0] for one in (event, other)}
            result = "different" if len(kinds) == 1 else "unknown"
        rows = {"rows_then": event["rows"], "rows_now": other["rows"] if other else None}
        found.append({"name": event["name"], "result": result, **rows})
    extra = [event for events in left.values() for event in events]
    return found + [{"name": one["name"], "result": "new", "rows_then": None, "rows_now": one["rows"]} for one in extra]


def parse_moment(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC).replace(tzinfo=None)
