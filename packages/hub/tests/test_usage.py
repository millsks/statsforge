"""What each team uses is counted once, and in the right place."""

import csv
import io
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")

from statsforge_hub import usage as module
from statsforge_hub.job_store import FAILED, SUCCEEDED, now
from statsforge_hub.settings import SettingsError, load_settings
from statsforge_hub.usage import Usage, size, today

ROOT = Path(__file__).parents[3]
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
SETTINGS = load_settings(ROOT / "statsforge.toml")
GB = 1024**3


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def usage(tmp_path):
    return Usage(f"sqlite:///{tmp_path / 'hub.sqlite'}", SETTINGS, Clock())


def people(**teams):
    """Sessions that run, by person."""
    found = {}
    for person, keys in teams.items():
        spawners = {str(at): SimpleNamespace(ready=True, user_options={"team": key}) for at, key in enumerate(keys)}
        found[person] = SimpleNamespace(name=person.replace("_", ":"), spawners=spawners)
    return found


def look(usage, users, minutes=1):
    for _ in range(minutes):
        usage.clock.now += 60
        usage.look(users)


def test_time_memory_and_the_most_at_once(usage):
    users = people(ana=[FRAUD], fay=[FRAUD], ben=[CREDIT], job_retail=[FRAUD])
    usage.look(users)  # the first look has nothing to count from
    look(usage, users, 60)
    look(usage, people(ana=[FRAUD]), 60)
    found = usage.of([FRAUD], 7)
    assert (found["people"], found["sessions"]) == (2, 2)
    assert found["session_hours"] == pytest.approx(3) and found["reserved"] == pytest.approx(3)
    assert usage.of([CREDIT], 7)["session_hours"] == pytest.approx(1)
    assert usage.of(["retail-banking/other"], 7)["session_hours"] == 0


def test_someone_in_two_teams_counts_once(usage):
    look(usage, people(ana=[FRAUD, CREDIT], ben=[CREDIT]), 2)
    assert usage.of([FRAUD, CREDIT], 7)["people"] == 2


def test_a_computer_that_slept_adds_little(usage):
    users = people(ana=[FRAUD])
    usage.look(users)
    usage.clock.now += 8 * 3600
    usage.look(users)
    assert usage.of([FRAUD], 7)["session_hours"] == pytest.approx(180 / 3600)


def test_runs_count_when_they_end(usage):
    run = {"team": FRAUD, "kind": "job", "started": now() - timedelta(hours=2)}
    usage.run_ended(run, SUCCEEDED)
    usage.run_ended(run, FAILED)
    usage.run_ended(run | {"started": None}, FAILED)  # it never started
    usage.run_ended(run | {"team": "gone/away"}, FAILED)
    found = usage.of([FRAUD], 7)
    assert (found["runs"], found["failed"], found["people"]) == (2, 1, 0)
    assert found["job_hours"] == pytest.approx(4, abs=0.01)


def test_one_session_a_day_measures_the_folder(usage, monkeypatch):
    team = SETTINGS.team(FRAUD)
    assert usage.reported(team, 2 * GB, None) is True
    assert usage.reported(team, GB, None) is False  # someone else is at it
    usage.clock.now += 2 * 3600
    assert usage.reported(team, GB, None) is True  # that one never answered
    assert usage.reported(team, GB, 5 * GB) is False
    usage.clock.now += 2 * 3600
    assert usage.reported(team, GB, None) is False
    found = usage.of([FRAUD], 7)
    assert (found["memory"], found["folder"], found["tables"]) == (2 * GB, 5 * GB, None)
    day = now() + timedelta(days=1)
    monkeypatch.setattr(module, "now", lambda: day)
    assert usage.reported(team, GB, None) is True


def test_nobody_reports_more_than_their_limit(usage):
    usage.reported(SETTINGS.team(FRAUD), 900 * GB, None)
    assert usage.of([FRAUD], 7)["memory"] == 4 * GB


def test_the_size_of_the_tables(usage):
    usage.tables({"fraud": 100, "credit": 7, "somewhere": 9})
    usage.tables({"fraud": 120})
    assert [usage.of([key], 7)["tables"] for key in (FRAUD, CREDIT)] == [120, 7]
    assert usage.of([FRAUD, CREDIT], 7)["tables"] == 127


def test_earlier_days(usage, monkeypatch):
    first, team = today(), SETTINGS.team(FRAUD)
    usage.tables({"fraud": 100})
    usage.reported(team, GB, 5)
    usage.run_ended({"team": FRAUD, "kind": "job", "started": now()}, SUCCEEDED)
    monkeypatch.setattr(module, "today", lambda: first + timedelta(days=10))
    usage.reported(team, 2 * GB, 9)
    week, month = usage.of([FRAUD], 7), usage.of([FRAUD], 30)
    assert (week["runs"], month["runs"], month["memory"]) == (0, 1, 2 * GB)
    assert week["tables"] == 100 and week["folder"] == 9  # the last that is known of each
    usage.settings = replace(SETTINGS, hub=SETTINGS.hub | {"usage_days": 5})
    usage.forget_old()
    assert usage.of([FRAUD], 30)["runs"] == 0 and usage.of([FRAUD], 30)["folder"] == 9
    usage.settings = replace(SETTINGS, hub=SETTINGS.hub | {"usage_days": 0})
    monkeypatch.setattr(module, "today", lambda: first + timedelta(days=5000))
    usage.forget_old()
    assert usage.of([FRAUD], 7)["folder"] == 9


def test_a_line_for_each_team_and_day(usage):
    look(usage, people(ana=[FRAUD], ben=[CREDIT]), 61)
    usage.run_ended({"team": FRAUD, "kind": "job", "started": now() - timedelta(hours=1)}, FAILED)
    usage.reported(SETTINGS.team(FRAUD), GB, 77)
    usage.tables({"fraud": 100})
    lines = list(csv.DictReader(io.StringIO(usage.as_csv([FRAUD], 7))))
    assert lines == [
        {
            "day": today().isoformat(),
            "organization": "retail-banking",
            "team": "fraud-analytics",
            "people": "1",
            "session_hours": "1.0",
            "reserved_gb_hours": "2.0",
            "most_sessions": "1",
            "most_memory_bytes": str(GB),
            "job_runs": "1",
            "failed_runs": "1",
            "job_hours": "1.0",
            "folder_bytes": "77",
            "database_bytes": "100",
            "app_hours": "0",
            "form_hours": "0",
        }
    ]


def test_sizes_for_people():
    shown = [size(one) for one in (None, 0, 900, 1536, 12 * GB, 3.14 * GB, 5000 * GB)]
    assert shown == ["Not known", "0 bytes", "900 bytes", "1.5 KB", "12 GB", "3.1 GB", "4.9 TB"]


def test_how_long_it_is_kept(tmp_path):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    place = f'packs_dir = "{(ROOT / "packs").as_posix()}"'
    (tmp_path / "statsforge.toml").write_text(text.replace("[hub]", f'[hub]\n{place}\nusage_days = "x"', 1))
    with pytest.raises(SettingsError, match="usage_days"):
        load_settings(tmp_path / "statsforge.toml")
