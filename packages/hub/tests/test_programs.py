"""A SAS program is only retired with evidence, and with the word of someone who didn't do the work."""

from datetime import timedelta
from pathlib import Path

import pytest
from statsforge_hub import programs as module
from statsforge_hub.job_store import now
from statsforge_hub.programs import (
    CONVERTING,
    DROPPED,
    NOT_STARTED,
    RETIRED,
    SIDE_BY_SIDE,
    SWITCHED,
    WAITING,
    ProgramRefused,
    ProgramStore,
)
from statsforge_hub.settings import SettingsError, load_settings

ROOT = Path(__file__).parents[3]
TEAM, OTHER, NAME = "retail-banking/fraud-analytics", "commercial-banking/credit-risk", "monthly/summary.sas"
FACTS = {"lines": 40, "effort": "easy", "why": "", "procs": "MEANS SORT"}


class List:
    """The store, with one program and a clock."""

    def __init__(self, folder, monkeypatch):
        self.store, self.moment = ProgramStore(f"sqlite:///{folder / 'hub.sqlite'}"), now()
        monkeypatch.setattr(module, "now", self.clock)
        self.store.add(TEAM, "cam", [{"name": NAME, **FACTS}])

    def clock(self):
        self.moment += timedelta(seconds=1)
        return self.moment

    @property
    def program(self):
        return self.store.one(TEAM, NAME)

    def check(self, cycle, matches=True, output="", person="ana"):
        given = {"cycle": cycle, "output": output, "matches": matches, "compared": 9, "different": int(not matches)}
        return self.store.add_check(
            self.program, person, given | {"report": [["text", "x"]], "from_file": True, "job": "", "run": ""}
        )

    def begin(self, **more):
        self.store.change(self.program, "ana", owner="ana", python="team/summary.ipynb", state=SIDE_BY_SIDE, **more)

    @property
    def row(self):
        return [cycle.name for cycle in self.store.progress(self.program, 3)["row"]]

    def ready(self):
        self.begin()
        for cycle in ("10", "11", "12"):
            self.check(cycle)
        self.store.ask(self.program, "ana", 3, "")


@pytest.fixture
def team(tmp_path, monkeypatch):
    return List(tmp_path, monkeypatch)


def test_from_the_scanner_to_retired(team):
    assert team.program["state"] == NOT_STARTED
    team.ready()
    assert team.program["state"] == WAITING
    team.store.approve(team.program, "cam", 3, "Looks right")
    program = team.program
    assert (program["state"], program["approved_by"], program["evidence"]) == (SWITCHED, "cam", [1, 2, 3])
    team.store.retire(program, "ana", "Git, folder sas-archive")
    assert team.program["state"] == RETIRED and team.program["kept"] == "Git, folder sas-archive"
    said = [f"{one['person']}: {one['what']}" for one in team.store.log(program)]
    assert said[0] == "cam: Added to the list" and "cam: Approved the switch, based on 10, 11, 12: Looks right" in said
    with pytest.raises(ProgramRefused):
        team.check("13")


def test_enough_cycles_in_a_row_have_to_match(team):
    team.check("09")  # before both versions ran side by side
    team.begin()
    team.check("10")
    team.check("11", matches=False)
    team.check("12")
    assert team.row == ["12"]
    with pytest.raises(ProgramRefused, match="1 of the last cycles in a row match, and 3 have to"):
        team.store.ask(team.program, "ana", 3, "")
    team.check("11")  # corrected, and compared again
    assert team.row == ["10", "11", "12"]
    team.check("12")
    team.check("12")
    assert team.row == ["10", "11", "12"]  # the same cycle doesn't count twice
    team.store.ask(team.program, "ana", 3, "")


def test_every_output_has_to_match(team):
    team.begin()
    team.check("10", output="totals")
    assert team.program["outputs"] == ["totals"] and team.row == ["10"]
    team.check("11", output="totals")
    team.check("11", output="counts")
    assert team.program["outputs"] == ["totals", "counts"] and team.row == ["11"]  # 10 has no counts
    team.check("12", output="counts")
    with pytest.raises(ProgramRefused, match="no comparison for totals"):
        team.store.ask(team.program, "ana", 3, "")
    team.store.change(team.program, "ana", outputs=["counts"])
    assert team.row == ["11", "12"]
    assert "Outputs: counts" in team.store.log(team.program)[-1]["what"]


def test_nobody_approves_their_own_work(team):
    team.ready()
    team.check("12", person="ben")
    for person in ("ana", "ben"):
        with pytest.raises(ProgramRefused, match="Someone else"):
            team.store.approve(team.program, person, 3, "")
    team.store.approve(team.program, "cam", 3, "")  # who only scanned it


def test_giving_the_program_away_does_not_help(team):
    team.store.change(team.program, "cam", owner="ben")
    team.store.change(team.program, "cam", owner="ana")
    team.ready()
    assert team.store.who_worked_on_it(team.program) == {"ana", "ben"}  # cam only decided who does it


def test_approval_needs_the_evidence_to_hold(team):
    team.ready()
    team.check("12", matches=False)
    with pytest.raises(ProgramRefused, match="0 of the last"):
        team.store.approve(team.program, "cam", 3, "")
    team.store.refuse(team.program, "cam", "December is wrong")
    assert team.program["state"] == SIDE_BY_SIDE and team.program["asked_by"] == ""


def test_two_people_at_once(team):
    team.ready()
    before = team.program
    team.store.refuse(before, "cam", "No")
    with pytest.raises(ProgramRefused, match="just changed"):
        team.store.approve(before, "cam", 3, "")


def test_going_back_counts_from_the_beginning(team):
    team.ready()
    team.store.approve(team.program, "cam", 3, "")
    team.check("13", matches=False)
    assert team.store.progress(team.program, 3)["cycles"][-1].matches is False
    team.store.go_back(team.program, "ana", "January was wrong")
    program = team.program
    assert (program["state"], program["approved_by"], program["evidence"], team.row) == (SIDE_BY_SIDE, "", [], [])
    with pytest.raises(ProgramRefused):
        team.store.go_back(program, "ana", "Again")


def test_a_program_that_nobody_needs(team):
    team.store.drop(team.program, "cam", "Nobody opened its report for two years")
    assert team.program["state"] == DROPPED
    team.store.go_back(team.program, "cam", "Finance does")
    assert team.program["state"] == NOT_STARTED


def test_what_needs_a_step_before(team):
    store = team.store
    for wrong in (
        lambda: store.change(team.program, "ana", state=SWITCHED),
        lambda: store.change(team.program, "ana", state=SIDE_BY_SIDE),  # nobody owns it
        lambda: store.ask(team.program, "ana", 1, ""),
        lambda: store.approve(team.program, "cam", 1, ""),
        lambda: store.refuse(team.program, "cam", ""),
        lambda: store.retire(team.program, "ana", "here"),
    ):
        with pytest.raises(ProgramRefused):
            wrong()
    assert team.program["state"] == NOT_STARTED
    team.store.change(team.program, "ana", owner="ana", state=SIDE_BY_SIDE)
    team.check("10")
    with pytest.raises(ProgramRefused, match="what replaces"):
        store.ask(team.program, "ana", 1, "")


def test_scanning_again_keeps_the_work(team, monkeypatch):
    team.store.change(team.program, "ana", owner="ana", state=CONVERTING)
    found = [{"name": NAME, **FACTS, "lines": 44}, {"name": "new.sas", **FACTS}]
    assert team.store.add(TEAM, "cam", found) == (1, 1)
    assert team.store.add(TEAM, "cam", found) == (0, 0)
    assert (team.program["lines"], team.program["owner"], team.program["state"]) == (44, "ana", CONVERTING)
    assert team.store.add(OTHER, "ben", found[:1]) == (1, 0)
    counts = team.store.counts([TEAM])
    assert list(counts) == [TEAM] and counts[TEAM][CONVERTING] == counts[TEAM][NOT_STARTED] == 1
    assert team.store.one(OTHER, program=team.program["id"]) is None
    monkeypatch.setattr(module, "MOST_PROGRAMS", 2)
    with pytest.raises(ProgramRefused, match="up to 2"):
        team.store.add(TEAM, "cam", [{"name": "more.sas", **FACTS}])


def test_the_list_says_the_same_as_each_program(team):
    team.store.add(TEAM, "cam", [{"name": "other.sas", **FACTS}])
    team.ready()
    programs = team.store.of(TEAM)
    assert team.store.matching(TEAM, programs) == {
        one["id"]: len(team.store.progress(one, 3)["row"]) for one in programs
    }


@pytest.mark.parametrize(("where", "value", "found"), [("hub", 5, 5), ("team", 2, 2)])
def test_how_many_cycles(tmp_path, where, value, found):
    assert load_settings(ROOT / "statsforge.toml").team(TEAM).matching_cycles == 3
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    text = text.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    place = "[hub]" if where == "hub" else 'title = "Fraud Analytics"'
    file = tmp_path / "statsforge.toml"
    file.write_text(text.replace(place, f"{place}\nmatching_cycles = {value}", 1), encoding="utf-8")
    assert load_settings(file).team(TEAM).matching_cycles == found
    file.write_text(text.replace(place, f"{place}\nmatching_cycles = 0", 1), encoding="utf-8")
    with pytest.raises(SettingsError, match="1 to 60"):
        load_settings(file)
