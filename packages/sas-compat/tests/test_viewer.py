"""What the data viewer reads. tests/test_data_viewer.py tries it in a browser."""

import datetime as dt
import json
import subprocess
import sys

import numpy as np
import pandas as pd
import pyreadstat
import pytest
from statsforge_sas import viewer
from statsforge_sas.database import DataError
from statsforge_sas.library import lib

ROWS = 60


@pytest.fixture
def data():
    start = pd.Timestamp("2026-01-01 08:30")
    days = [dt.date(2026, 1, 1) + dt.timedelta(n) if n % 7 else None for n in range(ROWS)]
    return pd.DataFrame(
        {
            "number": [None if n % 9 == 0 else n / 2 for n in range(ROWS)],
            "words": np.resize(["East", "west", "", None, "50% off_now", "a'b\"c\\d"], ROWS),
            "day": days,
            "moment": [start + pd.Timedelta(hours=n) if n % 5 else None for n in range(ROWS)],
            "clock": [dt.time(n % 24, 30) if n % 6 else None for n in range(ROWS)],
            "flag": np.resize([True, False], ROWS),
        }
    )


@pytest.fixture
def library(data, tmp_path, monkeypatch):
    folder = tmp_path / "library"
    folder.mkdir()
    data.to_parquet(folder / "all.parquet")
    data.head(0).to_parquet(folder / "empty.parquet")
    labels = {"number": "A number", "day": "The day"}
    plain = data[["number", "words", "day"]].assign(words=data["words"].fillna(""))
    pyreadstat.write_xport(plain, folder / "sas.xpt", column_labels=labels, file_format_version=5)
    monkeypatch.setenv("STATSFORGE_LIBRARIES", json.dumps({"made": {"kind": "sas", "path": str(folder)}}))
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER", raising=False)
    return folder


def test_tables(library):
    assert viewer.tables("made") == ["all", "empty", "sas"]


def test_a_sas_file(library):
    found = viewer.rows("made", "sas", limit=10)
    assert [(one["name"], one["label"], one["kind"]) for one in found["columns"]] == [
        ("number", "A number", "number"),
        ("words", "", "text"),
        ("day", "The day", "date"),
    ]
    assert found["columns"][2]["format"].startswith("DATE")
    assert found["rows"][1] == ["0.5", "west", "2026-01-02"] and found["rows"][0][0] is None
    assert len(found["rows"]) == 10 and found["more"] and found["searched"] is None


def test_what_values_look_like(library):
    found = viewer.rows("made", "all")
    assert [one["kind"] for one in found["columns"]] == ["number", "text", "date", "date and time", "time", "yes or no"]
    assert found["rows"][1] == ["0.5", "west", "2026-01-02", "2026-01-01 09:30:00", "01:30:00", "no"]
    assert found["rows"][0][3:5] == [None, None]
    assert (found["total"], found["more"], len(found["rows"])) == (ROWS, False, ROWS)


FILTERS = [
    ("number", "=", "2"),
    ("number", "!=", "2"),
    ("number", "<", "3.5"),
    ("number", ">=", "$20"),
    ("number", "missing", ""),
    ("number", "present", ""),
    ("words", "=", "East"),
    ("words", "!=", "East"),
    ("words", "=", "a'b\"c\\d"),
    ("words", "<", "b"),
    ("words", ">=", "East"),
    ("words", "contains", "% off_"),
    ("words", "contains", "."),
    ("words", "missing", ""),
    ("words", "present", ""),
    ("day", "=", "2026-01-05"),
    ("day", "!=", "2026-01-05"),
    ("day", ">", "2026-02-01"),
    ("day", "missing", ""),
    ("moment", "<=", "2026-01-01 14:30"),
    ("moment", "!=", "2026-01-01 14:30"),
    ("clock", ">", "14:30"),
    ("clock", "=", "14:30"),
    ("clock", "!=", "14:30"),
    ("flag", "=", "yes"),
    ("flag", "=", "No"),
]


@pytest.mark.parametrize("one", FILTERS, ids=lambda one: " ".join(one))
@pytest.mark.parametrize("table", ["all", "sas"])
def test_the_copied_code_gives_the_same_rows(one, table, library):
    if one[0] not in lib("made")[table].labels:
        pytest.skip("only in the other table")
    found = viewer.rows("made", table, [one])
    names = {}
    exec(found["code"], names)  # noqa: S102
    again = [[*row] for row in zip(*(viewer._shown(names["table"][name]) for name in names["table"]), strict=True)]
    assert again == found["rows"]
    everything = one[1:] == ("contains", ".")
    assert (len(again) < ROWS) and (everything or again)


def test_filters_add_up(library):
    found = viewer.rows("made", "all", [["number", ">", "5"], ["words", "=", "East"]])
    assert found["rows"] and all(float(row[0]) > 5 and row[1] == "East" for row in found["rows"])
    assert "number" in found["code"] and "words" in found["code"]


@pytest.mark.parametrize(
    ("one", "message"),
    [
        (["number", "=", "lots"], "number needs a number, such as 1000 or 0.5, not 'lots'"),
        (["number", "=", "nan"], "number needs a number"),
        (["number", "contains", "1"], "number isn't text"),
        (["day", ">", "January"], "day needs a date, such as 2026-01-31"),
        (["flag", "=", "maybe"], "flag needs yes or no"),
        (["words", "=", " "], "Give a value for words"),
        (["gone", "=", "1"], "There is no column 'gone'"),
        (["number", "; drop", "1"], "Each filter is"),
        ("number", "Each filter is"),
    ],
)
def test_filters_that_cant_work(one, message, library):
    with pytest.raises(DataError, match=message):
        viewer.rows("made", "all", [one])


def test_an_empty_table_has_columns(library):
    found = viewer.rows("made", "empty")
    assert len(found["columns"]) == 6 and found["rows"] == [] and not found["more"]
    assert viewer.rows("made", "empty", [["words", "=", "x"]])["rows"] == []


def test_large_tables_are_read_in_parts(tmp_path, monkeypatch):
    rows = 30_000
    frame = pd.DataFrame({"n": np.arange(float(rows)), "t": np.resize(["a", "b"], rows)})
    pyreadstat.write_xport(frame, tmp_path / "long.xpt", file_format_version=5)
    monkeypatch.setenv("STATSFORGE_LIBRARIES", json.dumps({"made": {"kind": "sas", "path": str(tmp_path)}}))
    pieces = list(lib("made")["long"].pieces(1000))
    assert len(pieces) > 3 and pd.concat(pieces)["n"].tolist() == frame["n"].tolist()
    assert viewer.rows("made", "long", [["n", ">=", "29998"]], 10)["rows"] == [["29998", "a"], ["29999", "b"]]

    monkeypatch.setattr(viewer, "SEARCH_SECONDS", -1)
    found = viewer.rows("made", "long", [["n", ">=", "29998"]], 10)
    assert found["rows"] == [] and found["more"] and 0 < found["searched"] < rows


def test_copies_give_the_same(library, tmp_path, monkeypatch):
    before = viewer.rows("made", "sas", [["number", ">", "4"]])
    monkeypatch.setenv("STATSFORGE_TEAM_FOLDER", str(tmp_path / "team"))
    lib("made")["sas"].convert()
    after = viewer.rows("made", "sas", [["number", ">", "4"]])
    assert (after["rows"], after["columns"]) == (before["rows"], before["columns"])
    assert viewer.rows("made", "sas", limit=5)["total"] == ROWS  # a copy knows how many there are


def test_never_too_much_for_a_browser(tmp_path, monkeypatch):
    pd.DataFrame(np.zeros((900, 500)), columns=[f"c{n}" for n in range(500)]).to_parquet(tmp_path / "wide.parquet")
    monkeypatch.setenv("STATSFORGE_LIBRARIES", json.dumps({"made": {"kind": "sas", "path": str(tmp_path)}}))
    found = viewer.rows("made", "wide", limit=5000)
    assert len(found["rows"]) == found["most"] == 400 and found["more"]


def test_long_text_is_cut():
    assert viewer._text("x" * 10_000) == "x" * viewer.MOST_TEXT + "…"


def test_problems_are_answers(library):
    (library / "broken.sas7bdat").write_bytes(b"no")
    asked = {"library": "made", "table": "broken"}
    done = subprocess.run(
        [sys.executable, "-m", "statsforge_sas.viewer"], input=json.dumps(asked), capture_output=True, text=True
    )
    assert "isn't a SAS dataset" in json.loads(done.stdout)["message"]
    for asked in ({"library": "gone"}, {"library": "made", "table": "gone"}):
        done = subprocess.run(
            [sys.executable, "-m", "statsforge_sas.viewer"], input=json.dumps(asked), capture_output=True, text=True
        )
        assert json.loads(done.stdout)["message"].startswith("No ")
