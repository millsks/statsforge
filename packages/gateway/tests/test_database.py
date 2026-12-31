import io
import random

import pandas as pd
import pyarrow as pa
import pytest
from statsforge_gateway.access import Caller
from statsforge_gateway.database import Database, RequestError

ANA = Caller("ana", "retail-banking/fraud-analytics", True)


@pytest.fixture(scope="module")
def database(postgres):
    found = Database(*postgres)
    yield found
    found.close()


def read(database, table, schema="fraud", max_bytes=1 << 30, **request):
    sink = io.BytesIO()
    rows, _, _ = database.read(ANA, schema, table, request, sink, max_bytes)
    sink.seek(0)
    frame = pa.ipc.open_stream(sink).read_all().to_pandas()
    assert len(frame) == rows
    return frame


def save(database, table, frame, mode="create", schema="fraud"):
    data = pa.Table.from_pandas(frame, preserve_index=False)
    body = io.BytesIO()
    with pa.ipc.new_stream(body, data.schema) as writer:
        writer.write_table(data)
    body.seek(0)
    return database.write(ANA, schema, table, mode, body)[0]


def test_reads_and_filters(database):
    assert database.tables(ANA, "fraud")[0] == "Alerts"
    frame = read(database, "alerts")
    assert frame["amount"].sum() == 1143.75
    assert frame["extra"][0] == '{"a": 1}'
    assert str(frame["seen"].dt.tz) == "UTC"
    assert read(database, "ALERTS", columns=["id"], where=[["region", "=", "EAST"]])["id"].tolist() == [1, 3]
    assert read(database, "alerts", where=[["region", "=", None]])["id"].tolist() == [2]
    assert read(database, "alerts", where=[["id", "in", [1, 2]], ["amount", ">", 500]])["id"].tolist() == [2]
    assert len(read(database, "alerts", limit=1)) == 1
    assert len(read(database, "alerts", limit=0)) == 0
    assert database.describe(ANA, "fraud", "alerts").columns[1][2] == "Amount in dollars"


@pytest.mark.parametrize(
    "request_",
    [
        {"columns": ['id" FROM credit.accounts --']},
        {"columns": ["id, (SELECT 1)"]},
        {"columns": "id"},
        {"where": [["id = 1 OR 1", "=", 1]]},
        {"where": [["id", "= 1 OR 1 =", 1]]},
        {"where": [["id", "=", {"x": 1}]]},
        {"where": [["id"]]},
        {"limit": "1; DROP TABLE x"},
        {"limit": -1},
        {"sql": "SELECT 1"},
        {"by": ["id) FROM credit.accounts --"]},
        {"by": ["1"]},
        {"by": [1]},
        {"by": "id"},
        {"by": ["id", "id"]},
        {"by": ["id"], "columns": ["id"]},
        {"by": ["id"], "having": "1=1"},
        {"by": ["id"], "where": [["id", "= 1 OR 1 =", 1]]},
        {"by": ["id"], "limit": "1; DROP TABLE x"},
        {"stats": {"amount": "sum"}},
        {"stats": [["amount", "sum) FROM credit.accounts --"]]},
        {"stats": [["amount", "pg_sleep"]]},
        {"stats": [["amount", ["sum"]]]},
        {"stats": [["amount) FROM credit.accounts --", "sum"]]},
        {"stats": [["amount", "sum"], ["amount", "sum"]]},
        {"stats": [["amount"]]},
        [],
    ],
)
def test_requests_cannot_carry_sql(database, request_):
    with pytest.raises(RequestError) as error:
        database.read(ANA, "fraud", "alerts", request_, io.BytesIO(), 1 << 30)
    assert error.value.status == 400


BAD_TABLES = [
    "credit.accounts",
    'x" ; DROP SCHEMA credit; --',
    "pg_class",
    "accounts",
    "",
    "../x",
]


@pytest.mark.parametrize("table", BAD_TABLES)
def test_only_this_schemas_tables_exist(database, table):
    with pytest.raises(RequestError) as error:
        read(database, table)
    assert error.value.status == 404


def test_column_names_can_hold_anything(database):
    names = ["pct%", "100%s", "%(x)s", 'a "b"', "{}", "Ünï", "; --"]
    save(database, "names", pd.DataFrame({name: [number] for number, name in enumerate(names)}))
    assert list(read(database, "names").columns) == names
    for number, name in enumerate(names):
        assert read(database, "names", columns=[name], where=[[name, "=", number]])[name].tolist() == [number]
        frame = read(database, "names", by=[name], stats=[[name, "sum"]], where=[[name, "=", number]])
        assert frame.iloc[0].tolist() == [number, 1, number]


STATS = ["count", "sum", "mean", "std", "min", "max"]


def test_totals_for_the_whole_table(database):
    frame = read(database, "alerts", stats=[["amount", total] for total in STATS] + [["region", "count"]])
    assert list(frame.columns) == ["rows", *(f"amount_{total}" for total in STATS), "region_count"]
    assert frame.iloc[0][["rows", "amount_sum", "amount_min", "region_count"]].tolist() == [3, 1143.75, 43.25, 2]
    empty = read(database, "alerts", stats=[["amount", "sum"], ["amount", "count"]], where=[["id", "=", 99]])
    assert (empty["rows"][0], empty["amount_count"][0], empty["amount_sum"].isna()[0]) == (0, 0, True)


def test_totals_for_each_group(database):
    frame = read(database, "ALERTS", by=["region"], stats=[["amount", "sum"], ["opened", "max"]])
    # A missing group is kept, and comes first, as in SAS.
    assert frame["region"].isna().tolist() == [True, False]
    assert (frame["rows"].tolist(), frame["amount_sum"].tolist()) == ([1, 2], [980, 163.75])
    assert str(frame["opened_max"][1]) == "2026-02-01"
    assert read(database, "alerts", by=["region"], limit=1)["rows"].tolist() == [1]
    assert read(database, "alerts", by=["region"], where=[["region", "!=", None]])["region"].tolist() == ["EAST"]
    assert len(read(database, "alerts", by=["extra", "seen"])) == 3  # a type that is read as text


def test_totals_match_pandas(database):
    chance = random.Random(7)  # noqa: S311
    pick = lambda *values: [chance.choice(values) for _ in range(3000)]  # noqa: E731
    data = pd.DataFrame(
        {
            "name": pick("a", "B", "b", "A", "é", "_x", "a b", "", None),
            "flag": pick(True, False),
            "whole": [chance.randrange(-(10**12), 10**12) for _ in range(3000)],
            "real": [None if chance.random() < 0.1 else chance.gauss(0, 1000) for _ in range(3000)],
        }
    )
    save(database, "sample", data)
    pairs = [[column, total] for column in ("whole", "real") for total in STATS] + [["name", "min"], ["name", "max"]]
    ours = read(database, "sample", by=["name", "flag"], stats=pairs)
    groups = data.assign(first=data["name"]).groupby(["name", "flag"], dropna=False)
    named = {f"{column}_{total}": ("first" if column == "name" else column, total) for column, total in pairs}
    named = {key: value for key, value in named.items() if not key.startswith("name")}
    theirs = groups.agg(rows=("flag", "size"), **named).reset_index()
    theirs = theirs.sort_values(["name", "flag"], na_position="first", ignore_index=True)
    assert len(ours) == 18
    pd.testing.assert_frame_equal(ours[theirs.columns], theirs, check_dtype=False, rtol=1e-9)
    overall = read(database, "sample", stats=[["name", "min"], ["name", "max"], ["whole", "sum"]]).iloc[0]
    assert (overall["name_min"], overall["name_max"]) == ("", "é")
    assert overall["whole_sum"] == data["whole"].sum()


def test_totals_by_type(database, postgres):
    with database._transaction(ANA, write=True) as connection:
        connection.execute(
            "CREATE TABLE fraud.kinds AS SELECT * FROM (VALUES "
            "(1::int8, 1.1::float4, 'NaN'::float8, 'x'::char(5), 1.5::numeric, true),"
            "(2, 2.2, 3, 'y', 'NaN', false), (3, 3.3, NULL, 'z', 2.5, true)) AS v(big, small, gaps, fixed, exact, yes)"
        )
    stats = [["small", "sum"], ["gaps", "count"], ["gaps", "max"], ["fixed", "max"], ["exact", "mean"], ["big", "sum"]]
    row = read(database, "kinds", stats=stats).iloc[0].tolist()
    assert row == [3, pytest.approx(6.6, rel=1e-6), 1, 3, "z", 2, 6]
    assert read(database, "kinds", by=["gaps"])["rows"].tolist() == [2, 1]  # NaN and missing are one group
    save(database, "huge", pd.DataFrame({"n": [2**62, 2**62]}))
    with pytest.raises(RequestError, match="out of range"):
        read(database, "huge", stats=[["n", "sum"]])
    for column, total in (("yes", "sum"), ("fixed", "mean"), ("yes", "max")):
        with pytest.raises(RequestError, match="doesn't work on"):
            read(database, "kinds", stats=[[column, total]])


def test_large_totals_stop_early(database):
    with pytest.raises(RequestError) as error:
        read(database, "sample", by=["whole"], max_bytes=10)
    assert error.value.status == 413
    assert read(database, "sample", stats=[["whole", "count"]])["rows"].tolist() == [3000]  # the connection still works


def test_filter_values_stay_values(database):
    assert len(read(database, "alerts", where=[["region", "=", "EAST' OR '1'='1"]])) == 0


def test_saves_and_reads_back(database):
    frame = pd.DataFrame(
        {
            "Name": ['Ünï, "q"\n\t\\N', None, "x"],
            "n": [1, 2, 3],
            "score": [1.5, None, -2],
            "ok": [True, False, True],
            "day": pd.to_datetime(["2026-01-01", None, "2026-03-01"]),
            "grade": pd.Categorical(["A", "B", "A"]),
        }
    )
    assert save(database, "results", frame) == 3
    back = read(database, "results")
    assert back["Name"].tolist()[0] == frame["Name"][0]
    assert back["Name"].isna().tolist() == back["score"].isna().tolist() == [False, True, False]
    assert back["grade"].tolist() == ["A", "B", "A"]
    assert back["day"].dt.month.dropna().tolist() == [1, 3]

    with pytest.raises(RequestError, match="already exists"):
        save(database, "results", frame)
    assert save(database, "results", frame, "append") == 3
    assert len(read(database, "results")) == 6
    assert save(database, "results", frame[["n"]], "replace") == 3
    assert list(read(database, "results").columns) == ["n"]


def test_a_failed_save_changes_nothing(database):
    save(database, "stable", pd.DataFrame({"n": [1]}))
    for frame, mode in (
        (pd.DataFrame({"other": [1]}), "append"),
        (pd.DataFrame({"n": ["not a number"]}), "append"),
        (pd.DataFrame({"n": [[1, 2]]}), "replace"),
    ):
        with pytest.raises(RequestError):
            save(database, "stable", frame, mode)
    assert read(database, "stable")["n"].tolist() == [1]


@pytest.mark.parametrize("name", ["Upper", "a b", 'x"; DROP TABLE y', "credit.x", "1x", "", "a" * 64])
def test_new_table_names_are_plain(database, name):
    with pytest.raises(RequestError):
        save(database, name, pd.DataFrame({"n": [1]}))


def test_large_results_stop(database):
    with pytest.raises(RequestError) as error:
        read(database, "alerts", max_bytes=10)
    assert error.value.status == 413


def test_each_role_does_only_its_own_job(database, postgres):
    with database._transaction(ANA, write=False) as connection:
        user, name = connection.execute("SELECT current_user, current_setting('application_name')").fetchone()
    assert user == "sf_read" and name == "statsforge retail-banking/fraud-analytics ana"
    with database._transaction(ANA, write=True) as connection:
        assert connection.execute("SELECT current_user").fetchone() == ("sf_write",)

    read_only = Database(postgres[0])
    with pytest.raises(RequestError, match="only read"):
        save(read_only, "nope", pd.DataFrame({"n": [1]}))
    read_only.close()
    # Even given the wrong address, the read role can't save.
    wrong = Database(postgres[0], postgres[0])
    with pytest.raises(RequestError):
        save(wrong, "nope", pd.DataFrame({"n": [1]}))
    wrong.close()
