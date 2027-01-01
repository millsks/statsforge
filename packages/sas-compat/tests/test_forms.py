"""What authors of forms and their programs use."""

import base64
import gzip
import json
from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from statsforge_sas import forms, records
from statsforge_sas.report import Report


@pytest.fixture
def asked(monkeypatch):
    found = []

    def ask(method, path, **options):
        found.append((method, path, options.get("json")))
        about = {"name": "sales", "title": "Sales", "address": "https://x/forms/sales", "shared": False, "needs": []}
        about |= {"enabled": True, "file": "sales.py", "author": "ana", "pack": "science", "state": "ready"}
        about |= {"release": "", "needs_approval_for": [], "code_hash": "h"}
        return SimpleNamespace(json=lambda: about | {"ask": [{"name": "region", "type": "choice", "optional": True}]})

    monkeypatch.setattr(forms, "_ask", ask)
    return found


@pytest.fixture
def run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("STATSFORGE_JOB", "ab12")
    monkeypatch.setenv("STATSFORGE_JOB_NAME", "sales-by-region")
    monkeypatch.setenv("STATSFORGE_FORM", json.dumps({"reader": "fay", "dates": ["since", "until"]}))
    values = {"region": "North", "since": "2026-12-01", "until": None}
    monkeypatch.setenv("STATSFORGE_JOB_PARAMETERS", json.dumps(values))


def test_questions_hold_only_what_was_said():
    assert forms.choice(pd.Series(["b", "a"]).unique(), "a") == {
        "type": "choice", "options": ["b", "a"], "default": "a", "many": False, "optional": False,
    }  # fmt: skip
    numbers = forms.choice(np.array([1, 2]), many=True, default=[1])
    assert json.loads(json.dumps(numbers))["options"] == [1, 2]
    assert forms.date(date(2026, 12, 1), max="today", label="Since") == {
        "type": "date", "label": "Since", "optional": False, "default": "2026-12-01", "max": "today",
    }  # fmt: skip
    assert forms.number(0, min=0)["default"] == 0 and forms.yes_no()["default"] is False
    with pytest.raises(forms.FormError, match="Use a list for numbers"):
        forms.choice({1: "One"})


def test_what_the_reader_chose(run):
    usual = {"region": "South", "since": date(2026, 1, 1), "until": None, "library": "fraud"}
    assert forms.chosen(usual) == {"region": "North", "since": date(2026, 12, 1), "until": None, "library": "fraud"}
    assert forms.reader() == "fay"


def test_outside_a_run_an_author_sees_their_own_choices_and_result(monkeypatch, asked):
    monkeypatch.setenv("JUPYTERHUB_USER", "ana")
    usual, table = {"since": date(2026, 1, 1)}, pd.DataFrame({"a": [1]})
    assert forms.chosen(usual) == usual and forms.reader() == "ana"
    assert forms.show(table, "a.xlsx") is table and not asked


def test_a_result_with_files(run, asked, tmp_path):
    (tmp_path / "raw.csv").write_bytes(b"a\n1\n")
    forms.show(Report("Sales").table(pd.DataFrame({"a": [1]})), "sales.xlsx", "raw.csv")
    (_, page_at, page), (_, files_at, first), (_, _, second) = asked
    assert (page_at, files_at) == ("own-form", "own-form/files") and page["title"] == "Sales"
    assert b"Sales" in gzip.decompress(base64.b64decode(page["content"]))
    assert base64.b64decode(first["content"]).startswith(b"PK") and base64.b64decode(second["content"]) == b"a\n1\n"
    assert records.record() == ""  # nobody can trace it later, so the report doesn't name a record


def test_what_cant_be_shown(run, asked, tmp_path):
    with pytest.raises(forms.FormError, match="no file 'a.xlsx'"):
        forms.show(pd.DataFrame({"a": [1]}), "a.xlsx")
    (tmp_path / "page.html").write_text('<script src="https://cdn.example.com/x.js"></script>')
    with pytest.raises(forms.FormError, match="readers' browsers will refuse"):
        forms.show("page.html")
    assert not asked


def test_publishing(asked, tmp_path, monkeypatch):
    monkeypatch.setenv("STATSFORGE_PACK", "science")
    program = tmp_path / "sales.py"
    program.write_text("print(1)")
    with pytest.raises(forms.FormError, match="Nothing would show"):
        forms.publish("sales", program, ask={})
    with pytest.raises(forms.FormError, match="no file"):
        forms.publish("sales", tmp_path / "other.py", ask={})
    program.write_text("from statsforge_sas import forms\nforms.show(1)")
    form = forms.publish("sales", program, ask={"region": forms.choice(["N"], optional=True)}, share=True)
    assert "Opens for your team.\nAsks for:\n  region: choice, optional" in repr(form)
    (_, path, body) = asked[0]
    assert path == "forms/sales" and body["share"] is True and body["ask"]["region"]["options"] == ["N"]
    with pytest.raises(forms.FormError, match="Look at it first"):
        forms.approve(form)


def test_answers_can_go_straight_into_a_filter():
    """A date, or numbers from a table, which JSON doesn't know."""
    from datetime import datetime
    from decimal import Decimal

    from statsforge_sas.database import _filters

    where = [
        ("opened", ">=", date(2026, 12, 1)),
        ("at", "<", datetime(2026, 12, 1, 8, 30)),  # noqa: DTZ001
        ("day", "=", np.datetime64("2026-12-01")),
        ("id", "in", np.array([1, 2])),
        ("amount", ">", Decimal("1.10")),
        ("region", "=", "EAST"),
        ("closed", "=", None),
    ]
    assert [value for _, _, value in json.loads(json.dumps(_filters(where)))] == [
        *("2026-12-01", "2026-12-01T08:30:00", "2026-12-01T00:00:00", [1, 2], "1.10", "EAST", None),
    ]
    assert _filters(None) == []
