"""Try to learn what a data rule hides. Rows 1 and 3 are in the east, and the rest is hidden from Ana."""

import io
import json
import logging

import pandas as pd
import pyarrow as pa
import pytest
from statsforge_gateway.access import Caller
from statsforge_gateway.database import Database, RequestError
from statsforge_hub.settings import DataRule

FRAUD = "retail-banking/fraud-analytics"
ROWS = DataRule("by-region", "fraud", ("Customers",), ("all",), rows_by="REGION", rows={"e": ("EAST",), "w": ("WEST",)})
HIDE = DataRule("no-ssn", "fraud", ("customers",), ("pii",), hide=("SSN",))
MASK = DataRule("mask", "fraud", ("*",), ("pii",), mask={"account": "last4", "card": "last4", "number": "last4"})


def person(*claims, write=True):
    return Caller("ana", FRAUD, write, frozenset(claims))


@pytest.fixture
def open_with(postgres):
    opened = []

    def connect(*rules):
        opened.append(Database(*postgres, rules=rules))
        return opened[-1]

    yield connect
    for database in opened:
        database.close()


def read(database, who, table="customers", **request):
    sink = io.BytesIO()
    rows, seen, _ = database.read(who, "fraud", table, request, sink, 1 << 30)
    sink.seek(0)
    frame = pa.ipc.open_stream(sink).read_all().to_pandas()
    assert len(frame) == rows
    return frame, seen


def save(database, who, table, frame, mode):
    data, body = pa.Table.from_pandas(frame, preserve_index=False), io.BytesIO()
    with pa.ipc.new_stream(body, data.schema) as writer:
        writer.write_table(data)
    body.seek(0)
    return database.write(who, "fraud", table, mode, body)[0]


def test_claims_decide_which_rows(open_with):
    database = open_with(ROWS)
    for claims, ids in (
        ([], []),
        (["e"], [1, 3]),
        (["e", "w"], [1, 2, 3]),
        (["other"], []),
        (["all"], [1, 2, 3, 4, 5]),
    ):
        frame, seen = read(database, person(*claims), columns=["id"])
        assert sorted(frame["id"]) == ids, claims
        assert (seen.limits, seen.rules) == (((), ()) if "all" in claims else (("rows",), ("by-region",)))
    assert len(read(database, person(), table="alerts")[0]) == 3  # other tables are as before


def test_totals_and_limits_count_only_visible_rows(open_with):
    database, east = open_with(ROWS), person("e")
    frame, _ = read(database, east, stats=[["balance", "sum"], ["balance", "max"]])
    assert frame.iloc[0].tolist() == [2, 400, 300]
    assert read(database, east, by=["region"])[0].values.tolist() == [["EAST", 2]]
    assert len(read(database, east, limit=5)[0]) == 2
    assert read(database, person(), stats=[["balance", "count"]])[0].iloc[0].tolist() == [0, 0]


@pytest.mark.parametrize(
    "where",
    [
        [["region", "=", "WEST"]],
        [["region", "=", None]],
        [["region", "in", ["WEST", "NORTH"]]],
        [["balance", ">", 300]],
        [["ssn", "=", "b"]],
    ],
)
def test_filters_cannot_find_hidden_rows(open_with, where):
    assert len(read(open_with(ROWS), person("e"), where=where)[0]) == 0


def test_errors_say_nothing_about_hidden_rows(open_with):
    # PostgreSQL refuses a pattern that ends with a backslash, but only if a row goes on after the part before it.
    # If the person's filter ran on hidden rows, the error would show that one starts with "WES".
    # PostgreSQL runs the cheaper filter first, so the rule needs a longer list of values than the person's filter.
    many = ("EAST", *(f"EAST {number}" for number in range(20)))
    rule = DataRule("many", "fraud", ("customers",), rows_by="region", rows={"e": many, "w": ("WEST",)})
    database = open_with(rule)
    for guess in ("WES\\", "NORT\\", "SOUT\\"):
        assert len(read(database, person("e"), where=[["region", "like", guess]])[0]) == 0
    with pytest.raises(RequestError):
        read(database, person("w"), where=[["region", "like", "WES\\"]])
    # A sum that would not fit, were the hidden rows part of it.
    frame = pd.DataFrame({"n": [1, 2**62, 2**62], "region": ["EAST", "WEST", "WEST"]})
    save(database, person(), "sums", frame, "create")
    limited = open_with(DataRule("sums", "fraud", ("sums",), rows_by="region", rows={"e": ("EAST",)}))
    assert read(limited, person("e"), table="sums", stats=[["n", "sum"]])[0]["n_sum"].tolist() == [1]


def test_hidden_columns_do_not_exist(open_with):
    database = open_with(HIDE)
    frame, seen = read(database, person())
    assert "ssn" not in frame.columns and len(frame) == 5 and seen.limits == ("columns",)
    described = database.describe(person(), "fraud", "customers")
    assert "ssn" not in described.types and "Social" not in str(described.columns)
    for request in (
        {"columns": ["ssn"]},
        {"where": [["ssn", "=", "a"]]},
        {"by": ["ssn"]},
        {"stats": [["ssn", "count"]]},
        {"columns": ["id"], "where": [["ssn", "=", None]]},
    ):
        with pytest.raises(RequestError) as hidden:
            read(database, person(), **request)
        with pytest.raises(RequestError) as missing:
            read(database, person(), **json.loads(json.dumps(request).replace("ssn", "nope")))
        assert str(hidden.value).replace("ssn", "nope") == str(missing.value)
    assert read(database, person("pii"))[0]["ssn"].tolist()[:4] == ["a", "b", "c", "d"]


def test_masked_values(open_with):
    database = open_with(MASK)
    frame, seen = read(database, person())
    frame = frame.sort_values("id").astype(object).where(frame.notna(), None)
    assert frame["account"].tolist() == ["****4444", "****8888", "****", None, "****5678"]
    assert frame["card"].tolist() == ["****1234", "****", None, "****", "****"]
    assert frame["number"].tolist() == ["****7890", "****78.5", "****", None, "****"]
    assert seen.limits == ("values",) and seen.types["card"] == "text"
    assert read(database, person("pii"))[0]["account"].tolist()[0] == "1111222233334444"


def test_filters_and_totals_use_the_masked_value(open_with):
    database = open_with(MASK)
    for where in ([["account", "=", "1111222233334444"]], [["account", "like", "1111%"]], [["account", "<", "2"]]):
        frame, _ = read(database, person(), where=where)
        assert not frame["account"].str.contains("1111").any()
        assert len(frame) == (4 if where[0][1] == "<" else 0)  # stars sort before every digit
    with pytest.raises(RequestError):
        read(database, person(), where=[["card", ">", 4000]])  # it's text now
    with pytest.raises(RequestError, match="doesn't work"):
        read(database, person(), stats=[["card", "mean"]])
    totals, _ = read(database, person(), stats=[["account", "min"], ["account", "max"]])
    assert totals.iloc[0].tolist()[1:] == ["****", "****8888"]
    assert set(read(database, person(), by=["account"])[0]["account"].dropna()) == {
        "****",
        "****4444",
        "****8888",
        "****5678",
    }


def test_the_strictest_rule_wins(open_with):
    stars = DataRule("stars", "fraud", ("customers",), mask={"account": "all"})
    for rules in ((MASK, stars), (stars, MASK)):
        frame, seen = read(open_with(*rules), person())
        assert set(frame["account"].dropna()) == {"****"} and set(seen.rules) == {"mask", "stars"}
    hidden = DataRule("gone", "fraud", ("customers",), hide=("account",))
    assert "account" not in read(open_with(MASK, hidden), person())[0].columns
    # Two rules about rows: a row has to pass both.
    small = DataRule("small", "fraud", ("customers",), rows_by="balance", rows={"e": (100, 9000)})
    frame, seen = read(open_with(ROWS, small, HIDE, MASK), person("e"))
    assert frame["id"].tolist() == [1] and seen.limits == ("rows", "columns", "values")


def test_a_limited_table_cannot_be_changed(open_with):
    database, frame = open_with(HIDE, ROWS), pd.DataFrame({"id": [1]})
    for mode in ("append", "replace"):
        for who in (person("e"), person("all"), person("pii")):
            with pytest.raises(RequestError) as error:
                save(database, who, "customers", frame, mode)
            assert error.value.status == 403 and "ssn" not in str(error.value)
    assert len(read(database, person("all", "pii"))[0]) == 5


def test_a_rule_for_every_table_follows_copies(open_with):
    database = open_with(MASK)
    copy = pd.DataFrame({"Account": ["1111222233334444"], "x": [1]})
    save(database, person("pii"), "copied", copy, "create")
    assert read(database, person(), table="copied")[0]["Account"].tolist() == ["****4444"]
    assert save(database, person(), "mine", pd.DataFrame({"x": [1]}), "create") == 1
    assert save(database, person(), "mine", pd.DataFrame({"x": [2]}), "replace") == 1  # it has no such column


def test_parts_of_a_table_cannot_be_read_around_a_rule(open_with):
    database = open_with(DataRule("parts", "fraud", ("sales",), rows_by="region", rows={"e": ("EAST",)}))
    with database._transaction(person(), write=True) as connection:
        connection.execute("CREATE TABLE fraud.sales (region text, n int) PARTITION BY LIST (region)")
        connection.execute("CREATE TABLE fraud.sales_west PARTITION OF fraud.sales FOR VALUES IN ('WEST')")
        connection.execute("INSERT INTO fraud.sales VALUES ('WEST', 1)")
    assert "sales" in database.tables(person(), "fraud") and "sales_west" not in database.tables(person(), "fraud")
    assert len(read(database, person("e"), table="sales")[0]) == 0
    with pytest.raises(RequestError, match="No table"):
        read(database, person("e"), table="sales_west")


def test_a_rule_that_no_longer_fits_refuses(open_with, caplog):
    renamed = DataRule("renamed", "fraud", ("customers",), ("pii",), hide=("social",))
    database = open_with(renamed)
    for action in (lambda who: read(database, who), lambda who: database.describe(who, "fraud", "customers")):
        with pytest.raises(RequestError, match="out of date"):
            action(person())
    assert len(read(database, person("pii"))[0]) == 5
    everything = [name for name, _, _ in open_with().describe(person(), "fraud", "customers").columns]
    with pytest.raises(RequestError, match="any columns"):
        read(open_with(DataRule("all", "fraud", ("customers",), hide=tuple(everything))), person())


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        (DataRule("x", "fraud", ("custmers",), hide=("ssn",)), "covers no table called 'custmers'"),
        (DataRule("x", "fraud", ("customers",), hide=("sssn",)), "names the column 'sssn'"),
        (DataRule("x", "fraud", ("*",), hide=("sssn",)), "matches no column"),
        (DataRule("x", "fraud", ("customers",), rows_by="balance", rows={"e": ("EAST",)}), "doesn't work on"),
        (ROWS, None),
        (MASK, None),
        (HIDE, None),
    ],
)
def test_mistakes_are_logged_at_the_start(open_with, caplog, rule, message):
    with caplog.at_level(logging.ERROR, "statsforge.gateway"):
        open_with(rule).check_rules()
    assert (message in caplog.text) if message else (caplog.text == "")


def test_the_catalog_has_only_names_that_someone_may_see(open_with):
    """Not the name of a hidden column, nor of a table that they can't use at all."""

    def names(caller, *rules):
        found, complete = open_with(*rules).catalog(caller, "fraud")
        assert complete
        return {one["table"]: [name for name, _, _ in one["columns"]] for one in found}

    every = names(person())
    assert "ssn" in every["customers"] and "Alerts" in every and "accounts" not in every
    hide = DataRule("no-ssn", "fraud", ("customers",), unless=("app:ssn",), hide=("ssn",))
    assert names(person(), hide)["customers"] == [name for name in every["customers"] if name != "ssn"]
    assert names(person("app:ssn"), hide) == every
    nothing = DataRule("nothing", "fraud", ("customers",), hide=tuple(every["customers"]))
    assert set(names(person(), nothing)) == set(every) - {"customers"}
    old = DataRule("old", "fraud", ("customers",), hide=("gone",))
    assert "customers" not in names(person(), old)  # nobody can tell what the rule meant to hide
