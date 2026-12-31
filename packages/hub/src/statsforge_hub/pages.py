"""Finished pages that teams publish for people who don't write code, and who may open them.

A page opens for its team. If the team shares it, it also opens for people whom the identity provider gives that team's
``viewer`` role, which opens shared pages and nothing else.
"""

import hashlib
import json
import zlib
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Integer,
    LargeBinary,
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

from .claims import VIEWER
from .job_store import add_columns, now
from .jobs import claims_in
from .settings import Settings, Team

MOST_SENT, MOST_SHOWN = 20 << 20, 60 << 20  # bytes, compressed and not
MOST_PAGES = 200  # of one team
LONGEST_TITLE = 200

metadata = MetaData()
PAGES = Table(
    "statsforge_pages",
    metadata,
    Column("team", String(100), primary_key=True),
    Column("name", String(40), primary_key=True),
    Column("title", String(LONGEST_TITLE), nullable=False),
    Column("content", LargeBinary, nullable=False),  # HTML, compressed with gzip
    Column("size", Integer, nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("claims", Text, nullable=False),  # what a reader needs besides access to the team's pages
    Column("shared", Boolean, nullable=False),
    Column("published_by", String(255), nullable=False),
    Column("job", String(40), nullable=False),  # empty if someone published it by hand
    Column("run", String(16), nullable=False),
    Column("created", DateTime, nullable=False),
    Column("updated", DateTime, nullable=False),
    Column("version", Integer, nullable=False),
)
ABOUT = [column for column in PAGES.columns if column.name != "content"]


class PageRefused(Exception):
    """The message is safe to show to whoever tried to publish it."""


@dataclass(frozen=True)
class Reader:
    """What someone may open, from the groups that the hub holds for them."""

    groups: frozenset[str]

    @classmethod
    def of(cls, user) -> Reader:
        return cls(frozenset(getattr(group, "name", group) for group in user.groups))

    @property
    def teams(self) -> set[str]:
        """The teams of which they may open at least some pages."""
        viewed = {group.removesuffix(f":{VIEWER}") for group in self.groups if group.endswith(f":{VIEWER}")}
        return {group for group in (*self.groups, *viewed) if "/" in group and ":" not in group}

    def may_open(self, page: dict) -> bool:
        belongs = page["team"] in self.groups
        invited = page["shared"] and f"{page['team']}:{VIEWER}" in self.groups
        return (belongs or invited) and self.missing(page) == []

    def missing(self, page: dict) -> list[str]:
        return sorted(page["claims"] - claims_in(self.groups))

    @property
    def only_reads(self) -> bool:
        """Whether pages are all that there is for them here."""
        belongs = any("/" in group and ":" not in group for group in self.groups)
        return not belongs and any(group.endswith(f":{VIEWER}") for group in self.groups)


def claims_needed(settings: Settings, team: Team, publisher: Iterable[str]) -> frozenset[str]:
    """Whoever published it may have seen what data rules hide from others, so readers need the same claims."""
    schemas = {one.get("schema") for one in team.libraries.values()}
    about_team = {claim for rule in settings.rules if rule.schema in schemas for claim in rule.claims}
    return frozenset(publisher) & about_team


def unpacked(content: bytes) -> bytes:
    """The page itself, unless it's too large. Something small can hold a lot."""
    if len(content) > MOST_SENT:
        raise PageRefused(f"The page is too large. The most is {MOST_SENT >> 20} MB, compressed.")
    try:
        reader = zlib.decompressobj(wbits=31)
        page = reader.decompress(content, MOST_SHOWN)
        whole = reader.eof and not reader.unused_data
        page.decode("utf-8")
    except zlib.error, UnicodeDecodeError:
        raise PageRefused("That isn't a page.") from None
    if not whole:
        raise PageRefused(f"The page is too large. The most is {MOST_SHOWN >> 20} MB.")
    if not page.strip():
        raise PageRefused("The page is empty.")
    return page


class PageStore:
    def __init__(self, url: str):
        options = {} if url.startswith("sqlite") else {"pool_size": 1, "max_overflow": 3}
        self.engine = create_engine(url, pool_pre_ping=True, **options)
        metadata.create_all(self.engine)
        add_columns(self.engine, metadata)

    def publish(self, team: str, name: str, content: bytes, *, title: str, claims, shared: bool | None, **by) -> dict:
        """Add a page, or replace it at the same address. ``shared`` None leaves that as it is."""
        page = unpacked(content)
        values = {"title": title, "content": content, "size": len(page), "claims": json.dumps(sorted(claims))}
        values |= {"fingerprint": hashlib.sha256(page).hexdigest(), "updated": now(), **by}
        if shared is not None:
            values["shared"] = shared
        same = PAGES.c.team == team, PAGES.c.name == name
        with self.engine.begin() as connection:
            if not connection.execute(
                update(PAGES).where(*same).values(version=PAGES.c.version + 1, **values)
            ).rowcount:
                count = select(func.count()).select_from(PAGES).where(PAGES.c.team == team)
                if connection.execute(count).scalar() >= MOST_PAGES:
                    raise PageRefused(f"The team has {MOST_PAGES} pages, which is the most. Take one down first.")
                first = {"team": team, "name": name, "created": values["updated"], "version": 1, "shared": False}
                connection.execute(insert(PAGES).values(**first | values))
        return self.about(team, name)

    def about(self, team: str, name: str) -> dict | None:
        found = self._list(PAGES.c.team == team, PAGES.c.name == name)
        return found[0] if found else None

    def of(self, teams: Iterable[str]) -> list[dict]:
        return self._list(PAGES.c.team.in_(list(teams)))

    def _list(self, *wanted) -> list[dict]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(*ABOUT).where(*wanted).order_by(PAGES.c.team, PAGES.c.title)).mappings()
            return [dict(row) | {"claims": frozenset(json.loads(row["claims"]))} for row in rows]

    def content(self, team: str, name: str, version: int) -> bytes | None:
        """None if it has been replaced since someone was allowed to open it."""
        same = PAGES.c.team == team, PAGES.c.name == name, PAGES.c.version == version
        with self.engine.connect() as connection:
            return connection.execute(select(PAGES.c.content).where(*same)).scalar()

    def share(self, team: str, name: str, shared: bool) -> bool:
        with self.engine.begin() as connection:
            same = PAGES.c.team == team, PAGES.c.name == name
            return bool(connection.execute(update(PAGES).where(*same).values(shared=shared)).rowcount)

    def take_down(self, team: str, name: str) -> bool:
        with self.engine.begin() as connection:
            return bool(connection.execute(delete(PAGES).where(PAGES.c.team == team, PAGES.c.name == name)).rowcount)
