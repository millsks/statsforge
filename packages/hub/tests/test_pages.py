"""Who may open a published page, and what can be published."""

import asyncio
import gzip
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")

from statsforge_hub import pages as module
from statsforge_hub.auth import StatsforgeAuthenticator
from statsforge_hub.claims import EntitlementRules
from statsforge_hub.hooks import make_options_form
from statsforge_hub.job_access import groups_for
from statsforge_hub.launch import LaunchDenied, available_teams, has_write_role, resolve_launch
from statsforge_hub.pages import PageRefused, PageStore, Reader, claims_needed, unpacked
from statsforge_hub.platform_page import may_look
from statsforge_hub.settings import load_settings

ROOT = Path(__file__).parents[3]
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
SETTINGS = load_settings(ROOT / "statsforge.toml")
VIEWER = {f"{FRAUD}:viewer"}
BY = {"published_by": "ana", "job": "", "run": ""}


def pack(page="<p>Hello</p>"):
    return gzip.compress(page.encode())


@pytest.fixture
def store(tmp_path):
    return PageStore(f"sqlite:///{tmp_path / 'hub.sqlite'}")


def publish(store, name="sales", team=FRAUD, page="<p>Hello</p>", claims=(), shared=None, title="Sales"):
    return store.publish(team, name, pack(page), title=title, claims=claims, shared=shared, **BY)


def opens(page, *groups):
    return Reader(frozenset(groups)).may_open(page)


def test_a_page_opens_for_its_team_only_until_it_is_shared(store):
    page = publish(store)
    assert opens(page, FRAUD, f"{FRAUD}:reader") and not opens(page, *VIEWER)
    store.share(FRAUD, "sales", True)
    page = store.about(FRAUD, "sales")
    assert opens(page, FRAUD) and opens(page, *VIEWER)
    for others in ((), (CREDIT, f"{CREDIT}:admin"), (f"{CREDIT}:viewer",), ("platform-admin",)):
        assert not opens(page, *others), others
    store.share(FRAUD, "sales", False)
    assert not opens(store.about(FRAUD, "sales"), *VIEWER)


def test_a_page_from_hidden_data_needs_the_same_claims(store):
    page = publish(store, claims=["app:all-customers"], shared=True)
    assert not opens(page, FRAUD, f"{FRAUD}:admin") and not opens(page, *VIEWER)
    assert opens(page, FRAUD, "claim:app:all-customers") and opens(page, *VIEWER, "claim:app:all-customers")
    assert Reader(frozenset({FRAUD})).missing(page) == ["app:all-customers"]


def test_only_claims_about_the_teams_own_data_count():
    rules = [
        SimpleNamespace(schema="fraud", claims={"app:all", "app:east"}),
        SimpleNamespace(schema="credit", claims={"app:credit"}),
    ]
    settings = replace(SETTINGS, rules=tuple(rules))
    found = claims_needed(settings, SETTINGS.team(FRAUD), {"app:all", "app:credit", "app:unknown"})
    assert found == {"app:all"}


def test_publishing_again_keeps_the_address_and_who_may_open_it(store):
    first = publish(store, shared=True)
    again = publish(store, page="<p>New</p>", title="Sales 2")
    assert (again["version"], again["shared"], again["title"]) == (2, True, "Sales 2")
    assert again["created"] == first["created"] and again["fingerprint"] != first["fingerprint"]
    assert store.content(FRAUD, "sales", 1) is None  # someone allowed to see the old one isn't given the new one
    assert gzip.decompress(store.content(FRAUD, "sales", 2)) == b"<p>New</p>"
    assert publish(store, shared=False)["shared"] is False


def test_taking_down(store):
    publish(store)
    publish(store, team=CREDIT)
    assert store.take_down(FRAUD, "sales") and not store.take_down(FRAUD, "sales")
    assert store.about(FRAUD, "sales") is None and [one["team"] for one in store.of([FRAUD, CREDIT])] == [CREDIT]


def test_what_is_refused(store, monkeypatch):
    for wrong in (b"", b"plain", pack()[:-5], gzip.compress(b"\xff\xfe"), pack("  "), pack() + b"more"):
        with pytest.raises(PageRefused):
            unpacked(wrong)
    monkeypatch.setattr(module, "MOST_SHOWN", 1000)
    with pytest.raises(PageRefused, match="too large"):
        unpacked(pack("x" * 5000))  # small when it is sent
    monkeypatch.setattr(module, "MOST_PAGES", 1)
    publish(store)
    publish(store)
    with pytest.raises(PageRefused, match="Take one down"):
        publish(store, "another")


def test_a_viewer_can_do_nothing_else():
    authenticator = StatsforgeAuthenticator(data_claims={"app:all"})
    state = {
        authenticator.user_auth_state_key: {"entitlements": [f"statsforge:{FRAUD.replace('/', ':')}:viewer", "app:all"]}
    }
    groups = asyncio.run(authenticator.get_user_groups(state))
    assert groups == VIEWER | {"claim:app:all"}
    assert available_teams(SETTINGS, groups) == [] and not has_write_role(FRAUD, groups)
    with pytest.raises(LaunchDenied):
        resolve_launch(SETTINGS, "vic", groups, {"team": FRAUD, "pack": "data-science"}, [])
    names = [SimpleNamespace(name=name) for name in groups]
    assert not may_look(SimpleNamespace(groups=names))
    spawner = SimpleNamespace(user=SimpleNamespace(groups=names))
    assert "You have no sessions" in make_options_form(SETTINGS)(spawner)
    # A job's account with only this role has no access either.
    entries = [f"statsforge:{FRAUD.replace('/', ':')}:viewer"]
    assert groups_for(SETTINGS.team(FRAUD), entries, EntitlementRules(), set()) == set()


def test_where_people_go_after_signing_in():
    assert Reader(frozenset(VIEWER)).only_reads
    assert not Reader(frozenset(VIEWER | {CREDIT})).only_reads and not Reader(frozenset({"platform-admin"})).only_reads
    assert Reader(frozenset(VIEWER | {CREDIT, f"{CREDIT}:member", "claim:a/b"})).teams == {FRAUD, CREDIT}
