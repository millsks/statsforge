"""The same rows have the same fingerprint, however they arrive, and other rows have another one."""

import datetime
import random

import pyarrow as pa
import pytest
from statsforge_gateway.fingerprints import LONG, Rows

WHEN = datetime.datetime(2026, 1, 1, 10, 30, tzinfo=datetime.UTC)


def table(count=1000):
    draw = random.Random(1)  # noqa: S311
    texts = ["", "a", "12345678", "123456789", "Zürich", "x" * LONG, "y" * (LONG + 1), None]
    return pa.table(
        {
            "id": pa.array(range(count), pa.int64()),
            "amount": pa.array([draw.choice([None, 1.5, float("nan"), -2.25, draw.random()]) for _ in range(count)]),
            "name": pa.array([draw.choice([*texts, str(draw.random())]) for _ in range(count)], pa.string()),
            "day": pa.array([draw.choice([None, WHEN.date()]) for _ in range(count)], pa.date32()),
            "seen": pa.array([WHEN] * count, pa.timestamp("us", tz="UTC")),
            "open": pa.array([draw.choice([True, False, None]) for _ in range(count)]),
        }
    )


def of(data: pa.Table, size=None) -> str:
    found = Rows()
    for batch in data.to_batches(max_chunksize=size):
        found.add(batch)
    return str(found)


def test_the_order_and_the_batches_do_not_matter():
    data = table()
    mixed = list(range(len(data)))
    random.Random(2).shuffle(mixed)  # noqa: S311
    other = data.take(pa.array(mixed)).combine_chunks()
    assert of(data) == of(data, 7) == of(other) == of(other, 333) != of(data.slice(1))
    # A piece of a larger batch begins somewhere in the middle of its texts.
    assert of(data.slice(10, 50)) == of(data.slice(10, 50).combine_chunks().take(pa.array(range(50))))


def test_it_is_the_same_in_later_versions():
    """Fingerprints are kept for years. If this changes, KIND has to change too, or unchanged data looks changed."""
    assert of(table()) == "table:5dabca7f133c98e567dee2a988b278bc3e8"
    assert of(table(0)) == "table:" + "0" * 33


@pytest.mark.parametrize("name", ["id", "amount", "name", "day", "seen", "open"])
def test_every_value_counts(name):
    data = table(100)
    place = data.column_names.index(name)
    values = data[name].to_pylist()
    changed = {
        "id": -1,
        "amount": 1.5000000000000002,
        "name": "12345678 ",
        "day": datetime.date(2026, 1, 2),
        "seen": WHEN + datetime.timedelta(microseconds=1),
        "open": None if values[50] is not None else True,
    }[name]
    assert values[50] != changed
    values[50] = changed
    assert of(data.set_column(place, name, pa.array(values, data[name].type))) != of(data)


def test_texts_that_are_nearly_the_same():
    texts = ["", "\0", "\0\0", "a", "a\0", "ab", "ba", "12345678", "12345678\0", "1234567812345678", "x" * LONG]
    texts += ["x" * (LONG - 1) + "y", "x" * (LONG + 1), "x" * LONG + "y", None]
    found = {of(pa.table({"a": pa.array([text], pa.string())})) for text in texts}
    assert len(found) == len(texts)


def test_a_missing_value_is_not_a_value_and_columns_have_an_order():
    numbers = [of(pa.table({"a": pa.array([value], pa.int64())})) for value in (0, None, 1)]
    assert len(set(numbers)) == 3
    one, two = pa.array([1]), pa.array([2])
    assert of(pa.table({"a": one, "b": two})) != of(pa.table({"a": two, "b": one}))
    # Two rows that change places between columns, and two that are in the table twice.
    assert of(pa.table({"a": [1, 2], "b": [1, 2]})) != of(pa.table({"a": [1, 2], "b": [2, 1]}))
    assert of(pa.table({"a": [1, 1, 2]})) != of(pa.table({"a": [1, 2, 2]}))
