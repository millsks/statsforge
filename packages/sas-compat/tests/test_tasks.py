"""The forms that write Python. tests/test_data_viewer.py tries them in a browser."""

import json
import subprocess
import sys

import numpy as np
import pandas as pd
import pyreadstat
import pytest
from statsforge_sas import room, tasks
from statsforge_sas.database import DatabaseTable, DataError

pytest.importorskip("matplotlib")
pytest.importorskip("scipy")
ROWS = 120


@pytest.fixture
def library(tmp_path, monkeypatch):
    frame = pd.DataFrame(
        {
            "REGION": np.resize(["EAST", "WEST", "<b>North</b>", "it's"], ROWS),
            "FLAG": np.resize(["Y", "N", "N"], ROWS),
            "AMOUNT": [None if n % 10 == 0 else n * 1.5 for n in range(ROWS)],
            "SCORE": [float(n * n % 37) for n in range(ROWS)],
        }
    )
    labels = {"AMOUNT": "Amount in dollars", "REGION": "Sales region"}
    pyreadstat.write_xport(frame, tmp_path / "sales.xpt", column_labels=labels, file_format_version=5)
    frame.to_parquet(tmp_path / "plain.parquet")
    frame.head(0).to_parquet(tmp_path / "empty.parquet")
    monkeypatch.setenv("STATSFORGE_LIBRARIES", json.dumps({"made": {"kind": "sas", "path": str(tmp_path)}}))
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER", raising=False)
    return frame


def asked(task, where=(), table="sales", **choices):
    """What the browser sends for a form that nobody changed, apart from ``choices``."""
    form = next(one for one in tasks.forms() if one["name"] == task)
    start = {
        field["name"]: list(field["start"]) if field["kind"] == "choices" else field["start"]
        for field in form["fields"]
    }
    return tasks.run("made", table, task, start | choices, list(where))


EACH = {
    "means": {"var": ["AMOUNT", "SCORE"], "class_": ["REGION"]},
    "freq": {"down": "REGION", "across": "FLAG", "chisq": True},
    "totals": {"rows": ["REGION", "FLAG"], "value": "AMOUNT", "statistics": ["sum", "mean"], "count": True},
    "univariate": {"var": "AMOUNT", "normal": True},
    "chart": {"x": "REGION", "y": "AMOUNT", "by": "FLAG"},
}


def test_every_task_is_tried():
    assert set(EACH) == set(tasks.TASKS)
    json.dumps(tasks.forms())


@pytest.mark.parametrize("task", EACH)
def test_the_code_makes_the_same_result(task, library):
    found = asked(task, [["SCORE", ">=", "2"], ["REGION", "!=", "WEST"]], **EACH[task])
    *steps, last = found["code"].rstrip().splitlines()
    names = {}
    exec("\n".join(steps), names)  # noqa: S102
    assert names[last]._repr_html_().count("<td") == found["html"].count("<td") > 0
    assert set(names["table"]["REGION"]) == {"EAST", "<b>North</b>", "it's"}
    assert all(len(line) <= 120 for line in found["code"].splitlines())
    assert "<b>North" not in found["html"]  # text from the data stays text


def test_what_the_code_looks_like(library):
    assert asked("means", var=["AMOUNT"], class_=["REGION"], statistics=["n", "mean"])["code"] == (
        "from statsforge_sas import lib\n"
        "from statsforge_sas import procedures as proc\n\n"
        "table = lib('made')['sales'].read(columns=['AMOUNT', 'REGION'])\n\n"
        "result = proc.means(\n"
        "    table,\n"
        "    var=['AMOUNT'],\n"
        "    class_=['REGION'],\n"
        "    statistics=['n', 'mean'],\n"
        "    labels={'AMOUNT': 'Amount in dollars', 'REGION': 'Sales region'},\n"
        ")\n"
        "result\n"
    )
    assert "Amount in dollars" in asked("means", var=["AMOUNT"])["html"]


def test_numbers_are_right(library):
    html = asked("totals", [["FLAG", "=", "Y"]], rows=["REGION"], value="AMOUNT", statistics=["sum"])["html"]
    kept = library[library["FLAG"] == "Y"]
    for total in kept.groupby("REGION")["AMOUNT"].sum():
        assert f">{total:g}<" in html


@pytest.mark.parametrize(
    "choices",
    [
        {"x": "REGION"},
        {"kind": "bar", "x": "REGION", "y": "AMOUNT", "statistic": "mean"},
        {"kind": "pie", "x": "FLAG"},
        {"kind": "line", "x": "SCORE", "y": "AMOUNT", "statistic": "max"},
        {"kind": "scatter", "x": "SCORE", "y": "AMOUNT", "by": "FLAG", "statistic": "mean"},
        {"kind": "histogram", "x": "AMOUNT", "y": "SCORE", "by": "FLAG"},  # left from another kind, and hidden now
        {"kind": "box", "x": "REGION", "y": "AMOUNT", "by": "FLAG", "title": 'Said "no"'},
    ],
    ids=lambda one: one.get("kind", "count"),
)
def test_charts(choices, library):
    assert "<img" in asked("chart", **choices)["html"]


@pytest.mark.parametrize("task", EACH)
def test_without_labels(task, library):
    code = asked(task, table="plain", **EACH[task])["code"]
    assert "labels" not in code


@pytest.mark.parametrize(
    ("task", "choices", "message"),
    [
        ("means", {}, "Choose something for “Columns to summarize”"),
        ("means", {"var": ["REGION"]}, "REGION doesn't hold numbers"),
        ("means", {"var": ["AMOUNT"], "statistics": ["sum); import os"]}, "isn't a choice for “Show”"),
        ("means", {"var": [["AMOUNT"]]}, "can't be read"),
        ("means", {"var": "AMOUNT"}, "can't be read"),
        ("freq", {"down": "GONE"}, "There is no column 'GONE'"),
        ("freq", {"down": "REGION", "across": "REGION"}, "two different columns"),
        ("chart", {"x": ""}, "Choose something for “Groups, or the x axis”"),
        ("chart", {"x": "REGION", "kind": "scatter", "y": "AMOUNT"}, "REGION"),
    ],
)
def test_choices_that_cant_work(task, choices, message, library):
    with pytest.raises((DataError, ValueError), match=message):
        asked(task, **choices)


def test_no_rows(library):
    for where, table in (([["SCORE", ">", "999"]], "sales"), ([], "empty")):
        with pytest.raises(DataError, match="There are no rows to work with"):
            asked("freq", where, table, down="REGION")
    with pytest.raises(DataError, match="no such task"):
        tasks.run("made", "sales", "gone")


def test_it_stops_before_memory_runs_out(library, monkeypatch):
    monkeypatch.setattr(room, "free_memory", lambda: 100)
    with pytest.raises(DataError, match="more memory than your session has left"):
        asked("freq", down="REGION")


def test_a_database_gets_the_filters_and_only_the_columns_that_are_needed(monkeypatch):
    about = [("region", "text", "Region"), ("amount", "numeric(12,2)", ""), ("secret", "text", "")]
    about = [{"name": name, "type": kind, "label": label} for name, kind, label in about]
    reads = []

    def read(self, columns=None, where=None, limit=None):
        reads.append((columns, where, limit))
        return pd.DataFrame({"region": ["EAST", "WEST"], "amount": [1.5, 2.5]})

    monkeypatch.setattr(DatabaseTable, "columns", about)
    monkeypatch.setattr(DatabaseTable, "read", read)
    monkeypatch.setenv("STATSFORGE_LIBRARIES", json.dumps({"made": {"kind": "postgres"}}))
    asked("totals", [["secret", "=", "x"]], rows=["region"], value="amount")
    assert reads == [(["region", "amount"], [("secret", "=", "x")], None)]


def test_through_its_own_process(library):
    request = {"library": "made", "table": "sales", "task": "freq", "choices": {"down": "FLAG"}, "where": []}
    command = [sys.executable, "-m", "statsforge_sas.viewer"]
    done = subprocess.run(command, input=json.dumps(request), capture_output=True, text=True)
    assert set(json.loads(done.stdout)) == {"code", "html", "notes"}
