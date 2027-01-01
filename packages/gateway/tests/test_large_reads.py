"""Large reads take another way than small ones. Nobody should be able to tell, except by the time."""

import io
import threading
import time

import psycopg
import pyarrow as pa
import pytest
from psycopg.conninfo import make_conninfo
from statsforge_gateway import database as module
from statsforge_gateway.access import Caller
from statsforge_gateway.database import Database, RequestError
from statsforge_gateway.large_reads import LargeReads
from statsforge_hub.settings import DataRule

ANA = Caller("ana", "retail-banking/fraud-analytics", True)
NASTY = ["it's", "a\\b", "\\'; DROP TABLE fraud.kinds; --", "100%", "%s", "%%", '"', "$1", "é漢字🎉", " ", ""]
KINDS = """
DROP TABLE IF EXISTS fraud.kinds;
CREATE TABLE fraud.kinds (
    "int 2%" int2, int4 int4, int8 int8, float4 float4, float8 float8, exact numeric(20, 4), flag bool, day date,
    seen timestamp, seen_tz timestamptz, words text, short varchar(20), fixed char(5), code uuid, extra jsonb,
    list int[], long interval
);
INSERT INTO fraud.kinds VALUES
    (1, 2, 9007199254740993, 0.1, 0.1, 0.1, true, '0001-01-01', '9999-12-31 23:59:59.999999', '2026-01-01 10:00+02',
     'a', 'b', 'c', '00000000-0000-0000-0000-000000000001', '{"a": [1, null]}', '{1,2}', '1 day 02:03:04'),
    (-32768, -5, -1, 1e30, 'NaN', 'NaN', false, '1960-01-01', '1582-10-04', '0001-01-02 00:00+00',
     '', ' ', '  x', NULL, 'null', '{}', '-1 month'),
    (NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
    (3, 3, 3, '-Infinity', 1e-320, 12345678.9012, true, '2026-02-28', '2026-01-01', '2026-01-01 00:00+00',
     E'tab\\tline\\nend', 'é漢字', 'five5', '00000000-0000-0000-0000-000000000002', '1', NULL, '0');
"""


@pytest.fixture(scope="module")
def admin(postgres_server):
    with psycopg.connect(postgres_server, autocommit=True) as connection:
        yield connection


@pytest.fixture(scope="module")
def database(postgres, admin):
    admin.execute(KINDS)
    admin.execute("GRANT SELECT ON fraud.kinds TO sf_read")
    found = Database(*postgres)
    yield found
    found.close()


def read(database, table, caller=ANA, max_bytes=1 << 30, **request):
    sink = io.BytesIO()
    rows, _, fingerprint = database.read(caller, "fraud", table, request, sink, max_bytes)
    sink.seek(0)
    found = pa.ipc.open_stream(sink).read_all()
    assert found.num_rows == rows
    return found, fingerprint


def test_both_ways_give_the_same(database, monkeypatch):
    large, one = read(database, "kinds")
    small, two = read(database, "kinds", limit=100)
    assert large.schema == small.schema and one == two
    # As text, because a missing number isn't equal to itself.
    assert str(large.to_pylist()) == str(small.to_pylist())
    assert large["float4"].to_pylist()[0] == 0.1 and large["int8"].to_pylist()[0] == 9007199254740993
    assert read(database, "kinds", where=[["int4", "=", 77]])[0].schema == large.schema
    assert read(database, "kinds", columns=["int 2%", "day"], where=[["int 2%", ">", 0]])[0].num_rows == 2


@pytest.mark.parametrize("text", NASTY)
def test_filters_hold_any_text(database, admin, text):
    admin.execute("DROP TABLE IF EXISTS fraud.words")
    admin.execute("CREATE TABLE fraud.words AS SELECT unnest(%s::text[]) AS word", [NASTY])
    admin.execute("GRANT SELECT ON fraud.words TO sf_read")
    for filters in ([["word", "=", text]], [["word", "in", [text, "nothing"]]]):
        assert read(database, "words", where=filters)[0]["word"].to_pylist() == [text]
    assert read(database, "words", where=[["word", "!=", text]])[0].num_rows == len(NASTY) - 1
    assert read(database, "kinds")[0].num_rows == 4


@pytest.mark.parametrize("setting", ["on", "off"])
def test_quoting_holds_whatever_the_server_prefers(postgres, admin, database, setting):
    """Backslashes mean something else when a database has this old setting turned off."""
    admin.execute(f"ALTER ROLE sf_read SET standard_conforming_strings = {setting}")
    other = Database(*postgres)
    try:
        for text in ("\\' OR true --", "\\", "' OR '1'='1"):
            assert read(other, "kinds", where=[["words", "=", text]])[0].num_rows == 0
            assert read(other, "kinds", where=[["words", "in", [text]]])[0].num_rows == 0
    finally:
        other.close()
        admin.execute("ALTER ROLE sf_read RESET standard_conforming_strings")


ODD_DAYS = ["'infinity'::date", "'-infinity'::timestamp", "'0044-03-15 BC'::date", "'12000-01-01'::timestamptz"]


@pytest.mark.parametrize("value", ODD_DAYS)
def test_dates_that_nobody_else_has_are_refused(database, admin, value):
    admin.execute("DROP TABLE IF EXISTS fraud.odd")
    admin.execute(f"CREATE TABLE fraud.odd AS SELECT {value} AS day")
    admin.execute("GRANT SELECT ON fraud.odd TO sf_read")
    with pytest.raises(RequestError, match="years 1 to 9999") as error:
        read(database, "odd")
    assert error.value.status == 400


def test_data_rules_hold(postgres):
    rules = [
        DataRule("rows", "fraud", ("customers",), ("all",), rows_by="region", rows={"e": ("EAST", "it's")}),
        DataRule("hide", "fraud", ("customers",), ("pii",), hide=("ssn",)),
        DataRule("mask", "fraud", ("customers",), ("pii",), mask={"account": "last4"}),
    ]
    found = Database(*postgres, rules=rules)
    try:
        east = Caller("ana", ANA.team, False, frozenset({"e"}))
        rows = read(found, "customers", east)[0]
        assert set(rows["region"].to_pylist()) == {"EAST"} and "ssn" not in rows.column_names
        assert all(text is None or text.startswith("****") for text in rows["account"].to_pylist())
        assert read(found, "customers", ANA)[0].num_rows == 0
        assert (
            read(found, "customers", Caller("ana", ANA.team, False, frozenset({"all", "pii"})))[0].num_rows
            > rows.num_rows
        )
    finally:
        found.close()


def test_it_can_only_read_and_says_who_asks(postgres):
    large = LargeReads(postgres[1], 1)  # the role that may write
    fields = pa.schema([("a", pa.string())])
    try:
        with (
            pytest.raises(RequestError) as error,
            large.rows([], "DELETE FROM fraud.alerts RETURNING region", fields) as rows,
        ):
            list(rows)
        assert error.value.status == 503 and "DELETE" not in str(error.value)
        first = ["SELECT set_config('application_name', 'statsforge ana', true)"]
        for _ in range(2):
            with large.rows(first, "SELECT current_setting('application_name') AS a", fields) as rows:
                assert [batch.to_pylist() for batch in rows] == [[{"a": "statsforge ana"}]]
        with large.rows([], "SELECT current_setting('application_name') AS a", fields) as rows:
            assert "ana" not in str([batch.to_pylist() for batch in rows])  # nothing is left for the next person
    finally:
        large.close()


def test_problems_have_the_same_answers(postgres, admin):
    database = Database(*postgres, statement_seconds=1)
    try:
        admin.execute("CREATE OR REPLACE VIEW fraud.slow AS SELECT pg_sleep(5)::text AS a")
        admin.execute('CREATE OR REPLACE VIEW fraud.wrong AS SELECT 1 / (id - id) AS a FROM fraud."Alerts"')
        admin.execute("GRANT SELECT ON fraud.slow, fraud.wrong TO sf_read")
        for table, status in (("slow", 408), ("wrong", 400)):
            with pytest.raises(RequestError) as error:
                read(database, table)
            assert error.value.status == status and "SELECT" not in str(error.value)
        with pytest.raises(RequestError) as error:
            read(database, "kinds", where=[["int4", "=", "many"]])
        assert error.value.status == 400
        with pytest.raises(RequestError, match="too large"):
            read(database, "kinds", max_bytes=1)
        assert read(database, "kinds")[0].num_rows == 4
    finally:
        admin.execute("DROP VIEW IF EXISTS fraud.slow, fraud.wrong")
        database.close()


def test_a_cut_connection_and_a_new_password(postgres, admin):
    asked = []

    def address():
        asked.append(1)
        return postgres[0]

    database = Database(address)
    try:
        read(database, "kinds")
        before = len(asked)
        read(database, "kinds")
        assert len(asked) == before  # the connection is used again
        admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'sf_read'")
        time.sleep(0.2)
        assert read(database, "kinds")[0].num_rows == 4
        assert len(asked) > before  # with the password as it is now
    finally:
        database.close()


def test_nobody_waits_forever(postgres, monkeypatch):
    monkeypatch.setattr("statsforge_gateway.large_reads.PATIENCE", 0.1)
    large = LargeReads(postgres[0], 1)
    fields = pa.schema([("a", pa.int64())])
    try:
        with large.rows([], "SELECT 1 AS a", fields) as rows:
            list(rows)
            with pytest.raises(RequestError, match="busy"), large.rows([], "SELECT 1 AS a", fields):
                pass
        with large.rows([], "SELECT 1 AS a", fields) as rows:  # the turn came back
            assert next(rows).to_pylist() == [{"a": 1}]
    finally:
        large.close()


def test_someone_who_stops_early_leaves_no_trace(postgres):
    large = LargeReads(postgres[0], 2)
    fields = pa.schema([("a", pa.int64())])
    many = "SELECT n AS a FROM generate_series(1, 3000000) n"
    try:
        for _ in range(3):
            with pytest.raises(KeyError), large.rows([], many, fields) as rows:
                next(rows)
                raise KeyError
        assert not large._idle  # a connection in the middle of something isn't used again
        found = []

        def count():
            with large.rows([], many, fields) as rows:
                found.append(sum(batch.num_rows for batch in rows))

        threads = [threading.Thread(target=count) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert found == [3_000_000] * 4 and len(large._idle) == 2
    finally:
        large.close()


def test_few_rows_need_no_second_connection(database, monkeypatch):
    monkeypatch.setattr(database._large, "rows", None)
    assert read(database, "kinds", limit=module.FEW)[0].num_rows == 4
    assert read(database, "kinds", by=["flag"])[0].num_rows == 3
    with pytest.raises(TypeError):
        read(database, "kinds", limit=module.FEW + 1)


@pytest.mark.parametrize("encoding", ["LATIN1", "SQL_ASCII"])
def test_databases_that_are_not_in_utf8(postgres_server, admin, encoding):
    name = f"old_{encoding.lower()}"
    admin.execute(f"DROP DATABASE IF EXISTS {name}")
    admin.execute(f"CREATE DATABASE {name} ENCODING '{encoding}' LOCALE 'C' TEMPLATE template0")
    address = make_conninfo(postgres_server, dbname=name)
    with psycopg.connect(address, autocommit=True, client_encoding="UTF8") as connection:
        connection.execute("CREATE SCHEMA fraud")
        connection.execute("CREATE TABLE fraud.towns AS SELECT 'Zürich'::text AS town, 1 AS \"größe\"")
    database = Database(address)
    try:
        for more in ({}, {"limit": 5}):
            found = read(database, "towns", where=[["town", "=", "Zürich"]], **more)[0]
            assert found.to_pylist() == [{"town": "Zürich", "größe": 1}]
    finally:
        database.close()
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
