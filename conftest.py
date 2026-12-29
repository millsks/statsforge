"""A real PostgreSQL 17 for tests: `pixi install -e postgres17`, or set STATSFORGE_TEST_POSTGRES_URL."""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

WINDOWS = sys.platform == "win32"
BIN = Path(__file__).parent / ".pixi/envs/postgres17" / ("Library/bin" if WINDOWS else "bin")
EXE = ".exe" if WINDOWS else ""

SETUP = """
DROP SCHEMA IF EXISTS statsforge CASCADE; DROP SCHEMA IF EXISTS fraud CASCADE; DROP SCHEMA IF EXISTS credit CASCADE;
DO $$ BEGIN CREATE ROLE sf_read LOGIN PASSWORD 'read pw'; EXCEPTION WHEN duplicate_object THEN END $$;
DO $$ BEGIN CREATE ROLE sf_write LOGIN PASSWORD 'write pw'; EXCEPTION WHEN duplicate_object THEN END $$;
CREATE SCHEMA fraud; CREATE SCHEMA credit;
-- The hub's own tables share the database. The read role gets no access to them.
CREATE SCHEMA statsforge; GRANT USAGE, CREATE ON SCHEMA statsforge TO sf_write;
CREATE TABLE fraud."Alerts" (id int, amount numeric(10,2), region text, opened date, seen timestamptz, extra jsonb);
COMMENT ON COLUMN fraud."Alerts".amount IS 'Amount in dollars';
INSERT INTO fraud."Alerts" VALUES (1, 120.50, 'EAST', '2026-01-05', '2026-01-05 10:00+00', '{"a": 1}'),
  (2, 980, NULL, NULL, NULL, NULL), (3, 43.25, 'EAST', '2026-02-01', now(), NULL);
-- Account 4 has a number stored the way SAS stores it, and the last two rows are easy to get wrong.
CREATE TABLE fraud.customers
  (id int, account text, card float8, number numeric(20,2), region text, balance int, ssn text);
COMMENT ON COLUMN fraud.customers.ssn IS 'Social security number';
INSERT INTO fraud.customers VALUES (1, '1111222233334444', 4000123412341234, 1234567890, 'EAST', 100, 'a'),
  (2, '5555666677778888', 5000, 12345678.50, 'WEST', 9000, 'b'), (3, '9999', NULL, 5, 'EAST', 300, 'c'),
  (4, NULL, 'NaN', NULL, NULL, 40000, 'd'), (5, '12345678', 1e300, 0, 'NORTH', 5, NULL);
CREATE TABLE credit.accounts (id int, balance float8); INSERT INTO credit.accounts VALUES (1, 10);
GRANT USAGE ON SCHEMA fraud, credit TO sf_read, sf_write;
GRANT CREATE ON SCHEMA fraud, credit TO sf_write;
GRANT SELECT ON ALL TABLES IN SCHEMA fraud, credit TO sf_read;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA fraud, credit TO sf_write;
-- Tables that Statsforge creates must be readable by the read role.
ALTER DEFAULT PRIVILEGES FOR ROLE sf_write IN SCHEMA fraud, credit GRANT SELECT ON TABLES TO sf_read;
"""


@pytest.fixture(scope="session")
def postgres_server(tmp_path_factory):
    if url := os.environ.get("STATSFORGE_TEST_POSTGRES_URL"):
        yield url
        return
    if not (BIN / f"initdb{EXE}").exists() or (not WINDOWS and os.geteuid() == 0):
        pytest.skip("needs the postgres17 environment and a user other than root")
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    if WINDOWS:
        # PostgreSQL drops administrator rights, so it can't enter pytest's private folder.
        data = Path(tempfile.gettempdir()) / f"statsforge-postgres-{port}"
    else:
        data = tmp_path_factory.mktemp("pg")
    # The environment's own folder has to come first on PATH, so Windows finds its libraries.
    environment = {**os.environ, "PATH": f"{BIN}{os.pathsep}{os.environ['PATH']}"}
    create = [BIN / f"initdb{EXE}", "-D", data, "-A", "trust", "-U", "postgres", "-E", "UTF8", "--locale=C"]
    made = subprocess.run(create, capture_output=True, text=True, env=environment)
    if made.returncode:
        pytest.fail(f"initdb stopped with {made.returncode}: {made.stdout}{made.stderr}")
    options = f"-p {port} -c listen_addresses=127.0.0.1"
    if not WINDOWS:
        options += " -c unix_socket_directories=''"
    control = [BIN / f"pg_ctl{EXE}", "-D", data, "-w", "-l", data / "log"]
    subprocess.run([*control, "-o", options, "start"], check=True, stdout=subprocess.DEVNULL, env=environment)
    yield f"postgresql://postgres@127.0.0.1:{port}/postgres"
    subprocess.run([*control, "-m", "fast", "stop"], check=True, stdout=subprocess.DEVNULL, env=environment)
    shutil.rmtree(data, ignore_errors=True)


@pytest.fixture(scope="session")
def s3_server(maybe_s3_server):
    if maybe_s3_server is None:
        pytest.skip("needs `pixi install -e storage`")
    return maybe_s3_server


@pytest.fixture(scope="session")
def maybe_s3_server(tmp_path_factory):
    """An S3 server that checks signatures: its address, access key and secret key, and the folder behind it."""
    program = Path(__file__).parent / ".pixi/envs/storage/bin/versitygw"
    if not program.exists():
        yield None
        return
    folder, extra = tmp_path_factory.mktemp("s3"), tmp_path_factory.mktemp("s3-details")
    (folder / "analytics").mkdir()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    options = ["--port", f"127.0.0.1:{port}", "--region", "us-east-1", "--quiet"]
    environment = {**os.environ, "ROOT_ACCESS_KEY": "TESTKEY7Q2", "ROOT_SECRET_KEY": "a secret/key+1"}
    process = subprocess.Popen([program, *options, "posix", "--sidecar", extra, folder], env=environment)
    for _ in range(100):
        with socket.socket() as waiting:
            if waiting.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    yield f"http://127.0.0.1:{port}", ("TESTKEY7Q2", "a secret/key+1"), folder
    process.kill()
    process.wait()


@pytest.fixture(scope="module")
def postgres(postgres_server):
    """Fresh example schemas. Returns the addresses for the read and read/write roles."""
    import psycopg

    with psycopg.connect(postgres_server, autocommit=True) as connection:
        connection.execute(SETUP)
    address = psycopg.conninfo.make_conninfo
    return (
        address(postgres_server, user="sf_read", password="read pw"),
        address(postgres_server, user="sf_write", password="write pw"),
    )


@pytest.fixture(scope="module")
def hub_database_url(postgres):
    """The same database, in the form the hub takes."""
    from psycopg.conninfo import conninfo_to_dict
    from sqlalchemy import URL

    parts = conninfo_to_dict(postgres[1])
    return URL.create(
        "postgresql+psycopg2", parts["user"], parts["password"], parts["host"], int(parts["port"]), parts["dbname"]
    ).render_as_string(hide_password=False)
