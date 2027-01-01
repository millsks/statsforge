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


def asked(task, where=(), table="sales", joins=(), **choices):
    """What the browser sends for a form that nobody changed, apart from ``choices``."""
    form = next(one for one in tasks.forms() if one["name"] == task)
    start = {
        field["name"]: list(field["start"]) if field["kind"] == "choices" else field["start"]
        for field in form["fields"]
    }
    return tasks.run("made", table, task, start | choices, list(where), list(joins))


EACH = {
    "means": {"var": ["AMOUNT", "SCORE"], "class_": ["REGION"]},
    "freq": {"down": "REGION", "across": "FLAG", "chisq": True},
    "totals": {"rows": ["REGION", "FLAG"], "value": "AMOUNT", "statistics": ["sum", "mean"], "count": True},
    "reg": {"y": "AMOUNT", "x": ["SCORE"], "clb": True, "vif": True},
    "logistic": {"y": "FLAG", "event": "Y", "x": ["SCORE", "REGION"], "param": "ref"},
    "rows": {"columns": ["REGION", "AMOUNT"], "by": "AMOUNT", "down": True},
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
        ("reg", {"y": "AMOUNT", "x": ["AMOUNT"]}, "in the model once"),
        ("logistic", {"y": "FLAG", "x": ["SCORE"]}, "Choose something for “Value to predict”"),
        ("logistic", {"y": "FLAG", "x": ["SCORE"], "event": "Q"}, "FLAG is never 'Q'. It has N, Y"),
        ("logistic", {"y": "AMOUNT", "x": ["SCORE"], "event": "yes"}, "AMOUNT needs a number"),
        ("logistic", {"y": "FLAG", "x": ["REGION"], "event": "Y", "class_": ["SCORE"]}, "Choose SCORE under"),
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
    assert set(json.loads(done.stdout)) == {"code", "html", "notes", "said"}


# --- Joining tables ------------------------------------------------------------------------------


@pytest.fixture
def regions(library, tmp_path):
    """One row for each region, except that EAST has two in ``twice``."""
    about = pd.DataFrame(
        {
            "REGION": ["EAST", "WEST", "SOUTH"],
            "BOSS": ["Ana", "Ben", "Cam"],
            "SCORE": [1.0, 2.0, 3.0],
            "CODE": ["E", "W", "S"],
        }
    )
    about.to_parquet(tmp_path / "regions.parquet")
    pd.concat([about, about.head(1)]).to_parquet(tmp_path / "twice.parquet")
    flags = pd.DataFrame({"flag": ["Y", "N"], "MEANS": ["yes", "no"]})
    flags.to_parquet(tmp_path / "flags.parquet")
    return library


def join(table="regions", on=(("REGION", "REGION"),), keep="left"):
    return {"library": "made", "table": table, "on": [list(pair) for pair in on], "keep": keep}


def test_columns_from_another_table(regions):
    found = asked("totals", joins=[join()], rows=["BOSS"], value="AMOUNT")
    assert found["said"] == "60 of 120 rows have a match in regions." and found["notes"] == []
    assert "other = lib('made')['regions'].read(columns=['REGION', 'BOSS'])" in found["code"]
    assert "table = table.merge(other, how='left', on=['REGION'])" in found["code"]
    assert "Missing" in found["html"] and "Cam" not in found["html"]
    ana = regions[regions["REGION"] == "EAST"]["AMOUNT"].sum()
    assert f">{ana:g}<" in found["html"]
    only = asked("totals", joins=[join(keep="inner")], rows=["BOSS"], value="AMOUNT")
    assert "Missing" not in only["html"] and only["said"] == found["said"]


def test_rows_that_match_several_times_are_mentioned(regions):
    for keep, rows in (("left", 150), ("inner", 90)):
        found = asked("totals", joins=[join("twice", keep=keep)], rows=["BOSS"], value="AMOUNT")
        assert "60 of 120 rows" in found["said"]
        assert (
            "match more than one row in twice" in found["notes"][0]
            and f"There are {rows} rows now" in found["notes"][0]
        )


def test_other_names_and_several_tables(regions):
    joins = [join(), join("flags", [("FLAG", "flag")])]
    found = asked("freq", [["SCORE", ">", "3"]], joins=joins, down="MEANS", across="SCORE_regions")
    assert "left_on=['FLAG'], right_on=['flag_flags']" in found["code"]
    assert "rename(columns={'SCORE': 'SCORE_regions'})" in found["code"] and ">yes<" in found["html"]
    assert found["said"].count("have a match") == 2
    # One can match a column that another one added.
    joins = [join(), join("twice", [("CODE", "CODE")])]
    assert "BOSS_twice" in asked("freq", joins=joins, down="BOSS_twice")["code"]


@pytest.mark.parametrize(
    ("joins", "message"),
    [
        ([join(on=[("AMOUNT", "REGION")])], "AMOUNT can't be matched with REGION in regions"),
        ([join(on=[("GONE", "REGION")])], "no column 'GONE' in your table"),
        ([join(on=[("REGION", "GONE")])], "no column 'GONE' in regions"),
        ([join(on=[])], "Choose the columns that match in regions"),
        ([join(on=[("REGION", "")])], "Choose the columns that match in regions"),
        ([join(on=[("REGION", "REGION"), ("REGION", "CODE")])], "matched once"),
        ([join(on=[("SCORE", "SCORE")], keep="inner")], "no rows to work with. Remove a filter, or check"),
        ([join(keep="; drop")], "which rows to keep"),
        ([join("gone")], "No "),
        ([join(), join()], "added before"),
        ([join()] * 6, "up to 5 tables"),
        (["regions"], "Choose the table"),
        ([{"library": "made", "table": "regions", "on": "REGION", "keep": "left"}], "can't be read"),
    ],
)
def test_joins_that_cant_work(joins, message, regions):
    where = [["SCORE", ">", "3"]]
    with pytest.raises((DataError, KeyError), match=message):
        asked("freq", where, joins=joins, down="REGION")


def test_the_columns_to_join(regions):
    request = {"library": "made", "table": "regions", "columns": True}
    command = [sys.executable, "-m", "statsforge_sas.viewer"]
    done = subprocess.run(command, input=json.dumps(request), capture_output=True, text=True)
    assert [one["name"] for one in json.loads(done.stdout)["columns"]] == ["REGION", "BOSS", "SCORE", "CODE"]


def test_what_a_model_is_made_of(library, tmp_path):
    code = asked("logistic", y="FLAG", event=" Y ", x=["REGION", "SCORE", "AMOUNT"], class_=[])["code"]
    assert "'FLAG'" in code and "event='Y'" in code and "class_=['REGION']" in code and "param" not in code
    coded = library.assign(FLAG=(library["FLAG"] == "Y").astype(int), CODE=np.resize([1, 2, 3, 4, 5], ROWS))
    coded.to_parquet(tmp_path / "coded.parquet")
    code = asked("logistic", table="coded", y="FLAG", event="1", x=["CODE", "SCORE"], class_=["CODE"])["code"]
    assert "event=1" in code and "class_=['CODE']" in code


def test_sorted_rows(library):
    html = asked("rows", columns=["AMOUNT"], by="AMOUNT", down=True)["html"]
    assert "120 rows" in html and html.index(">178.5<") < html.index(">177<")
    assert "sort" not in asked("rows", columns=["AMOUNT"])["code"]
