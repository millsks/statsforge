"""Upgrade the hub's database from the JupyterHub before this one, then go back to it."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("psycopg2", reason="the hub doesn't run on Windows")

from jupyterhub import orm
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from statsforge_hub import database
from statsforge_hub.dburl import HubDatabaseError, in_schema

ROOT = Path(__file__).parents[3]
EARLIER = ROOT / ".pixi" / "envs" / "previous-hub" / "bin" / "python"

# What an earlier hub leaves behind: Ana with a session, and Ben without one.
FILL = """
import json, sys
from jupyterhub import orm
url = sys.argv[1]
db = orm.new_session_factory(url)()
ana, ben = orm.User(name="ana"), orm.User(name="ben")
team = orm.Group(name="retail-banking/fraud-analytics", users=[ana])
session = orm.Spawner(name="", user=ana, server=orm.Server(), state={"pod_name": "session-ana"})
db.add_all([ana, ben, team, session, orm.OAuthClient(identifier="jupyterhub")])
db.commit()
print(json.dumps(ana.new_api_token()))
"""
LOOK = """
import json, sys
from sqlalchemy import create_engine
from jupyterhub import orm
url, token = sys.argv[1:]
orm.check_db_revision(create_engine(url))  # what the hub does first
db = orm.new_session_factory(url)()
found = orm.APIToken.find(db, token)
users = {user.name: [group.name for group in user.groups] for user in db.query(orm.User)}
db.add(orm.User(name="new"))  # its number has to follow the others
db.commit()
states = [spawner.state for spawner in db.query(orm.Spawner)]
print(json.dumps([found.user.name if found else None, users, states]))
"""


def earlier(*arguments, **options):
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "packages/hub/src")}
    environment["PATH"] = f"{EARLIER.parent}{os.pathsep}{environment['PATH']}"
    return subprocess.run(
        [EARLIER, *arguments], capture_output=True, text=True, env={**environment, **options.get("env", {})}
    )


@pytest.fixture
def url(hub_database_url):
    address = in_schema(hub_database_url, "statsforge")
    engine = create_engine(address)
    with engine.begin() as connection:
        for name in inspect(connection).get_table_names():
            connection.execute(text(f'DROP TABLE "{name}" CASCADE'))
    engine.dispose()
    return address


@pytest.fixture
def old(url):
    """A database that the earlier hub made, and a token that Ana's session holds."""
    if not EARLIER.exists():
        pytest.skip("needs `pixi install -e previous-hub`")
    made = earlier("-c", FILL, url)
    assert made.returncode == 0, made.stderr
    return json.loads(made.stdout)


@pytest.fixture
def command(url, tmp_path):
    """Run the module's own command with either version."""
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "hub-database-password").write_text("write pw")
    parts = make_url(url)
    address = f"postgresql://{parts.username}@{parts.host}:{parts.port}/{parts.database}"
    settings = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    changed = []
    for line in settings.splitlines():
        changed.append(f'database_url = "{address}"' if line.startswith("database_url") else line)
    (tmp_path / "statsforge.toml").write_text("\n".join(changed), encoding="utf-8")
    (tmp_path / "packs").symlink_to(ROOT / "packs")
    environment = {"STATSFORGE_SETTINGS": str(tmp_path / "statsforge.toml"), "STATSFORGE_SECRETS": str(secrets)}

    def run(*arguments, version="this"):
        line = ["-m", "statsforge_hub.database", *arguments]
        if version == "earlier":
            return earlier(*line, env=environment)
        return subprocess.run(
            [sys.executable, *line], capture_output=True, text=True, env={**os.environ, **environment}
        )

    return run


UPGRADE = """
import logging, sys
from jupyterhub import dbutil
from statsforge_hub.database import before_start
before_start(sys.argv[1])
dbutil.upgrade_if_needed(sys.argv[1], log=logging.getLogger())
"""


def upgrade(url):
    """What the hub does when it starts. JupyterHub leaves its connection open, so this has a process of its own."""
    subprocess.run([sys.executable, "-c", UPGRADE, url], check=True)


def look(url):
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return database.status(connection), set(inspect(connection).get_table_names())
    finally:
        engine.dispose()


def users(url):
    db = orm.new_session_factory(url)()
    try:
        return {user.name for user in db.query(orm.User)}
    finally:
        db.close()
        db.get_bind().dispose()


def test_an_upgrade_and_the_way_back(url, old, command):
    assert "copies it, then upgrades it" in command("status").stdout
    upgrade(url)
    found, _ = look(url)
    assert found.revision == found.wanted and found.copy.upgraded_to == found.wanted
    assert users(url) == {"ana", "ben"}
    assert "fits this version" in command("status").stdout

    # Someone signs in and starts a session before the problem is noticed.
    db = orm.new_session_factory(url)()
    db.add(orm.Spawner(name="extra", user=orm.User(name="cam"), server=orm.Server()))
    db.commit()

    refused = command("restore")
    assert refused.returncode == 1 and "already fits this version" in refused.stderr
    said = command("status", version="earlier")
    assert "newer version" in said.stdout and "restore" in said.stdout
    refused = command("restore", version="earlier")
    assert refused.returncode == 1 and "Stop Statsforge first" in refused.stderr
    db.close()
    db.get_bind().dispose()

    back = command("restore", version="earlier")
    assert (back.returncode, back.stderr) == (0, "")
    assert back.stdout.strip().endswith("no longer knows about: cam/extra")
    seen = earlier("-c", LOOK, url, old)
    assert seen.returncode == 0, seen.stderr
    team = ["retail-banking/fraud-analytics"]
    assert json.loads(seen.stdout) == ["ana", {"ana": team, "ben": []}, [{"pod_name": "session-ana"}]]
    found, tables = look(url)
    assert found.copy is None and not any(name.startswith(database.COPY) for name in tables)

    # Trying again makes a new copy, with what happened since.
    upgrade(url)
    assert users(url) == {"ana", "ben", "new"}
    assert look(url)[0].copy is not None


def test_the_earlier_hub_says_what_to_do(url, old):
    upgrade(url)
    code = "import sys; from statsforge_hub.database import before_start; before_start(sys.argv[1])"
    stopped = earlier("-c", code, url)
    assert "HubDatabaseError" in stopped.stderr and "python -m statsforge_hub.database restore" in stopped.stderr


def test_an_upgrade_that_stopped_halfway_keeps_the_first_copy(url, old):
    database.before_start(url)
    first = look(url)[0].copy
    # The hub was stopped after one of several steps.
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = 'be8ecf03ddac'"))
    engine.dispose()
    database.before_start(url)
    assert look(url)[0].copy == first


def test_tables_of_the_newer_version_go_and_others_stay(url, old, command):
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE notes AS SELECT 'keep me' AS note"))
    upgrade(url)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE only_in_newer (user_id int REFERENCES users)"))
    engine.dispose()
    assert command("restore", version="earlier").returncode == 0
    tables = look(url)[1]
    assert "notes" in tables and "only_in_newer" not in tables


def test_a_new_or_current_database_isnt_copied(url):
    database.before_start(url)
    assert look(url)[1] == set()
    orm.new_session_factory(url)
    database.before_start(url)
    found, tables = look(url)
    assert found.copy is None and database.COPY not in tables
    with pytest.raises(HubDatabaseError, match="no copy"):
        database.restore(url)


def test_a_failed_copy_changes_nothing_and_stops_the_hub(url, old, monkeypatch):
    monkeypatch.setattr(database, "_copy_of", lambda connection, name: "nowhere.at_all")
    before = look(url)
    with pytest.raises(Exception, match="nowhere"):
        database.before_start(url)
    assert look(url) == before


def test_the_command_explains_problems(command, tmp_path):
    (tmp_path / "secrets" / "hub-database-password").unlink()
    done = command("status")
    assert done.returncode == 1 and "hub-database-password" in done.stderr and "Traceback" not in done.stderr
