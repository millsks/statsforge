"""The helpers against a DATA step written out row by row, and against results that SAS's documentation gives."""

import datetime as dt
import random
import warnings

import numpy as np
import pandas as pd
import pytest
from statsforge_sas import datastep as ds

NA = None


@pytest.fixture(autouse=True)
def no_surprise_warnings():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        # pandas 2, in the data engineering pack, does this by itself with a new NumPy.
        warnings.filterwarnings("ignore", "The 'generic' unit", DeprecationWarning)
        yield


def quietly(function, *args, **options):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ds.SasNote)
        return function(*args, **options)


# --- A literal DATA step -----------------------------------------------------
# Slow and simple on purpose, and shares no code with the helpers.


def order(value):
    """Missing first, then numbers or text."""
    if value is None or value != value or (isinstance(value, str) and not value.rstrip(" ")):
        return (0, 0)
    return (1, value.rstrip(" ") if isinstance(value, str) else value)


def slow_merge(tables, by, flags):
    """MERGE and BY, as SAS describes them: read one row from each table that has one left, then write a row."""
    queues = [sorted(table, key=lambda row: [order(row[name]) for name in by]) for table in tables]
    names = [name for table in tables for name in (table[0] if table else [])]
    written = []
    while any(queues):
        key = min([order(queue[0][name]) for name in by] for queue in queues if queue)
        inside = [bool(queue) and [order(queue[0][name]) for name in by] == key for queue in queues]
        vector = dict.fromkeys(names)  # a new group clears everything
        while True:
            read = False
            for queue in queues:
                if queue and [order(queue[0][name]) for name in by] == key:
                    vector |= queue.pop(0)
                    read = True
            if not read:
                break
            written.append({**vector, **dict(zip(flags, inside, strict=True))})
    return written


def same(frame, rows):
    """Compare a table with a list of rows. Missing is missing, whatever pandas calls it."""

    def plain(value):
        return None if value is None or value != value or value is pd.NaT else value

    ours = [{name: plain(value) for name, value in row.items()} for row in frame.astype(object).to_dict("records")]
    assert ours == [{name: plain(value) for name, value in row.items()} for row in rows]


@pytest.mark.parametrize("seed", range(300))
def test_merge_matches_a_literal_data_step(seed):
    chance = random.Random(seed)  # noqa: S311
    text = chance.random() < 0.5
    keys = ["a", "B", "b ", "b", "", NA, "é"] if text else [1.0, 2.0, 2.5, -1.0, NA]
    by = ["k"] if chance.random() < 0.6 else ["k", "j"]
    tables = []
    for number in range(chance.choice([2, 2, 3])):
        own = f"v{number}"
        tables.append(
            [
                {
                    "k": chance.choice(keys),
                    "j": float(chance.randrange(2)),
                    own: chance.choice([float(chance.randrange(100)), NA]),
                    "shared": chance.choice([f"{own}-{place}", NA]),
                }
                for place in range(chance.choice([0, 1, 3, 8, 15]))
            ]
        )
    if by == ["k"]:
        tables = [[{name: value for name, value in row.items() if name != "j"} for row in table] for table in tables]
    if not all(tables):
        return  # an empty list of rows doesn't say which columns there are; see the test below
    flags = [f"in{number}" for number in range(len(tables))]
    frames = [pd.DataFrame(table) for table in tables]
    same(quietly(ds.merge, *frames, by=by, flags=flags), slow_merge(tables, by, flags))


def test_merge_with_an_empty_table():
    one, none = pd.DataFrame({"k": [1, 2], "a": [5, 6]}), pd.DataFrame({"k": [], "b": []})
    found = ds.merge(one, none, by="k", flags=["x", "y"])
    same(found, [{"k": 1, "a": 5, "b": NA, "x": True, "y": False}, {"k": 2, "a": 6, "b": NA, "x": True, "y": False}])
    assert len(ds.merge(none, none.rename(columns={"b": "c"}), by="k")) == 0


def test_a_shared_column_in_a_one_to_many_merge():
    """SAS Usage Note 48705: the value from the "one" table counts only on the first row."""
    many = pd.DataFrame({"id": [1, 1, 1], "x": ["many 1", "many 2", "many 3"]})
    one = pd.DataFrame({"ID": [1], "X": ["one"]})
    with pytest.warns(ds.SasNote, match="More than one table has x"):
        assert ds.merge(many, one, by="id")["x"].tolist() == ["one", "many 2", "many 3"]
    with pytest.warns(ds.SasNote):
        assert ds.merge(one, many, by="id")["X"].tolist() == ["many 1", "many 2", "many 3"]


def test_many_to_many_is_reported_and_not_multiplied():
    one, two = pd.DataFrame({"k": [1, 1], "a": [1, 2]}), pd.DataFrame({"k": [1, 1, 1], "b": [7, 8, 9]})
    with pytest.warns(ds.SasNote, match="in 1 groups"):
        found = ds.merge(one, two, by="k")
    assert found.values.tolist() == [[1, 1, 7], [1, 2, 8], [1, 2, 9]]


def test_merge_keeps_types_and_long_numbers():
    long = 2**60 + 1
    one = pd.DataFrame({"k": [1, 2], "n": [long, 5], "d": pd.to_datetime(["2026-01-05", "2026-01-06"])})
    two = pd.DataFrame({"k": [2, 3], "whole": [7, 8], "c": pd.Categorical(["x", "y"])})
    found = ds.merge(one, two, by="k")
    assert found["n"].tolist()[0] == long and found["whole"].tolist()[1:] == [7, 8]
    assert found["d"].dtype.kind == "M" and pd.isna(found["d"].iloc[2]) and found["c"].tolist()[1:] == ["x", "y"]
    ids = pd.DataFrame({"k": [long, long + 1], "a": [1, 2]})
    assert ds.merge(ids, ids.rename(columns={"a": "b"}), by="k").values.tolist() == [[long, 1, 1], [long + 1, 2, 2]]
    with pytest.raises(TypeError, match="long whole numbers"):
        ds.merge(ids, pd.DataFrame({"k": [1.5], "b": [1]}), by="k")
    with pytest.raises(TypeError, match="number and text"):
        ds.merge(one, pd.DataFrame({"k": ["1"], "z": [1]}), by="k")
    with pytest.raises(TypeError, match="'v' holds"):
        quietly(ds.merge, pd.DataFrame({"k": [1], "v": [1]}), pd.DataFrame({"k": [1], "v": ["a"]}), by="k")


# --- Order and groups ---------------------------------------------------------


def test_sort_puts_missing_first_and_keeps_ties_in_order():
    table = pd.DataFrame({"t": ["b", None, "B", "a ", "a", "", "é"], "n": range(7)})
    assert ds.sort(table, "T")["n"].tolist() == [1, 5, 2, 3, 4, 0, 6]
    assert ds.sort(table, "t", descending=["t"])["n"].tolist() == [6, 0, 3, 4, 2, 1, 5]
    assert ds.sort(table, "t", nodupkey=True)["n"].tolist() == [1, 2, 3, 0, 6]
    two = pd.DataFrame({"a": [1, np.nan, 1, 2], "b": [1, 5, 2, 0]})
    assert ds.sort(two, ["a", "b"], descending=["b"]).to_numpy()[1:].tolist() == [[1, 2], [1, 1], [2, 0]]


@pytest.mark.parametrize("seed", range(50))
def test_first_and_last_rows(seed):
    chance = random.Random(seed)  # noqa: S311
    rows = [{"a": chance.choice([1.0, 2.0, NA]), "b": chance.choice(["x", "x ", "y", "", NA])} for _ in range(20)]
    rows.sort(key=lambda row: (order(row["a"]), order(row["b"])))
    found = ds.first_last(pd.DataFrame(rows), by=["a", "b"])
    for place, row in enumerate(rows):
        for depth, name in enumerate("ab", start=1):
            key = [order(row[column]) for column in "ab"[:depth]]
            before = place == 0 or [order(rows[place - 1][column]) for column in "ab"[:depth]] != key
            after = place == 19 or [order(rows[place + 1][column]) for column in "ab"[:depth]] != key
            assert (found[f"first.{name}"][place], found[f"last.{name}"][place]) == (before, after)


def test_first_and_last_need_sorted_rows():
    table = pd.DataFrame({"k": [2, 2, 1]}, index=[7, 8, 9])
    with pytest.raises(ValueError, match="aren't sorted"):
        ds.first_last(table, "k")
    found = ds.first_last(table, "k", notsorted=True)
    assert found["first.k"].tolist() == [True, False, True] and found.index.tolist() == [7, 8, 9]


# --- Values from earlier rows -------------------------------------------------


@pytest.mark.parametrize("seed", range(100))
def test_retained_values_and_lags(seed):
    chance = random.Random(seed)  # noqa: S311
    values = [chance.choice([NA, float(chance.randrange(-50, 50)) / 4]) for _ in range(30)]
    starts = [place == 0 or chance.random() < 0.2 for place in range(30)]
    runs = [chance.random() < 0.6 for _ in range(30)]
    n = chance.choice([1, 2, 5])
    expected = {name: [] for name in ("sum", "count", "min", "max", "first", "last", "lag")}
    queue = [NA] * n
    for value, start, run in zip(values, starts, runs, strict=True):
        if start:
            total, count, low, high, first, last = 0, 0, NA, NA, NA, NA
        if value is not None:
            total, count, last = total + value, count + 1, value
            low = value if low is None else min(low, value)
            high = value if high is None else max(high, value)
            first = value if first is None else first
        for name, now in zip(expected, (total, count, low, high, first, last), strict=False):
            expected[name].append(now)
        if run:
            queue.append(value)
            expected["lag"].append(queue.pop(0))
        else:
            expected["lag"].append(NA)
    column = pd.Series(values, dtype=float, index=range(100, 130), name="x")
    for name in ("sum", "count", "min", "max", "first", "last"):
        found = ds.running(column, name, reset=starts)
        same(found.to_frame("x"), [{"x": value} for value in expected[name]])
        assert found.index.equals(column.index)
    same(ds.lag(column, n, when=runs).to_frame("x"), [{"x": value} for value in expected["lag"]])


def test_retained_values_keep_their_type():
    days = pd.Series(pd.to_datetime(["2026-01-05", None, "2026-01-02"]))
    assert ds.running(days, "min").dt.day.tolist() == [5, 5, 2]
    assert ds.running(pd.Series(["a", " ", "b"]), "last").tolist() == ["a", "a", "b"]
    assert ds.running(pd.Series([2**60 + 1, 1]), "max").tolist() == [2**60 + 1] * 2
    assert ds.running(pd.Series([3, 1, 2])).tolist() == [3, 4, 6]
    assert ds.dif(pd.Series([1, 4, 9])).tolist()[1:] == [3, 5]
    assert ds.dif(days, when=[True, False, True]).dt.days.tolist()[2] == -3
    with pytest.raises(TypeError, match="reset"):
        ds.running(pd.Series([1, 2]), reset=[0, 1])


# --- Several columns ------------------------------------------------------------


def test_variable_lists():
    table = pd.DataFrame({"id": [1], "Q1": [1], "q2": ["x"], "q3": [2.5], "other": [None], "m01": [1], "m02": [1]})
    assert ds.columns(table, "q1-q3") == ["Q1", "q2", "q3"]
    assert ds.columns(table, "ID", "Q1--OTHER") == ["id", "Q1", "q2", "q3", "other"]
    assert ds.columns(table, "q: m01-m02") == ["Q1", "q2", "q3", "m01", "m02"]
    assert ds.columns(table, "_character_") == ["q2", "other"] and len(ds.columns(table, "_all_")) == 7
    for wrong in ("q1-q4", "q3--id", "z:", "q1-m02", "q3-q1", "nope"):
        with pytest.raises(KeyError):
            ds.columns(table, wrong)


def test_functions_skip_missing_values():
    table = pd.DataFrame({"a": [1, np.nan, np.nan], "b": [2.0, 5, np.nan]})
    assert ds.row_sum(table).tolist()[:2] == [3, 5] and pd.isna(ds.row_sum(table)[2])
    assert ds.row_sum(table, 0).tolist() == [3, 5, 0]
    assert ds.row_max(table["a"], table["b"]).tolist()[:2] == [2, 5] and ds.row_min(table).tolist()[:2] == [1, 5]
    assert ds.row_mean(table).tolist()[:2] == [1.5, 5]
    assert (ds.row_n(table).tolist(), ds.row_nmiss(table).tolist()) == ([2, 1, 0], [0, 1, 2])
    with pytest.raises(ValueError, match="different rows"):
        ds.row_sum(table["a"], table["b"].iloc[1:])


# --- Conditions -------------------------------------------------------------------


def test_missing_is_less_than_anything():
    score = pd.Series([np.nan, -1e300, 600, 700])
    assert ds.holds(score, "<", 600).tolist() == [True, True, False, False]
    assert ds.holds(score, "=", None).tolist() == [True, False, False, False]
    assert ds.holds(score, "ne", 600).tolist() == [True, True, False, True]
    assert ds.holds(score, ">=", score).all() and ds.holds(600, "<=", score).tolist() == [False, False, True, True]
    text = pd.Series(["", None, "a ", "A"])
    assert ds.holds(text, "=", "").tolist() == [True, True, False, False]
    assert ds.holds(text, "=", "a").tolist() == [False, False, True, False]
    days = pd.Series([dt.date(2026, 1, 5), None])
    assert ds.holds(days, "<", pd.Timestamp("2026-01-06")).all()
    with pytest.raises(TypeError, match="can't be compared"):
        ds.holds(score, "<", "600")


# --- Dates ----------------------------------------------------------------------------


def test_dates_convert_both_ways():
    numbers = pd.Series([0, 1, -1, 24111, None, 13515], name="d", index=range(3, 9))
    dates = ds.from_sas_date(numbers)
    assert dates.dropna().dt.strftime("%Y-%m-%d").tolist() == [
        *("1960-01-01", "1960-01-02", "1959-12-31", "2026-01-05"),
        "1997-01-01",  # SAS's own example for INTNX
    ]
    pd.testing.assert_series_equal(ds.to_sas_date(dates), numbers.astype(float))
    pd.testing.assert_series_equal(ds.to_sas_date(dates.dt.date), numbers.astype(float))
    moments = pd.Series([0.5, 86400, -0.25, None, 2083190400.123456])
    pd.testing.assert_series_equal(ds.to_sas_datetime(ds.from_sas_datetime(moments)), moments)
    assert ds.from_sas_datetime(moments)[1] == pd.Timestamp("1960-01-02")
    times = pd.Series([30600.5, -60, 111111, None])
    pd.testing.assert_series_equal(ds.to_sas_time(ds.from_sas_time(times)), times)
    assert ds.to_sas_time(pd.Series([dt.time(8, 30)])).tolist() == [30600]
    for wrong in (ds.to_sas_date, ds.to_sas_time):
        with pytest.raises(TypeError):
            wrong(pd.Series([1, 2]))


def day(text):
    return pd.Series([dt.datetime.strptime(text, "%d%b%Y")])


@pytest.mark.parametrize(
    ("interval", "start", "n", "alignment", "expected"),
    [  # From the SAS documentation of INTNX
        ("year", "05feb1994", 3, "beginning", "01jan1997"),
        ("month", "05jan1995", 0, "beginning", "01jan1995"),
        ("month", "01jan1995", 5, "b", "01jun1995"),
        ("month", "01jan1995", 5, "end", "30jun1995"),
        ("month", "25aug2000", 1, "beginning", "01sep2000"),
        ("week", "15mar2000", 1, "same", "22mar2000"),
        ("year", "15mar2000", 5, "same", "15mar2005"),
        ("month", "15mar2000", 5, "same", "15aug2000"),
        ("year", "29feb2000", 2, "same", "28feb2002"),
        ("month", "31aug2001", 1, "same", "30sep2001"),
        ("year", "01mar1999", 1, "same", "01mar2000"),
        # Worked out from its rules
        ("week", "15mar2000", 0, "b", "12mar2000"),
        ("week", "15mar2000", -1, "e", "11mar2000"),
        ("qtr", "15may1959", -1, "b", "01jan1959"),
        ("qtr", "30nov2025", 1, "s", "28feb2026"),
        ("semiyear", "15may2026", 0, "e", "30jun2026"),
        ("day", "31dec1969", 1, "b", "01jan1970"),
    ],
)
def test_intnx(interval, start, n, alignment, expected):
    assert ds.intnx(interval, day(start), n, alignment).tolist() == day(expected).tolist()


@pytest.mark.parametrize(
    ("interval", "start", "end", "expected"),
    [  # From the SAS documentation of INTCK
        ("month", "01jan1991", "31jan1991", 0),
        ("month", "31jan1991", "01feb1991", 1),
        ("month", "01feb1991", "31jan1991", -1),
        ("month", "25aug2000", "05sep2000", 1),
        # Worked out from its rules
        ("year", "31dec2025", "01jan2026", 1),
        ("week", "10jan2026", "11jan2026", 1),  # Saturday to Sunday
        ("week", "11jan2026", "17jan2026", 0),
        ("qtr", "31dec1959", "01jan1960", 1),
        ("day", "01jan2026", "05jan2026", 4),
    ],
)
def test_intck(interval, start, end, expected):
    assert ds.intck(interval, day(start), day(end)).tolist() == [expected]


def test_intervals_with_missing_dates_and_columns():
    days = pd.Series(pd.to_datetime(["2026-01-31", None, "2024-02-29"]), index=[5, 6, 7])
    steps = pd.Series([1, 1, 12], index=[5, 6, 7])
    found = ds.intnx("month", days, steps, "same")
    assert found.dropna().dt.strftime("%Y-%m-%d").tolist() == ["2026-02-28", "2025-02-28"] and pd.isna(found[6])
    assert ds.intck("month", days, found).tolist()[::2] == [1, 12] and pd.isna(ds.intck("month", days, found)[6])
    # SAS documents that counting always gives back the number of steps.
    chance = random.Random(3)  # noqa: S311
    start = ds.from_sas_date(pd.Series([chance.randrange(-20000, 40000) for _ in range(2000)]))
    steps = pd.Series([chance.randrange(-60, 60) for _ in range(2000)])
    for interval in ("day", "week", "month", "qtr", "semiyear", "year"):
        for alignment in ("beginning", "end", "same"):
            assert (ds.intck(interval, start, ds.intnx(interval, start, steps, alignment)) == steps).all()
    with pytest.raises(ValueError, match="supported"):
        ds.intck("weekday", days, days)


def test_round_to_sends_halves_away_from_zero():
    def rounded(values, *unit):
        return ds.round_to(pd.Series(values), *unit).tolist()

    assert rounded([0.5, 1.5, 2.5, -2.5, 2.4999, 0]) == [1, 2, 3, -3, 2, 0]
    assert rounded([1.005, 2.675, 1234.565, 0.285, 1.0049], 0.01) == [1.01, 2.68, 1234.57, 0.29, 1]
    assert rounded([14, 15, -15], 10) == [10, 20, -20]
    assert rounded([1.02, 1.03, 1.075], 0.05) == [1, 1.05, 1.1]
    assert rounded([4, 5], 3) == [3, 6]
    assert rounded([7.5, None])[0] == 8
    assert np.isnan(rounded([7.5, None])[1])
    whole = ds.round_to(pd.Series([3, 4], index=[7, 8], name="n"))
    assert (whole.name, whole.index.tolist()) == ("n", [7, 8])
    with pytest.raises(TypeError, match="numbers"):
        rounded(["a"])
    with pytest.raises(ValueError, match="above zero"):
        rounded([1], 0)


def test_round_to_agrees_with_exact_decimals():
    from decimal import ROUND_HALF_UP, Decimal

    numbers = [f"{whole}.{part:03}" for whole in (0, 7, 1234, 999999, 48271934) for part in range(0, 1000, 5)]
    expected = [float(Decimal(number).quantize(Decimal("0.01"), ROUND_HALF_UP)) for number in numbers]
    assert ds.round_to(pd.Series(map(float, numbers)), 0.01).tolist() == expected
