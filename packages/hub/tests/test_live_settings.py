"""The settings file changes while everything runs."""

import asyncio
import copy
import logging
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from statsforge_hub import audit
from statsforge_hub.live_settings import LIVE, LiveSettings, _is_live

ROOT = Path(__file__).parents[3]
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
LIMIT = 'title = "Fraud Analytics"\nmax_sessions = 5'
MORE, NONE = LIMIT.replace("5", "9"), LIMIT.replace("5", "0")


class Site:
    def __init__(self, folder, monkeypatch):
        self.file, self.records, self.told = folder / "statsforge.toml", [], []
        for pack in (ROOT / "packs").glob("*/pack.toml"):
            place = folder / "packs" / pack.parent.name
            place.mkdir(parents=True)
            (place / "pack.toml").write_bytes(pack.read_bytes())
        self.text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
        self.save(self.text)
        monkeypatch.setattr(audit, "write", lambda event, *_, **about: self.records.append((event, about)))
        self.live = LiveSettings(self.file)
        self.live.follow(lambda old, new: self.told.append((old, new)))

    def save(self, text):
        self.file.write_text(text, encoding="utf-8")

    def change(self, old, new):
        assert old in self.text
        self.save(self.text.replace(old, new, 1))

    def look(self, times=2):
        async def looks():
            for _ in range(times):
                await self.live.look()

        asyncio.run(looks())


@pytest.fixture
def site(tmp_path, monkeypatch):
    return Site(tmp_path, monkeypatch)


def test_a_new_limit_comes_into_use(site):
    before = site.live.current
    site.change(LIMIT, MORE)
    site.look(1)
    assert site.live.team(FRAUD).max_sessions == 5 and not site.told  # it may still be half saved
    site.look(1)
    assert site.live.team(FRAUD).max_sessions == 9
    assert site.told == [(before, site.live.current)]
    ((event, about),) = site.records
    assert event == "settings.change" and about["settings"] == site.live.fingerprint != before.fingerprint
    assert about["changes"] == ["organizations.retail-banking.teams.fraud-analytics.max_sessions"]
    site.look(3)
    assert len(site.records) == 1


def test_a_request_keeps_what_it_started_with(site):
    during = site.live.current
    site.change(LIMIT, MORE)
    site.look()
    assert during.current.team(FRAUD).max_sessions == 5


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        (LIMIT, NONE, "max_sessions must be a positive number"),
        (LIMIT, LIMIT + " or 6", "line"),
        ("[organizations.retail-banking]", "organizations = 3\n[organizations.retail-banking]", ""),
        ("[hub]", '[hub]\npacks_dir = "elsewhere"', "no pack called"),
        ("[hub]", "[hub]\nrecheck_access_minutes = 5", "need a restart: hub.recheck_access_minutes"),
        ("[hub]", "[audit]\nfolder = 'x'\n[hub]", "need a restart: audit.folder"),
    ],
)
def test_the_earlier_settings_stay(site, old, new, why):
    before = site.live.current
    site.change(old, new)
    site.look(4)
    assert site.live.current is before and not site.told
    assert why in site.live.problem != ""
    assert [event for event, _ in site.records] == ["settings.refuse"]  # once, and not at every look
    site.save(site.text)
    site.look()
    assert not site.live.problem and len(site.records) == 1 and not site.told


def test_a_corrected_file_comes_into_use(site):
    site.change(LIMIT, NONE)
    site.look()
    site.change(LIMIT, MORE)
    site.look()
    assert site.live.team(FRAUD).max_sessions == 9 and not site.live.problem


def test_a_file_that_is_gone_for_a_moment(site):
    before = site.live.current
    site.file.unlink()
    site.look(3)
    assert site.live.current is before and "can't be read" in site.live.problem
    assert len(site.records) == 1
    site.save(site.text)
    site.look()
    assert not site.live.problem


@pytest.mark.skipif(os.name == "nt", reason="Links need extra rights there")
def test_a_file_that_kubernetes_changes(site):
    """It writes a new folder, lets a link lead there, and deletes the earlier one."""
    folder = site.file.parent
    for number, text in (("1", site.text), ("2", site.text.replace(LIMIT, MORE))):
        (folder / number).mkdir()
        (folder / number / "statsforge.toml").write_text(
            text.replace("[email]", '[email]\nca_file = "data/mail.crt"', 1)
        )
        (folder / number / "mail.crt").write_text("a certificate")
    site.file.unlink()
    (folder / "data").symlink_to("1")
    site.file.symlink_to("data/statsforge.toml")
    live = LiveSettings(site.file)

    async def looks():
        await live.look()
        (folder / "next").symlink_to("2")
        (folder / "next").replace(folder / "data")
        shutil.rmtree(folder / "1")
        for _ in range(2):
            await live.look()

    asyncio.run(looks())
    assert live.team(FRAUD).max_sessions == 9 and not live.problem
    assert live.path.read_text() == site.file.read_text()
    # A certificate beside it is still found, too.
    assert live.email.ca_file == str(folder / "data" / "mail.crt") and Path(live.email.ca_file).exists()


def test_a_changed_pack_and_a_comment(site):
    pack = site.file.parent / "packs" / "visualization" / "pack.toml"
    pack.write_text(pack.read_text().replace('version = "0.1.0"', 'version = "0.2.0"'))
    site.look()
    assert site.live.packs["visualization"].version == "0.2.0"
    assert site.records[-1][1]["changes"] == ["packs.visualization"]
    site.save("# Nothing else\n" + site.text)
    site.look()
    assert site.records[-1][1]["changes"] == []


def test_a_part_that_fails_does_not_stop_the_others(site, caplog):
    logging.getLogger("statsforge").propagate = True
    site.live.follow(lambda old, new: 1 / 0)
    later = []
    site.live.follow(lambda old, new: later.append(new))
    site.change(LIMIT, MORE)
    site.look()
    assert later and "Restart it" in caplog.text


def test_a_copy_goes_on_changing(site):
    """JupyterHub copies what it is configured with."""
    copied = copy.deepcopy({"settings": site.live})["settings"]
    site.change(LIMIT, MORE)
    site.look()
    assert copied.team(FRAUD).max_sessions == 9
    with pytest.raises(AttributeError):
        _ = copied.nothing_like_this


def test_what_needs_a_restart():
    for name in ("hub.idle_hours", "organizations.a.teams.b.title", "data.rules.x.hide", "platform.packs", "email"):
        assert _is_live(name), name
    for name in ("hub.public_url", "data.port", "hub", "data", "logs.format", "emails", "oidc.server_url", "new.thing"):
        assert not _is_live(name), name
    assert sorted(LIVE) == list(LIVE)


def test_the_hub_reads_claims_in_the_new_way(site):
    pytest.importorskip("cronsim", reason="The hub doesn't run here")
    from statsforge_hub.auth import StatsforgeAuthenticator, claim_options

    authenticator = StatsforgeAuthenticator(**claim_options(site.live))
    user = SimpleNamespace(_auth_refreshed=5.0)
    site.live.follow(lambda old, new: authenticator.use(old, new, {1: user}))
    site.change(LIMIT, MORE)
    site.look()
    assert user._auth_refreshed == 5.0  # nothing about claims has changed
    site.change("[oidc]", '[oidc]\nplatform_admins = ["APP_ADMIN"]')
    site.look()
    assert authenticator.platform_entitlements == {"APP_ADMIN"} and user._auth_refreshed is None
