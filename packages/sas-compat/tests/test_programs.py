"""What a session sends about SAS programs. No data leaves with it."""

import json

import pandas as pd
import pytest
from statsforge_sas import compare, programs

SCAN = "program,lines,effort,why,procs,data_steps,possible_password_lines\n"
SCAN += "'=odd.sas,3,Easy,,SORT,0,\nb.sas,9,hard,X,IML,1,\n"
AFTER = {"name": "b.sas", "state": "side by side", "owner": "ana", "python": "", "matching": 1, "needed": 3}


@pytest.fixture
def hub(monkeypatch):
    asked = []

    class Answer:
        def json(self):
            step = asked[-1][1]
            if step == "programs":
                return {"new": len(asked[-1][2]["programs"]), "changed": 0, "same": 0}
            return AFTER | {"address": "http://x", "checks": [], "log": []}

    def ask(method, path, json=None, params=None):
        asked.append((method, path, json if params is None else params))
        return Answer()

    monkeypatch.setattr(programs, "_ask", ask)
    for name in ("STATSFORGE_REPEAT", "STATSFORGE_JOB_DUE"):
        monkeypatch.delenv(name, raising=False)
    return asked


def test_the_scanners_report(hub, tmp_path):
    (tmp_path / "scan.csv").write_text(SCAN)
    assert programs.add(tmp_path / "scan.csv") == "2 new, 0 changed, 0 as before"
    first, second = hub[-1][2]["programs"]
    assert first["name"] == "=odd.sas" and second == {
        "name": "b.sas", "lines": 9, "effort": "hard", "why": "X", "procs": "IML"
    }  # fmt: skip
    programs.add("alone.sas", effort="easy")
    assert hub[-1][2]["programs"] == [{"name": "alone.sas", "effort": "easy"}]
    (tmp_path / "other.csv").write_text("a,b\n1,2\n")
    with pytest.raises(ValueError, match="scanner"):
        programs.add(tmp_path / "other.csv")


def test_a_comparison_is_sent_without_any_data(hub, monkeypatch):
    ours = pd.DataFrame({"ID": ["secret-1", "secret-2"], "AMOUNT": [1.5, 2.5]})
    theirs = pd.DataFrame({"ID": ["secret-1", "secret-3"], "AMOUNT": [987654.25, 2.5]})
    shown = programs.add_check("b.sas", compare(ours, theirs, key="ID"), cycle="2026-12", output="totals")
    assert "1 of 3" in repr(shown)
    body = hub[-1][2]
    assert (body["cycle"], body["output"], body["matches"]) == ("2026-12", "totals", False)
    sent = json.dumps(body)
    assert "secret" not in sent and "987654" not in sent and "AMOUNT" in sent
    monkeypatch.setenv("STATSFORGE_JOB_DUE", "2026-12-31T06:00:00+00:00")
    monkeypatch.setenv("STATSFORGE_JOB_TIME_ZONE", "America/Chicago")
    programs.add_check("b.sas", compare(ours, ours))
    assert (hub[-1][2]["cycle"], hub[-1][2]["matches"]) == ("2026-12-31", True)
    monkeypatch.setenv("STATSFORGE_REPEAT", "1")
    programs.add_check("b.sas", compare(ours, ours))
    assert hub[-1][1] == "programs/look"
    with pytest.raises(TypeError):
        programs.add_check("b.sas", True)


def test_the_steps(hub):
    programs.change("b.sas", owner="ana", state="converting")
    assert hub[-1] == ("POST", "programs/change", {"name": "b.sas", "owner": "ana", "state": "converting"})
    programs.go_back("b.sas", "wrong")
    programs.retire("b.sas", kept="Git")
    assert [one[1] for one in hub[-2:]] == ["programs/back", "programs/retire"] and hub[-1][2]["note"] == "Git"
    with pytest.raises(AttributeError):
        _ = programs.look("b.sas").nothing
