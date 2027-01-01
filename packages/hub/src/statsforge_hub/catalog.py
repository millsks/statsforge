"""What teams write about their tables and columns: descriptions, owners and how sensitive the data is.

Which tables and columns there are isn't kept here. That always comes from the data itself, with the access of whoever
asks. So nothing in the catalog can show someone a name that they couldn't see otherwise.
"""

from sqlalchemy import Column, DateTime, MetaData, String, Table, Text, create_engine, delete, insert, select, update

from .history import table_place
from .job_store import add_columns, now
from .settings import Team

FIELDS = ("description", "owner", "sensitivity")

metadata = MetaData()
ENTRIES = Table(
    "statsforge_catalog",
    metadata,
    Column("team", String(100), primary_key=True),
    Column("place", String(600), primary_key=True),  # where the table is, so a library can get another name
    Column("column", String(200), primary_key=True),  # in lowercase, and empty for the table itself
    Column("description", Text, nullable=False),
    Column("owner", String(255), nullable=False),
    Column("sensitivity", String(40), nullable=False),
    Column("changed_by", String(255), nullable=False),
    Column("changed", DateTime, nullable=False),
)


class CatalogStore:
    def __init__(self, url: str):
        options = {} if url.startswith("sqlite") else {"pool_size": 1, "max_overflow": 3}
        self.engine = create_engine(url, pool_pre_ping=True, **options)
        metadata.create_all(self.engine)
        add_columns(self.engine, metadata)

    def of(self, team: Team, library: str) -> list[dict]:
        """Everything that was written about one library."""
        start = table_place(team, library, "")
        # Places hold names that people chose, so signs such as % and _ mean only themselves.
        wanted = ENTRIES.c.team == team.key, ENTRIES.c.place.startswith(start, autoescape=True)
        with self.engine.connect() as connection:
            rows = connection.execute(select(ENTRIES).where(*wanted)).mappings()
            found = [dict(row) | {"table": row["place"][len(start) :]} for row in rows]
        # A folder inside this one belongs to another library.
        kept = ("table", "column", *FIELDS, "changed_by", "changed")
        return [{key: one[key] for key in kept} for one in found if "/" not in one["table"]]

    def write(self, team: Team, person: str, entries: list[dict]) -> int:
        """Change what is given and leave the rest. An entry without any text goes away. Returns how many changed."""
        changed = 0
        with self.engine.begin() as connection:
            for one in entries:
                key = {
                    "team": team.key,
                    "place": table_place(team, one["library"], one["table"]),
                    "column": one.get("column", "").lower(),
                }
                same = [ENTRIES.c[name] == value for name, value in key.items()]
                before = connection.execute(select(ENTRIES).where(*same)).mappings().first()
                old = {name: before[name] if before else "" for name in FIELDS}
                new = old | {name: one[name] for name in FIELDS if name in one}
                if new == old:
                    continue
                changed += 1
                about = new | {"changed_by": person, "changed": now()}
                if not any(new.values()):
                    connection.execute(delete(ENTRIES).where(*same))
                elif before:
                    connection.execute(update(ENTRIES).where(*same).values(**about))
                else:
                    connection.execute(insert(ENTRIES).values(**key, **about))
        return changed
