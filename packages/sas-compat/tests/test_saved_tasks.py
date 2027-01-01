"""Tasks that people keep for later. tests/test_data_viewer.py saves and runs one in a browser."""

import json
import os
import sys
from pathlib import Path

import pytest
from statsforge_sas import saved_tasks
from statsforge_sas.database import DataError

MINE = Path("home", "saved-tasks", "retail--fraud")
ABOUT = {
    "library": "risk",
    "table": "accounts",
    "task": "freq",
    "choices": {"down": "REGION", "across": "", "chisq": True},
    "where": [["AMOUNT", ">", "10"]],
    "joins": [{"library": "risk", "table": "customers", "on": [["ID", "ID"]], "keep": "left"}],
}


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setenv("STATSFORGE_TEAM_FOLDER", str(tmp_path / "team"))
    monkeypatch.setenv("STATSFORGE_TEAM", "retail/fraud")
    (tmp_path / "home").mkdir()
    (tmp_path / "team").mkdir()
    return tmp_path


def test_it_comes_back_as_it_was(folders):
    saved_tasks.save(" Größe: EAST/WEST ", False, ABOUT | {"extra": "left out"})
    saved_tasks.save("alerts", True, ABOUT)
    assert saved_tasks.saved() == {
        "saved": [{"name": "alerts", "shared": True, **ABOUT}, {"name": "Größe: EAST/WEST", "shared": False, **ABOUT}],
        "notes": [],
    }
    assert [file.name for file in (folders / MINE).iterdir()] == ["Größe_ EAST_WEST.json"]
    saved_tasks.remove("Größe: EAST/WEST", False)
    saved_tasks.remove("Größe: EAST/WEST", False)  # someone else was faster
    assert [one["name"] for one in saved_tasks.saved()["saved"]] == ["alerts"]


def test_your_own_stay_with_the_team_they_are_for(monkeypatch):
    saved_tasks.save("alerts", False, ABOUT)
    monkeypatch.setenv("STATSFORGE_TEAM", "retail/credit")
    assert saved_tasks.saved()["saved"] == []
    monkeypatch.delenv("STATSFORGE_TEAM")
    saved_tasks.save("outside", False, ABOUT)
    assert [one["name"] for one in saved_tasks.saved()["saved"]] == ["outside"]


def test_nothing_is_replaced_by_accident():
    saved_tasks.save("alerts", True, ABOUT)
    with pytest.raises(saved_tasks.Taken, match="Your team already has a task called alerts"):
        saved_tasks.save("alerts", True, ABOUT)
    saved_tasks.save("alerts", False, ABOUT)  # one of your own is another one
    saved_tasks.save("alerts", True, ABOUT | {"where": []}, replace=True)
    assert [one["where"] for one in saved_tasks.saved()["saved"]] == [ABOUT["where"], []]


@pytest.mark.parametrize("name", ["", "   ", "/", "x" * 81, "a\nb"])
def test_names_that_cant_work(name, folders):
    with pytest.raises(DataError, match="name"):
        saved_tasks.save(name, False, ABOUT)


def test_a_name_stays_in_its_folder(folders):
    saved_tasks.save("../../up", True, ABOUT)
    assert [file.name for file in (folders / "team").rglob("*.json")] == ["______up.json"]
    assert not list(folders.glob("*.json"))


@pytest.mark.parametrize(
    "wrong",
    [
        {"task": "gone"},
        {"table": ""},
        {"library": 5},
        {"choices": []},
        {"where": [["AMOUNT", ">"]]},
        {"where": "AMOUNT"},
        {"where": [["AMOUNT", ">", 5]]},
        {"joins": [{"library": "risk"}]},
        {"joins": [{"library": "risk", "table": "customers", "on": [["ID"]], "keep": "left"}]},
        {"choices": {"title": "x" * 200_000}},
    ],
)
def test_only_tasks_are_saved(wrong, folders):
    with pytest.raises(DataError):
        saved_tasks.save("one", False, ABOUT | wrong)
    assert saved_tasks.saved()["saved"] == []


def test_a_damaged_file_hides_no_others(folders):
    saved_tasks.save("good", True, ABOUT)
    place = folders / "team" / "saved-tasks"
    (place / "bad.json").write_text("{")
    (place / "list.json").write_text("[]")
    (place / "copy.json").write_text((place / "good.json").read_text(encoding="utf-8"), encoding="utf-8")
    found = saved_tasks.saved()
    assert [one["name"] for one in found["saved"]] == ["copy", "good"]
    assert found["notes"] == [f"The team’s file {name}.json in saved-tasks isn't a task." for name in ("bad", "list")]


def test_a_file_from_before_there_were_joins(folders):
    saved_tasks.save("old", True, {name: value for name, value in ABOUT.items() if name != "joins"})
    file = folders / "team" / "saved-tasks" / "old.json"
    about = json.loads(file.read_text(encoding="utf-8"))
    del about["joins"]
    file.write_text(json.dumps(about), encoding="utf-8")
    assert saved_tasks.saved()["saved"][0]["joins"] == []


def test_without_a_team_folder(monkeypatch):
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER")
    assert not saved_tasks.can_share() and saved_tasks.saved()["saved"] == []
    with pytest.raises(DataError, match="no team folder"):
        saved_tasks.save("one", True, ABOUT)


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="folders can't be closed here")
def test_readers_use_them_but_dont_change_them(folders):
    saved_tasks.save("alerts", True, ABOUT)
    place = folders / "team" / "saved-tasks"
    place.chmod(0o555)
    try:
        assert not saved_tasks.can_share() and len(saved_tasks.saved()["saved"]) == 1
        for change in (
            lambda: saved_tasks.save("alerts", True, ABOUT, replace=True),
            lambda: saved_tasks.remove("alerts", True),
        ):
            with pytest.raises(DataError, match="can't be"):
                change()
    finally:
        place.chmod(0o755)


def test_the_file_is_easy_to_read(folders):
    saved_tasks.save("alerts", False, ABOUT)
    assert json.loads((folders / MINE / "alerts.json").read_text())["choices"]["down"] == "REGION"
