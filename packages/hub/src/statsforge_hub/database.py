"""Keep a copy of the hub's records before JupyterHub upgrades them, so the earlier version can be put back.

JupyterHub upgrades its own tables when it starts, and an earlier one can't use them after that. The hub therefore
copies its tables first, inside the same schema. To go back, stop Statsforge and run this with the earlier image:

    python -m statsforge_hub.database restore

``status`` shows what is there, and changes nothing.
"""

import argparse
import json
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import jupyterhub
from alembic.script import ScriptDirectory
from jupyterhub import orm
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import OperationalError

from . import logs
from .dburl import HubDatabaseError, check_schema, in_schema, with_password
from .job_store import PREFIX as JOB_TABLES
from .secretfiles import SecretError, SecretFiles
from .settings import load_settings

COPY = "statsforge_copy"  # says what the copy is. The name of each copied table starts with this too.
OUR_TABLES = (
    JOB_TABLES,
    "statsforge_git",
    "statsforge_history",
    "statsforge_usage",
    "statsforge_pages",
    "statsforge_program",
    "statsforge_catalog",
)  # what JupyterHub doesn't know
_LOCK = 7_402_118_365  # any number that nothing else in this database uses


@dataclass(frozen=True)
class Copy:
    revision: str  # of the tables, in JupyterHub's own numbering
    upgraded_to: str
    upgraded_for: str  # the version of JupyterHub that needed the upgrade
    made: datetime
    tables: tuple[str, ...]


@dataclass(frozen=True)
class Status:
    revision: str | None  # None for an empty database
    wanted: str
    known: bool  # False when a newer JupyterHub has upgraded it
    copy: Copy | None

    @property
    def can_go_back(self) -> bool:
        return self.copy is not None and self.copy.revision == self.wanted != self.revision

    def __str__(self) -> str:
        ours = f"JupyterHub {jupyterhub.__version__}"
        if self.revision is None:
            said = ["The database is empty. The hub makes its tables when it starts."]
        elif self.revision == self.wanted:
            said = [f"The database fits this version, which has {ours}."]
        elif self.known:
            said = ["The database is from an earlier version. The hub copies it, then upgrades it, when it starts."]
        else:
            said = [f"The database was upgraded for a newer version, and this one, with {ours}, can't use it."]
        if self.copy:
            said.append(f"There is a copy from {self.copy.made:%Y-%m-%d %H:%M} UTC, before the upgrade.")
        if self.can_go_back:
            said.append("To go back to it, stop Statsforge and run: python -m statsforge_hub.database restore")
        elif not self.known:
            said.append("Use the newer version, or restore your own backup.")
        return "\n".join(said)


def status(connection: Connection) -> Status:
    scripts = ScriptDirectory(str(Path(jupyterhub.__file__).parent / "alembic"))
    tables, wanted = _tables(connection), scripts.get_current_head()
    revision = copy = None
    if "alembic_version" in tables:
        revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    if COPY in tables:
        *about, names = connection.execute(
            text(f"SELECT revision, upgraded_to, upgraded_for, made, tables FROM {COPY}")  # noqa: S608
        ).one()
        copy = Copy(*about, tuple(json.loads(names)))
    known = revision is None or any(script.revision == revision for script in scripts.walk_revisions())
    return Status(revision, wanted, known, copy)


def before_start(url: str):
    """Copy the tables if this version is about to upgrade them. Refuse to start on a newer version's tables."""
    if make_url(url).get_backend_name() != "postgresql":
        return
    with alone(url) as connection:
        found = status(connection)
        if not found.known:
            raise HubDatabaseError(str(found))
        if found.revision in (None, found.wanted):
            return
        if found.copy and found.copy.upgraded_to == found.wanted:
            # The last upgrade stopped halfway. This copy is the one from before it, so it has to stay.
            logs.say("Continuing an upgrade of the hub's database that didn't finish.")
            return
        _make_copy(connection, found)
    logs.say("Copied the hub's tables before upgrading them. See docs/guides/upgrade.md to go back.")


def restore(url: str, force: bool = False) -> list[str]:
    """Put the copy back, with the version that it was made from. Returns the sessions it knows nothing about."""
    with alone(url) as connection:
        found = status(connection)
        if found.copy is None:
            raise HubDatabaseError("There is no copy to go back to.")
        if found.revision == found.wanted:
            raise HubDatabaseError("The database already fits this version. Nothing was changed.")
        if not found.can_go_back:
            raise HubDatabaseError("The copy fits another version. Run this with the image from before the upgrade.")
        others = 0 if force else _others(connection)
        if others:
            raise HubDatabaseError(
                f"The hub's database user has {others} open connections. Stop Statsforge first. If something else "
                "uses that user, such as a connection pool, add --force."
            )
        newer = _sessions(connection, "") - _sessions(connection, f"{COPY}_")
        _put_back(connection, found.copy)
    return sorted(newer)


def _others(connection: Connection) -> int:
    """How many other connections the hub's user has. One that is just closing gets a few seconds."""
    count = text(
        "SELECT count(*) FROM pg_stat_activity WHERE usename = current_user "
        "AND datname = current_database() AND pid <> pg_backend_pid()"
    )
    for _ in range(10):
        if not (others := connection.execute(count).scalar()):
            break
        time.sleep(0.5)
        connection.execute(text("SELECT pg_stat_clear_snapshot()"))
    return others


def _make_copy(connection: Connection, found: Status):
    _drop_copy(connection)
    tables = _tables(connection)
    for name in tables:
        connection.execute(text(f"CREATE TABLE {_copy_of(connection, name)} AS TABLE {_quoted(connection, name)}"))
    columns = "revision text, upgraded_to text, upgraded_for text, made timestamp, tables text"
    connection.execute(text(f"CREATE TABLE {COPY} ({columns})"))
    connection.execute(
        text(f"INSERT INTO {COPY} VALUES (:revision, :wanted, :version, now() AT TIME ZONE 'UTC', :tables)"),  # noqa: S608
        {
            "revision": found.revision,
            "wanted": found.wanted,
            "version": jupyterhub.__version__,
            "tables": json.dumps(tables),
        },
    )


def _put_back(connection: Connection, copy: Copy):
    ours = orm.Base.metadata.sorted_tables
    known = {table.name for table in ours} | {"alembic_version"}
    # Whatever wasn't there before belongs to the newer version. Anything else that isn't the hub's stays.
    dropped = [name for name in _tables(connection) if name in known or name not in copy.tables and not _is_copy(name)]
    connection.execute(text(f"DROP TABLE {', '.join(_quoted(connection, name) for name in dropped)}"))
    orm.Base.metadata.create_all(connection)
    connection.execute(text("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)"))
    for name in (*(table.name for table in ours), "alembic_version"):
        if name not in copy.tables:
            continue
        saved = {column["name"] for column in inspect(connection).get_columns(f"{COPY}_{name}")}
        columns = [column["name"] for column in inspect(connection).get_columns(name) if column["name"] in saved]
        listed, table = ", ".join(_quoted(connection, column) for column in columns), _quoted(connection, name)
        connection.execute(
            text(f"INSERT INTO {table} ({listed}) SELECT {listed} FROM {_copy_of(connection, name)}")  # noqa: S608
        )
        if "id" in columns:
            # New rows continue after the highest number.
            connection.execute(
                text(f"SELECT setval(pg_get_serial_sequence(:table, 'id'), max(id)) FROM {table} HAVING max(id) > 0"),  # noqa: S608
                {"table": table},
            )
    _drop_copy(connection)


def _sessions(connection: Connection, prefix: str) -> set[str]:
    """Who had a running session, and its name."""
    users, spawners = f"{prefix}users", f"{prefix}spawners"
    rows = connection.execute(
        text(
            f"SELECT u.name, s.name FROM {spawners} s JOIN {users} u ON u.id = s.user_id "  # noqa: S608
            "WHERE s.server_id IS NOT NULL"
        )
    )
    return {f"{user}/{name}".rstrip("/") for user, name in rows}


def _drop_copy(connection: Connection):
    for name in inspect(connection).get_table_names():
        if _is_copy(name):
            connection.execute(text(f"DROP TABLE {_quoted(connection, name)}"))


def _is_copy(name: str) -> bool:
    return name == COPY or name.startswith(f"{COPY}_")


def _tables(connection: Connection) -> list[str]:
    """JupyterHub's tables, and the one that describes the copy. Ours never change with JupyterHub."""
    names = inspect(connection).get_table_names()
    return [name for name in names if name == COPY or not (_is_copy(name) or name.startswith(OUR_TABLES))]


def _quoted(connection: Connection, name: str) -> str:
    return connection.dialect.identifier_preparer.quote(name)


def _copy_of(connection: Connection, name: str) -> str:
    return _quoted(connection, f"{COPY}_{name}")


@contextmanager
def alone(url: str) -> Iterator[Connection]:
    """One transaction, which nothing else here can overlap. If it fails, nothing has changed."""
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": _LOCK})
            yield connection
    finally:
        engine.dispose()


def hub_address(settings, secrets: SecretFiles) -> str:
    """The hub's database, with its password, pointed at the hub's schema."""
    address = settings.hub["database_url"]
    if not address:
        raise SecretError("Set hub.database_url in the settings file.")
    url = with_password(address, lambda: secrets.get("hub-database-password"))
    return in_schema(url, settings.hub["db_schema"])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m statsforge_hub.database", description="Look after the database.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="show which version the hub's tables fit, and whether there is a copy")
    back = commands.add_parser("restore", help="go back to the copy from before the last upgrade")
    back.add_argument("--force", action="store_true", help="even if the hub's user has other connections")
    options = parser.parse_args(argv)
    try:
        settings = load_settings(os.environ.get("STATSFORGE_SETTINGS", "statsforge.toml"))
        url = hub_address(settings, SecretFiles.for_command(settings.path))
        if make_url(url).get_backend_name() != "postgresql":
            raise HubDatabaseError("This is only for PostgreSQL.")
        check_schema(url, settings.hub["db_schema"])
        if options.command == "status":
            with alone(url) as connection:
                print(status(connection))
            return 0
        newer = restore(url, options.force)
    except FileNotFoundError as error:
        print(f"There is no settings file at {error.filename}.", file=sys.stderr)
        return 1
    except (HubDatabaseError, SecretError, ValueError) as error:  # ValueError is a mistake in the settings
        print(error, file=sys.stderr)
        return 1
    except OperationalError as error:
        print(f"The database isn't answering, or refused the sign-in: {error.orig}", file=sys.stderr)
        return 1
    print("The hub's database is back to how it was before the upgrade. Start the earlier version now.")
    if newer:
        print(f"Sessions started since then, which the hub no longer knows about: {', '.join(newer)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
