"""Tables on disk give what tables in memory give, and never need the memory for it."""

import gzip
import json
import os
import random
import subprocess
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyreadstat
import pytest
from statsforge_sas import DataError, large, lib, room
from statsforge_sas import datastep as ds
from statsforge_sas import procedures as proc

DATA = Path(__file__).parent / "data"
DATASETS = sorted(file.name.removesuffix(".gz") for file in DATA.glob("*.gz") if "sas7bcat" not in file.name)


@pytest.fixture(autouse=True)
def scratch(tmp_path, monkeypatch):
    """A disk for each test. Another one would only be found after a restart."""
    place = tmp_path / "it's here"
    monkeypatch.setenv("STATSFORGE_SCRATCH", str(place))
    monkeypatch.setattr(large, "_folder", None)
    monkeypatch.setattr(large, "_connection", None)
    return place


@pytest.fixture
def library(tmp_path, monkeypatch):
    drive, team = tmp_path / "drive", tmp_path / "team"
    drive.mkdir(), team.mkdir()
    monkeypatch.setenv("STATSFORGE_LIBRARIES", json.dumps({"s": {"kind": "sas", "path": str(drive)}}))
    monkeypatch.setenv("STATSFORGE_TEAM_FOLDER", str(team))
    return drive


def quietly(work):
    with warnings.catch_warnings(record=True) as told:
        warnings.simplefilter("always")
        return work(), [str(one.message) for one in told]


def same(disk, memory):
    pd.testing.assert_frame_equal(disk, memory, check_dtype=False, check_exact=True)


# --- Reading ------------------------------------------------------------------


@pytest.mark.parametrize("name", DATASETS)
@pytest.mark.parametrize("converted", [False, True])
def test_sas_files_hold_what_an_ordinary_read_holds(library, scratch, name, converted):
    (library / name).write_bytes(gzip.decompress((DATA / f"{name}.gz").read_bytes()))
    dataset = lib("s")[Path(name).stem]
    try:
        memory, _ = quietly(lambda: dataset.read(labels=False))
    except DataError:
        with pytest.raises(DataError):
            quietly(dataset.on_disk)
        return
    if converted:
        quietly(dataset.convert)
    disk, _ = quietly(dataset.on_disk)
    assert len(disk) == len(memory) and disk.columns == list(memory.columns)
    assert disk.labels == dataset.labels and disk.formats == dataset.formats
    found = disk.read()
    for column in memory:
        assert_alike(found[column], memory[column])
    assert not [file for file in scratch.rglob("*.parquet") if file != disk.path]


def assert_alike(disk, memory):
    """A missing value is None, NaN or NaT, depending on the way it took."""
    left, right = (one.astype(object).where(one.notna(), None).tolist() for one in (disk, memory))
    assert left == right


def test_dates_are_decided_by_the_whole_file(library):
    """The first part fits and the last doesn't. In memory that's one decision, so it is here too."""
    rows = large.GROUP + 5
    days = np.zeros(rows)
    days[-1] = 1e9  # far beyond the year 9999
    hours = np.full(rows, 3600.0)
    hours[-1] = 100 * 3600.0  # a length of time, and no time of day
    path = library / "made.xpt"
    formats = {"DAY": "DATE9.", "HOURS": "TIME8.", "GOOD": "DATE9."}
    pyreadstat.write_xport(
        pd.DataFrame({"DAY": days, "HOURS": hours, "GOOD": days * 0}), str(path), variable_format=formats
    )
    dataset = lib("s")["made"]
    disk, told = quietly(dataset.on_disk)
    memory, _ = quietly(dataset.read)
    assert any("DAY (DATE9.)" in text and "HOURS" not in text for text in told)
    for place in (0, rows - 1):
        for column in memory:
            one = disk.read([column])[column]
            assert one.iloc[place] == memory[column].iloc[place]


def test_parquet_files_are_used_where_they_are(library, scratch):
    frame = pd.DataFrame({"a": [1, 2, 3], "b": ["x", None, "z"]})
    frame.to_parquet(library / "made.parquet")
    dataset = lib("s")["made"]
    disk = dataset.on_disk()
    same(disk.read(), frame)
    del disk
    assert (library / "made.parquet").exists()
    assert dataset.on_disk(columns=["B"]).columns == ["b"]


def test_one_column_and_the_first_rows():
    disk = large.save(pd.DataFrame({"Amount": range(10), "b": list("abcdefghij")}))
    assert len(disk) == 10 and list(disk) == disk.columns == ["Amount", "b"]
    assert disk["Amount"].sum() == 45 and disk.head(2)["b"].tolist() == ["a", "b"] and disk.head(0).empty
    assert disk.read(["amount"]).columns.tolist() == ["Amount"]
    assert [len(piece) for piece in disk.pieces(4)] == [4, 4, 2]
    assert "10 rows and 2 columns on disk" in repr(disk)
    with pytest.raises(AttributeError, match="no 'groupby'"):
        disk.groupby("b")
    with pytest.raises(TypeError, match="Name one column"):
        disk[["Amount"]]


def test_files_go_with_their_tables(scratch):
    disk = large.save(pd.DataFrame({"a": [1]}))
    path = disk.path
    assert path.exists() and scratch in path.parents
    del disk
    assert not path.exists()


def test_what_an_ended_notebook_left_is_removed(scratch):
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    old, mine = (scratch / f"statsforge-large-{pid}-x" for pid in (gone.pid, os.getppid()))
    for folder in (old, mine):
        folder.mkdir(parents=True)
    large.save(pd.DataFrame({"a": [1]}))
    assert not old.exists() and mine.exists()


# --- SQL ----------------------------------------------------------------------


def test_joins_and_summaries():
    trades = large.save(pd.DataFrame({"customer": [1, 2, 1, 3], "amount": [10, 20, 30, 40]}))
    people = pd.DataFrame({"customer": [1, 2], "name": ["Lee", "Kim"]})
    both = large.sql(
        "SELECT name, sum(amount) AS total FROM t JOIN p USING (customer) GROUP BY name ORDER BY name",
        t=trades,
        p=people,
    )
    assert both.read().to_dict("list") == {"name": ["Kim", "Lee"], "total": [20.0, 40.0]}
    assert pa.types.is_floating(both.schema.field("total").type)  # not a long decimal
    assert trades.sql("SELECT count(*) AS n FROM data")["n"].tolist() == [4]
    assert large.sql("SELECT * FROM t WHERE amount > 99", t=trades).read().columns.tolist() == ["customer", "amount"]
    with pytest.raises(ValueError, match="one query that has rows"):
        large.sql("CREATE TABLE x (a int)")
    t, p = trades.duckdb(), large.save(people).duckdb()
    assert t.join(p, "customer").count("*").fetchall() == [(3,)]


def test_saving_every_kind():
    frame = pd.DataFrame({"a": [1, 2, 3], "b": [1.5, None, 2.5]})
    disk = large.save(frame, "first")
    assert large.save(disk) is disk and disk.name == "first"
    same(large.save(disk.duckdb()).read(), frame)
    same(large.save(iter([frame[:1], frame[1:]])).read(), frame)
    with pytest.raises(DataError, match="same columns"):
        large.save([frame, frame[["a"]]])
    with pytest.raises(DataError, match="different kinds of values in a"):
        large.save([frame, frame.assign(a="text")])
    with pytest.raises(ValueError, match="no rows"):
        large.save([])


def test_polars():
    polars = pytest.importorskip("polars")
    disk = large.save(pd.DataFrame({"a": [1, 2, 3]}))
    lazy = disk.polars().filter(polars.col("a") > 1)
    assert large.save(lazy)["a"].tolist() == [2, 3]


# --- The same as in memory ------------------------------------------------------


@pytest.mark.parametrize("seed", range(40))
def test_sorting(seed):
    chance = random.Random(seed)  # noqa: S311
    count = chance.choice([0, 1, 30, 200])
    frame = pd.DataFrame(
        {
            "text": pd.Series(
                [chance.choice(["a", "B", "b ", "b", "", " ", None, "é", "z\U0001f389", "ab"]) for _ in range(count)],
                dtype="str",
            ),
            "number": pd.Series(
                [chance.choice([1.0, 2.5, -1.0, 0.0, -0.0, None, 1e300]) for _ in range(count)], dtype=float
            ),
            "day": pd.Series(
                [chance.choice([pd.Timestamp("2026-01-01"), pd.NaT, pd.Timestamp("1950-05-05")]) for _ in range(count)],
                dtype="datetime64[us]",
            ),
            "place": range(count),
        }
    )
    by = chance.sample(["text", "number", "day"], chance.randint(1, 3))
    options = {"descending": chance.sample(by, chance.randint(0, len(by))), "nodupkey": chance.random() < 0.4}
    found = ds.sort(large.save(frame), by, **options)
    assert found["place"].tolist() == ds.sort(frame, by, **options)["place"].tolist()


def test_sorting_keeps_what_is_known():
    disk = large.write([pa.table({"Key": [2, 1]})], "trades", labels={"Key": "The key"}, formats={"Key": "4."})
    found = ds.sort(disk, "key")
    assert (found.name, found.labels, found.formats) == ("trades", {"Key": "The key"}, {"Key": "4."})
    with pytest.raises(TypeError, match="works in memory"):
        ds.merge(disk, found, by="key")


@pytest.fixture(scope="module")
def rows():
    draw = np.random.default_rng(5)
    count = 5_000
    frame = pd.DataFrame(
        {
            "region": pd.Series(draw.choice(["EAST", "WEST", "", "north"], count), dtype="str"),
            "segment": draw.integers(0, 4, count),
            "amount": draw.gamma(2, 500, count).round(2),
            "age": draw.integers(18, 90, count),
            "big": draw.normal(1e6, 1, count),
        }
    )
    frame["risk"] = 0.02 * frame["amount"] + 0.1 * frame["age"] + draw.normal(0, 5, count)
    frame["late"] = (frame["risk"] > 30).astype(int)
    for name in ("amount", "risk"):
        frame.loc[draw.choice(count, 50, replace=False), name] = np.nan
    return frame


def alike(disk, memory):
    """To the last digits but two or three, because sums go in another order."""
    assert list(disk.tables) == list(memory.tables)
    for name, table in memory.tables.items():
        pd.testing.assert_frame_equal(disk.tables[name], table, check_dtype=False, rtol=1e-9)


@pytest.mark.parametrize(
    "ask",
    [
        lambda data: proc.means(data),
        lambda data: proc.means(
            data, ["amount", "risk"], ["region", "segment"], ("n", "mean", "median", "clm", "mode")
        ),
        lambda data: proc.means(data, "amount", "region", missing=True),
        lambda data: proc.freq(data, "region * segment", chisq=True),
        lambda data: proc.freq(data, "segment", weight="amount"),
        lambda data: proc.univariate(data, "amount", normal=True),
        lambda data: proc.logistic(data, "late", ["amount", "age"], event=1),
    ],
)
def test_procedures(rows, ask):
    alike(ask(large.save(rows)), ask(rows))


@pytest.mark.parametrize("options", [{}, {"intercept": False}, {"vif": True, "clb": True}])
@pytest.mark.parametrize("x", [["amount"], ["amount", "age", "big"]])
def test_regression_in_parts(rows, monkeypatch, x, options):
    memory = proc.reg(rows, "risk", x, plots=False, **options)
    disk = large.save(rows)
    monkeypatch.setattr(large.DiskTable.pieces, "__defaults__", (700, None))
    found = proc.reg(disk, "risk", x, **options)
    assert found.output is None
    for name, table in memory.tables.items():
        pd.testing.assert_frame_equal(found.tables[name], table, check_dtype=False, rtol=1e-7)


def test_regression_says_the_same_about_mistakes(rows):
    twice = rows.assign(twice=rows["amount"] * 2, same=1.0)
    for data in (twice, large.save(twice)):
        with pytest.raises(ValueError, match="twice can be worked out from"):
            proc.reg(data, "risk", ["amount", "twice"])
        with pytest.raises(ValueError, match="Every value of same"):
            proc.reg(data, "same", "amount")
        with pytest.raises(TypeError, match="region has to hold numbers"):
            proc.reg(data, "risk", "region")
        with pytest.raises(ValueError, match="needs more than"):
            proc.reg(
                data.head(2) if isinstance(data, pd.DataFrame) else large.save(data.head(2)), "risk", ["amount", "age"]
            )


# --- Room -----------------------------------------------------------------------


def test_the_limit_of_a_container_counts(tmp_path):
    for name, text in {
        "memory.max": "4000000000",
        "memory.current": "3000000000",
        "memory.stat": "anon 1\ninactive_file 500000000",
    }.items():
        (tmp_path / name).write_text(text)
    assert room._in_container(tmp_path) == 1_500_000_000
    (tmp_path / "memory.max").write_text("max")
    assert room._in_container(tmp_path) is None
    (tmp_path / "cpu.max").write_text("150000 100000")
    assert room.cores(tmp_path) in (1, 2)
    assert room.in_bytes("20Gi") == 20 * 1024**3 and room.in_bytes("5G") == 5 * 1000**3 and room.in_bytes("") is None


def test_a_read_that_does_not_fit_says_so_first(library, monkeypatch):
    frame = pd.DataFrame({"a": np.random.default_rng(1).random(200_000), "b": "some text"})
    frame.to_parquet(library / "made.parquet")
    pyreadstat.write_xport(frame[:100_000], str(library / "sas.xpt"))
    disk = large.save(frame)
    for read in (lib("s")["made"].read, lib("s")["sas"].read, disk.read):
        monkeypatch.setattr(room, "free_memory", lambda: 1_000_000)
        with pytest.warns(room.LargeData, match=r"needs about .* and this session has 1 MB left.*on_disk") as told:
            read()
        assert told[0].filename == __file__
        monkeypatch.setattr(room, "free_memory", lambda: 1 << 40)
        assert not quietly(read)[1]
    monkeypatch.setattr(room, "free_memory", lambda: 4_000_000)
    assert quietly(disk.read)[1] and not quietly(lambda: disk.read(["a"]))[1]  # fewer columns can fit


def test_a_full_disk_says_so(monkeypatch, scratch):
    monkeypatch.setenv("STATSFORGE_SCRATCH_SIZE", "10M")
    frame = pd.DataFrame({"a": np.random.default_rng(1).random(400_000)})
    small = large.save(frame[:100_000])
    with pytest.raises(DataError, match="doesn't fit on this session's disk"):
        large.save(iter([frame] * 10), "Trades")
    assert [file for file in scratch.rglob("*.parquet")] == [small.path]


WORK = """
import json, resource, sys
import numpy as np, pandas as pd
from statsforge_sas import datastep, large, procedures, room

LEFT = 700 << 20
room.free_memory = lambda: LEFT
draw = np.random.default_rng(1)
def parts():
    for part in range(60):
        rows = 200_000
        yield pd.DataFrame({
            "customer": draw.integers(0, 1_000_000, rows), "amount": draw.random(rows), "balance": draw.random(rows),
            "risk": draw.random(rows),
            "account": pd.Series(draw.integers(10**15, 10**16, rows).astype(str), dtype="str"),
            "region": pd.Series(draw.choice(["EAST", "WEST"], rows), dtype="str"),
        })
trades = large.save(parts(), "trades")
need = trades._need(trades.columns)
people = large.save(pd.DataFrame({"customer": range(1_000_000), "segment": np.arange(1_000_000) % 7}))
ordered = datastep.sort(trades, ["account", "customer"])
both = large.sql("SELECT * FROM t JOIN p USING (customer)", t=trades, p=people)
total = both.sql("SELECT segment, count(*) AS n, sum(amount) AS amount FROM data GROUP BY segment ORDER BY segment")
fit = procedures.reg(trades, "risk", ["amount", "balance"])
first = ordered.head(3)["account"].tolist()
print(json.dumps({
    "most": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024),
    "need": need, "rows": [len(trades), len(ordered), len(both), int(total["n"].sum())],
    "sorted": first == sorted(first), "used": int(fit.tables["NObs"]["count"].iloc[1]),
}))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Sessions don't run on Windows")
def test_a_table_several_times_larger_than_the_memory(tmp_path):
    """12 million rows, sorted, joined, summarized and modeled."""
    environment = os.environ | {"STATSFORGE_SCRATCH": str(tmp_path)}
    done = subprocess.run([sys.executable, "-c", WORK], capture_output=True, text=True, env=environment)
    assert done.returncode == 0, done.stderr[-3000:]
    found = json.loads(done.stdout)
    assert found["rows"] == [12_000_000] * 4 and found["used"] == 12_000_000 and found["sorted"]
    # Less than the table alone would need, for everything. macOS also counts memory that was given back.
    assert found["most"] < found["need"] * (0.9 if sys.platform == "darwin" else 0.65), found
