"""Every lesson of the course runs, and every exercise can be solved. tests/test_learn.py opens one in a browser."""

import io
import json
import re
from contextlib import redirect_stdout

import numpy as np
import pandas as pd
import pytest
from statsforge_sas import datastep as ds
from statsforge_sas import lib, libraries
from statsforge_sas.course import check, checking, data, hint, progress, reading, solution
from statsforge_sas.report import Report

EXERCISES = reading.exercises()


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Windows
    monkeypatch.delenv("STATSFORGE_LIBRARIES", raising=False)
    monkeypatch.chdir(tmp_path)
    assert libraries() == []
    data.make(progress.folder() / "data")
    return tmp_path


def said(what, *given) -> str:
    with redirect_stdout(io.StringIO()) as shown:
        what(*given)
    return shown.getvalue()


def needs(one):
    """PROC SQL takes DuckDB, which comes with a pack."""
    if "import duckdb" in str(one):
        pytest.importorskip("duckdb")


@pytest.mark.parametrize("name", reading.lessons())
def test_a_lesson_runs_from_top_to_bottom(name):
    needs(reading.lessons()[name])
    made = json.loads(reading.lessons()[name].notebook())
    assert made["cells"][0]["source"].startswith("# ") and "course import check" in made["cells"][1]["source"]
    assert len({cell["id"] for cell in made["cells"]}) == len(made["cells"])
    names: dict = {}
    with redirect_stdout(io.StringIO()) as shown:
        for cell in made["cells"]:
            if cell["cell_type"] != "code":
                continue
            if "raises-exception" in cell["metadata"].get("tags", ()):
                with pytest.raises((KeyError, TypeError)):
                    exec(cell["source"], names)  # noqa: S102
            else:
                exec(cell["source"], names)  # noqa: S102
    assert shown.getvalue().count("in place of the three dots") == len(reading.lessons()[name].exercises)


@pytest.mark.parametrize("number", EXERCISES)
def test_an_exercise_can_be_solved(number):
    one = EXERCISES[number]
    needs(one)
    assert one.solution and one.hint, "it needs a solution and a hint"
    assert said(check, number, checking.work_out(one.solution)) == "That's right.\n"
    assert number in progress.done()
    assert said(solution, number).strip() == one.solution and said(hint, number).strip() == one.hint


MISTAKES = [(one.number, place) for one in EXERCISES.values() for place in range(len(one.wrong))]


@pytest.mark.parametrize(("number", "place"), MISTAKES)
def test_a_usual_mistake_is_explained(number, place):
    needs(EXERCISES[number])
    why, code = EXERCISES[number].wrong[place]
    assert said(check, number, checking.work_out(code)).startswith(f"Not yet. {why}\n")
    assert number not in progress.done()


def test_answers_of_the_menu_lessons():
    accounts = lib("course")["accounts"].read()

    def joined(name):
        return lib("course")[name].read().merge(accounts, on="ACCT_ID", how="left")

    names = {"accounts": accounts, "jan": joined("payments_jan"), "feb": joined("payments_feb")}
    for lesson in reading.menu_lessons():
        for one in lesson["question"]:
            found = dict(names)
            exec(one["code"], found)  # noqa: S102
            if isinstance(one["answer"], str):
                assert found["answer"] == one["answer"]
            else:
                assert round(found["answer"]) == one["answer"], one["number"]


def test_what_the_lessons_say_about_the_data():
    accounts = lib("course")["accounts"].read()
    assert accounts.shape == (60, 6) and (accounts["BALANCE"] > 20000).any()
    assert (accounts["REGION"] == "").any() and accounts["SCORE"].isna().any()
    both = [len(lib("course")[f"payments_{month}"].read()) for month in ("jan", "feb")]
    assert min(both) > 50 and not set(lib("course")["regions"].read()["REGION"]) - set(accounts["REGION"])


def test_what_the_lessons_say_about_python_and_sas():
    left, right = pd.DataFrame({"ID": [1, 1, 1], "A": list("abc")}), pd.DataFrame({"ID": [1, 1], "B": ["x", "y"]})
    with pytest.warns(UserWarning):
        assert (len(left.merge(right, on="ID")), len(ds.merge(left, right, by="ID"))) == (6, 3)
    day = pd.Series(pd.to_datetime(["2026-01-31"]))
    assert ds.intck("month", day, pd.Timestamp("2026-02-01"))[0] == 1
    assert ds.intnx("month", pd.Series(pd.to_datetime(["2026-03-31"])), 1, "same")[0] == pd.Timestamp("2026-04-30")
    with pytest.raises(TypeError):
        day + 30
    assert pd.to_datetime(pd.Series([24000]))[0].year == 1970 and ds.from_sas_date(pd.Series([24000]))[0].year == 2025
    gone = pd.DataFrame({"Q1": [np.nan], "Q2": [np.nan]})
    assert ds.row_sum(gone["Q1"], gone["Q2"]).isna().all() and gone.sum(axis=1)[0] == 0


def test_what_the_lessons_say_about_loans():
    loans = lib("course")["loans"].read().replace("", np.nan)
    groups = loans.groupby("SEGMENT")
    assert groups["LOAN"].mean().idxmin() == "BUSINESS" and groups["LATE"].mean().idxmax() == "BUSINESS"
    assert loans[["SCORE", "REGION"]].isna().any().all()
    first = loans[loans["SCORE"] < 600].groupby("REGION").size()
    expected = lib("course")["sas_risk"].read().set_index("REGION")["LOANS"]
    assert (first < expected).sum() == 3 and (first <= expected).all()


def test_reports_are_compared_by_what_they_show():
    def made(*parts, title="One"):
        report = Report(title)
        for name, given in parts:
            getattr(report, name)(TABLE.dropna(), **given)
        return report

    table, other = ("summary", {"rows": "B", "values": {"A": "sum"}}), ("summary", {"rows": "B", "values": {"A": "n"}})
    chart, line = [("chart", {"kind": kind, "x": "B", "y": "A"}) for kind in ("column", "line")]
    assert checking.difference(made(table, chart), made(table, chart, title="Two")) == ""
    assert "1 part, and there should be 2" in checking.difference(made(table), made(table, chart))
    assert "should be a chart" in checking.difference(made(table), made(chart))
    assert "of the kind line, and it should be column" in checking.difference(made(line), made(chart))
    assert "shows 1, where" in checking.difference(made(other), made(table))
    assert "should be a report" in checking.difference(TABLE, made(table))
    assert "three dots" in said(check, "11.1", Report("Empty"))


def test_every_lesson_has_a_file_of_its_own():
    service = pytest.importorskip("statsforge_sas.course.service", reason="sessions don't run here")
    files = [service._file(lesson) for lesson in reading.lessons().values()]
    assert len(set(files)) == len(files) and files[4].name == "Practice 1 - convert your first program.ipynb"
    assert not any(".." in file.name for file in files)
    assert not any(set(file.name) & set(':?*"<>|') for file in files)


def test_links_in_the_lessons_lead_somewhere():
    root = next(one for one in reading.LESSONS.parents if (one / "docs" / "guides").is_dir())
    for file in reading.LESSONS.glob("*.md"):
        for path in re.findall(r"statsforge/blob/main/([^)#]+)", file.read_text(encoding="utf-8")):
            assert (root / path).is_file(), path


TABLE = pd.DataFrame({"A": [1.0, 2.0, None], "B": ["x", "y", "z"]})


@pytest.mark.parametrize(
    ("answer", "right", "problem"),
    [
        (TABLE, TABLE, ""),
        (TABLE[::-1][["B", "A"]], TABLE, ""),
        (TABLE.astype({"A": "Float64"}), TABLE, ""),
        (TABLE.assign(A=[1, 2, 3]), TABLE, "The column A isn't right. One row has 3, where a missing value belongs."),
        (TABLE.head(1), TABLE, "1 row, and there should be 3"),
        (TABLE[["A"]], TABLE, "no column called B"),
        (TABLE.rename(columns={"B": "b"}), TABLE, "You have b, and upper and lower case matter"),
        (TABLE.assign(C=1), TABLE, "isn't asked for: C"),
        (TABLE["A"], TABLE, "should be a table, and yours is a list of values"),
        (TABLE["A"].mean, 1.5, "yours is a function. Add () to call it"),
        ("1.5", 1.5, "should be a number, and yours is text"),
        (np.float64(1.5), 1.5, ""),
        (1.6, 1.5, "1.6, which isn't it"),
        (["b", "a"], ["a", "b"], ""),
        (["b", "c"], ["a", "b"], "doesn't belong: 'c'"),
        (["a"], ["a", "b"], "1 value, and there should be 2"),
        (pd.Series([pd.Timestamp("2026-01-02")]), [pd.Timestamp("2026-01-02").date()], ""),
    ],
)
def test_what_is_different(answer, right, problem):
    found = checking.difference(answer, right)
    assert problem in found and bool(problem) == bool(found)


def test_the_order_counts_only_if_it_should():
    assert (
        checking.difference(TABLE[::-1], TABLE, ordered=True) == "You have the right rows, but not in the right order."
    )
    assert checking.difference(TABLE, TABLE, ordered=True) == ""
    with pytest.raises(ValueError, match="no exercise 99"):
        check("99", 1)


def test_the_teams_own_library_called_course_comes_first(monkeypatch, tmp_path):
    (tmp_path / "theirs").mkdir()
    monkeypatch.setenv(
        "STATSFORGE_LIBRARIES", json.dumps({"course": {"kind": "sas", "path": str(tmp_path / "theirs")}})
    )
    assert list(lib("course")) == []


def test_nobody_hears_what_someone_practices(monkeypatch):
    told = []
    monkeypatch.setattr("statsforge_sas.library.records.report_read", lambda *given: told.append(given))
    lib("course")["accounts"].read()
    assert told == []


def test_progress_survives_a_damaged_file():
    (progress.folder() / "progress.json").write_text("{")
    assert progress.done() == set()
    progress.finished("1.1")
    assert progress.done() == {"1.1"}


def test_opening_lessons(home):
    service = pytest.importorskip("statsforge_sas.course.service", reason="sessions don't run here")
    name = next(iter(reading.lessons()))
    file = service.prepare(name)
    assert file.relative_to(home).as_posix() == "statsforge-course/1 Novice/1 Your first notebook.ipynb"
    file.write_text("mine")
    assert service.prepare(name) == file and file.read_text() == "mine"
    service.prepare(name, again=True)
    assert "Your first notebook" in file.read_text(encoding="utf-8")
    assert (file.parent / "1 Your first notebook (earlier copy).ipynb").read_text() == "mine"
    with pytest.raises(KeyError):
        service.prepare("../gone")

    progress.finished("1.1")
    first = service.state()["levels"][0]["lessons"][0]
    assert (first["done"], first["exercises"], first["opened"]) == (1, 3, True)
    assert not service.right("M1.1", "14") and not service.right("M1.1", "lots")
    assert service.right("M1.1", " 15 ") and service.right("M2.1", "$802.26") and service.right("M2.2", "north")
    menus = service.state()["menus"]
    assert [one["done"] for one in menus[0]["questions"]] == [True, False] and "answer" not in json.dumps(menus)
