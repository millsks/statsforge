"""What each administrator sees, and that nobody else does."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")

from statsforge_hub.auth import StatsforgeAuthenticator
from statsforge_hub.claims import PLATFORM_GROUP
from statsforge_hub.platform_page import Seen, ago, may_look, sessions
from statsforge_hub.settings import SettingsError, load_settings

ROOT = Path(__file__).parents[3]
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
MORE = """
[package_sources.credit-only]
kind = "conda"
url = "https://packages.example.com/credit"
sign_in = "shared"
username = "robot"
teams = ["commercial-banking/credit-risk"]

[data.rules.customers]
schema = "credit"
tables = ["*"]
hide = ["name"]
"""


def load(folder, oidc="", more=MORE):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    text = text.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    (folder / "statsforge.toml").write_text(text.replace("[oidc]", f"[oidc]\n{oidc}", 1) + more, encoding="utf-8")
    return load_settings(folder / "statsforge.toml")


@pytest.fixture
def settings(tmp_path):
    return load(tmp_path)


def person(*groups):
    return SimpleNamespace(groups=[SimpleNamespace(name=name) for name in groups])


def test_who_may_look():
    assert may_look(person(PLATFORM_GROUP)) and may_look(person(FRAUD, f"{FRAUD}:admin"))
    for groups in (
        (),
        (FRAUD, f"{FRAUD}:member"),
        (FRAUD, f"{FRAUD}:reader"),
        ("claim:x:admin",),
        ("claim:platform-admin",),
    ):
        assert not may_look(person(*groups)), groups
    assert not may_look(None)


def test_an_admin_of_a_team_sees_only_that_team(settings):
    all_of_it, fraud = (
        Seen(settings, {PLATFORM_GROUP}),
        Seen(settings, {FRAUD, f"{FRAUD}:admin", CREDIT, f"{CREDIT}:member"}),
    )
    assert set(all_of_it.teams) == {FRAUD, CREDIT} and set(fraud.teams) == {FRAUD}
    assert [one["about"].name for one in fraud.organizations()] == ["retail-banking"]
    names = [{source["about"].name for source in one.sources()} for one in (all_of_it, fraud)]
    assert "credit-only" in names[0] and "credit-only" not in names[1] and "conda-forge" in names[1]
    assert [rule.name for rule in all_of_it.rules()] == ["customers"] and fraud.rules() == []


def test_sessions(settings):
    def spawner(team, ready=True, pending=None, active=True, minutes=5):
        row = SimpleNamespace(started=(NOW - timedelta(minutes=minutes)).replace(tzinfo=None), last_activity=None)
        about = {"team": team, "pack": "data-science"}
        return SimpleNamespace(
            user_options=about, ready=ready, pending=pending, active=active, orm_spawner=row, can_write=False
        )

    users = {
        1: SimpleNamespace(name="ana", spawners={"": spawner(FRAUD), "old": spawner(FRAUD, active=False)}),
        2: SimpleNamespace(name="ben", spawners={"": spawner(CREDIT, ready=False, pending="spawn")}),
        3: SimpleNamespace(name="job:retail-banking:fraud-analytics", spawners={"run-1": spawner(FRAUD)}),
        4: SimpleNamespace(name="eve", spawners={"": spawner("gone/team")}),
    }
    found = sessions(users, Seen(settings, {PLATFORM_GROUP}), NOW)
    assert [(one["person"], one["state"]) for one in found] == [("ben", "Starting"), ("ana", "Running")]
    assert found[1]["running"] == "5 min" and not found[1]["writes"]
    assert [one["person"] for one in sessions(users, Seen(settings, {f"{FRAUD}:admin"}), NOW)] == ["ana"]


def test_how_long_ago():
    found = [ago((NOW - timedelta(minutes=one)).replace(tzinfo=None), NOW) for one in (-3, 59, 61, 60 * 47, 60 * 50)]
    assert found == ["0 min", "59 min", "1 h 1 min", "47 h 0 min", "2 days"] and ago(None, NOW) == ""


def test_the_claim(settings, tmp_path):
    def groups(settings, *entries):
        found = StatsforgeAuthenticator(
            entitlements=settings.entitlements, platform_entitlements=set(settings.platform_entitlements)
        )
        state = {found.user_auth_state_key: {"entitlements": list(entries)}}
        return asyncio.run(found.get_user_groups(state))

    ours = "statsforge:platform:admin"
    assert groups(settings, ours) == {PLATFORM_GROUP}
    member = "statsforge:retail-banking:fraud-analytics:member"
    assert groups(settings, ours, member) == {PLATFORM_GROUP, FRAUD, f"{FRAUD}:member"}
    for wrong in ("statsforge:platform:admin:x", "Statsforge:platform:admin", "x:platform:admin", 3, None):
        assert PLATFORM_GROUP not in groups(settings, wrong, member)
    named = load(tmp_path, 'platform_admins = ["CN=APP-SF-ADMIN"]')
    assert groups(named, "CN=APP-SF-ADMIN") == {PLATFORM_GROUP} and groups(named, ours) == set()
    assert groups(load(tmp_path, "platform_admins = []"), ours) == set()


@pytest.mark.parametrize("value", ['"x"', "[3]", '[""]', '["statsforge:retail-banking:fraud-analytics:member"]'])
def test_settings_that_are_wrong(value, tmp_path):
    with pytest.raises(SettingsError, match="platform_admins"):
        load(tmp_path, f"platform_admins = {value}")
