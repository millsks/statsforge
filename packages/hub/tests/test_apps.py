"""Live apps: who gets in, when they start and stop, and what they may use."""

import asyncio
import logging
import re
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")

from statsforge_hub.apps import READS_FOR, Apps, Tickets, check_app, state_of
from statsforge_hub.job_access import JobAccessRefused, account_name
from statsforge_hub.job_releases import read_manifest
from statsforge_hub.job_store import APP, FAILED, RUNNING, STARTING, STOPPED, WAITING, JobStore, now
from statsforge_hub.jobs import JobError, Scheduler
from statsforge_hub.launch import resolve_job
from statsforge_hub.pages import Reader
from statsforge_hub.settings import AppLimits, JobAccount, Pack, SettingsError, Team, _served

LIBRARY = {"warehouse": {"kind": "postgres", "schema": "fraud"}}
RULE = SimpleNamespace(schema="fraud", claims={"pii"})


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


class Hub:
    """JupyterHub's part, with one team."""

    def __init__(self, store, **limits):
        account = JobAccount("fraud-jobs", max_running=1, apps=AppLimits(**limits))
        self.team = Team("retail", "fraud", "Fraud", 5, 1, "4G", LIBRARY, jobs=account)
        self.settings = SimpleNamespace(
            organizations={"retail": SimpleNamespace(teams={"fraud": self.team}, packs=["visual"])},
            packs={"visual": Pack("visual", "Visual", "1", "visual")},
            team=lambda key: self.team if key == "retail/fraud" else None,
            rules=[RULE],
        )
        self.groups, self.sessions, self.clock, self.store = {"retail/fraud", "retail/fraud:member"}, {}, Clock(), store
        authenticator = SimpleNamespace(log=logging.getLogger("apps"), job_groups=self.job_groups)
        self.scheduler = Scheduler(self.settings, store, self, authenticator, "http://hub", "t")
        self.scheduler._ask = self.ask
        self.scheduler.look_now = lambda: None
        self.apps = self.scheduler.apps = Apps(self.scheduler, b"secret", self.clock)

    def __getitem__(self, name):
        return SimpleNamespace(name=name, orm_spawners=self.sessions, spawners=self.sessions)

    async def job_groups(self, team):
        if isinstance(self.groups, Exception):
            raise self.groups
        return self.groups

    async def ask(self, method, path, body=None, ignore=(), timeout=0):
        if found := re.search(r"/servers/(.+)", path):
            if method == "POST":
                assert self.scheduler.expected(account_name(self.team), found[1])
                server = SimpleNamespace(base_url=f"/user/job/{found[1]}/")
                self.sessions[found[1]] = SimpleNamespace(ready=True, pending=None, server=server)
            else:
                self.sessions.pop(found[1], None)

    def look(self, times=1):
        for _ in range(times):
            asyncio.run(self.scheduler.look())

    def app(self, name="explore", **values):
        usual = {
            "file": "explore.py", "code": b"x", "code_hash": "h", "pack": "visual", "schedule": "", "time_zone": "",
            "parameters": {}, "enabled": True, "author": "ana", "changed": now() - timedelta(hours=9), "covers": [],
            "approved_by": "", "approved_for": [], "kind": APP, "title": name, "shared": False, "always_on": False,
            "notify": [], "follows": [],
        }  # fmt: skip
        return self.store.add_job(name=name, team=self.team.key, **usual | values)

    def serving(self, app):
        """Someone reads it, and it has started."""
        self.apps.use(app)
        self.look()
        run = self.apps.running(app)
        self.store.change_run(run["id"], state=RUNNING, serving=True)
        return self.store.run(run["id"])

    def ended(self, app):
        return [(run["state"], run["reason"]) for run in self.store.runs(self.team.key, app["name"], kind=APP)]


@pytest.fixture
def store(tmp_path):
    found = JobStore(f"sqlite:///{tmp_path}/hub.sqlite")
    yield found
    found.engine.dispose()


@pytest.fixture
def hub(store):
    return Hub(store)


# --- Tickets


def test_a_ticket_lets_in_one_reader_to_one_app_while_they_are_there():
    clock = Clock()
    tickets = Tickets(b"secret", clock)
    ticket = tickets.give(7, "app-1")
    assert tickets.reader(ticket, "app-1") == 7
    assert tickets.reader(ticket, "app-2") is None and Tickets(b"other", clock).reader(ticket, "app-1") is None
    for forged in ("8" + ticket[1:], ticket[:-1] + "x", "", "7", "....", ticket + "é"):
        assert tickets.reader(forged, "app-1") is None, forged
    clock.now += READS_FOR - 1
    assert tickets.renew(ticket, 7, "app-1") == ticket  # the page is still open
    clock.now += READS_FOR - 1
    assert tickets.reader(ticket, "app-1") == 7
    assert tickets.renew(ticket, 8, "app-1") != ticket  # nobody can keep someone else's alive
    clock.now += 2
    assert tickets.reader(ticket, "app-1") is None  # the page was closed


def test_a_ticket_works_for_a_day_at_most_and_after_a_restart_only_if_the_page_is_open():
    clock = Clock()
    ticket = Tickets(b"secret", clock).give(7, "app")
    clock.now += 3600
    restarted = Tickets(b"secret", clock)
    assert restarted.reader(ticket, "app") == 7
    clock.now += READS_FOR + 1
    assert restarted.reader(ticket, "app") is None
    assert restarted.renew(ticket, 7, "app") == ticket and restarted.reader(ticket, "app") == 7
    clock.now += 24 * 3600
    assert restarted.renew(ticket, 7, "app") != ticket


# --- Who gets in


def opens(hub, app, *groups):
    return asyncio.run(hub.apps.may_open(app, Reader(frozenset(groups))))


def test_an_app_opens_like_a_page_of_its_team(hub, store):
    app = hub.app()
    assert opens(hub, app, "retail/fraud") and not opens(hub, app, "retail/fraud:viewer")
    assert opens(hub, app | {"shared": True}, "retail/fraud:viewer")
    for others in ((), ("retail/credit",), ("retail/credit:viewer",), ("platform-admin",)):
        assert not opens(hub, app | {"shared": True}, *others), others
    assert not opens(hub, app | {"enabled": False}, "retail/fraud")


def test_who_reads_it_needs_what_the_account_can_see(hub):
    app = hub.app(covers=["pii", "other"])
    hub.groups |= {"claim:pii", "claim:other"}
    assert not opens(hub, app, "retail/fraud") and opens(hub, app, "retail/fraud", "claim:pii")
    # It may still hold what the account could see when it started.
    hub.serving(app)
    hub.groups -= {"claim:pii"}
    hub.clock.now += 3600
    assert not opens(hub, app, "retail/fraud")


def test_nobody_gets_in_when_nobody_can_say_what_the_account_sees(hub):
    app = hub.app()
    for hub.groups in (JobAccessRefused("no"), set()):
        with pytest.raises(JobAccessRefused):
            opens(hub, app, "retail/fraud")
    assert not opens(hub, app, "retail/credit")


def test_someone_inside_has_to_leave_when_their_access_goes(hub):
    app = hub.app(shared=True)
    run = hub.serving(app)
    people = {7: SimpleNamespace(groups=["retail/fraud:viewer"])}
    ticket = hub.apps.tickets.give(7, app["id"])

    def admit(**changes):
        return hub.apps.admit(app | changes, run, ticket, people.get)

    assert admit() and not admit(shared=False) and not admit(enabled=False)
    assert not hub.apps.admit(app, run | {"claims": {"pii"}}, ticket, people.get)
    people[7] = SimpleNamespace(groups=[])
    assert not admit()
    people.clear()
    assert not admit()


# --- Starting and stopping


def test_an_app_starts_for_its_first_reader_and_stops_when_nobody_reads(hub):
    app = hub.app()
    hub.look()
    assert hub.apps.running(app) is None and state_of(None) == "asleep"
    assert hub.apps.use(app, reading=False)[0] == "asleep"  # a tab in the background wakes nothing
    assert hub.apps.use(app)[0] == "starting" == hub.apps.use(app)[0]
    hub.look()
    (run,) = hub.store.active()
    assert run["state"] == STARTING and list(hub.sessions) == [f"app-{run['id']}"]
    hub.store.change_run(run["id"], state=RUNNING, serving=True)
    state, run = hub.apps.use(app)
    assert state == "ready"
    assert hub.apps.address(app, run, "T") == f"/user/job/app-{run['id']}/statsforge/app/T/explore"
    for _ in range(3):  # somebody is there
        hub.clock.now += 20 * 60
        hub.apps.use(app)
        hub.look()
    assert hub.apps.running(app)
    hub.clock.now += 31 * 60
    hub.apps.use(app, reading=False)
    hub.look()
    assert hub.ended(app) == [(STOPPED, "Nobody used it for 30 minutes.")] and not hub.sessions


def test_after_a_restart_of_the_hub_an_app_gets_its_time_again(hub):
    app = hub.app()
    hub.serving(app)
    hub.apps = hub.scheduler.apps = Apps(hub.scheduler, b"secret", hub.clock)
    hub.clock.now += 3600
    hub.look()
    assert hub.apps.running(app)
    hub.clock.now += 1801
    hub.look()
    assert not hub.apps.running(app)


def test_a_new_version_replaces_the_old_one_at_once_if_somebody_reads_it(hub):
    app = hub.app()
    first = hub.serving(app)
    hub.store.change_job(app["id"], changed=now(), code=b"new")
    app = hub.store.job(app["team"], app["name"])
    assert hub.apps.use(app) == ("starting", None)
    hub.look()
    second = hub.apps.running(app)
    assert second["id"] != first["id"] and hub.store.run(second["id"])["code"] == b"new"
    assert hub.store.run(first["id"])["reason"] == "A new version replaces it."


def test_apps_have_places_of_their_own(store):
    hub = Hub(store, max_running=1)
    one, two = hub.app("one"), hub.app("two")
    job = hub.app("job", kind="job", schedule="0 1 * * *", time_zone="UTC")
    store.add_run(job, now())
    hub.apps.use(one)
    hub.look()
    assert sorted(run["job_name"] for run in store.active() if run["state"] == STARTING) == ["job", "one"]
    hub.apps.use(two)
    hub.look()
    assert hub.apps.use(two)[0] == "full"
    hub.clock.now += 130  # the reader gave up
    store.change_run(hub.apps.running(two)["id"], created=now() - timedelta(minutes=5))
    hub.apps.use(one)
    hub.look()
    assert hub.ended(two) == [(STOPPED, "Nobody was waiting for it any more.")]


def test_a_broken_app_rests_longer_each_time(hub):
    app, rests = hub.app(), []
    for _ in range(3):
        run = hub.apps.start(app)
        hub.store.change_run(run["id"], state=FAILED, started=now())
        rests.append(round(hub.apps.rests(app) / 60))
        hub.store.change_run(run["id"], (FAILED,), ended=now() - timedelta(hours=1))
        hub.store.change_run(run["id"], (FAILED,), started=now() - timedelta(hours=1))
    assert rests == [1, 2, 4] and hub.apps.rests(app) == 0
    run = hub.apps.start(app)
    hub.store.change_run(run["id"], state=FAILED, started=now())
    assert hub.apps.use(app) == ("failed", None) and not hub.store.active()
    # Publishing it again is a new start.
    hub.store.change_job(app["id"], changed=now())
    assert hub.apps.rests(hub.store.job(app["team"], "explore")) == 0


def test_an_app_that_never_answers_is_stopped(hub):
    app = hub.app()
    hub.apps.use(app)
    hub.look()
    run = hub.apps.running(app)
    hub.store.change_run(run["id"], started=now() - timedelta(minutes=11))
    hub.look()
    assert hub.ended(app)[0][0] == FAILED and "didn't answer" in hub.ended(app)[0][1]


def test_always_on_needs_an_administrator(store):
    app = Hub(store).app(always_on=True)
    hub = Hub(store)
    hub.look()
    assert hub.apps.running(app) is None
    hub = Hub(store, always_on=True)
    hub.look()
    run = hub.apps.running(app)
    assert run and run["state"] in (WAITING, STARTING)
    store.change_run(run["id"], state=RUNNING, serving=True, started=now() - timedelta(days=3))
    hub.look()
    hub.clock.now += 24 * 3600
    hub.look()
    assert hub.apps.running(app)["id"] == run["id"]  # neither the time nor a job's longest run ends it
    store.change_run(run["id"], state=FAILED)
    hub.look()
    assert hub.apps.running(app)["id"] != run["id"]


def test_an_app_that_sees_more_than_its_author_needs_approval(hub):
    app = hub.app()
    hub.groups |= {"claim:pii"}
    hub.apps.use(app)
    hub.look()
    assert hub.ended(app)[0][0] == FAILED and "needs approval" in hub.ended(app)[0][1]


def test_an_app_that_is_taken_down_stops(hub):
    app = hub.app()
    hub.serving(app)
    hub.store.delete_job(app["id"])
    hub.look()
    assert not hub.store.active() and not hub.sessions


def test_jobs_and_apps_stay_apart(hub):
    hub.app("explore")
    hub.app("daily", kind="job")
    assert [one["name"] for one in hub.store.jobs(hub.team.key)] == ["daily"]
    assert [one["name"] for one in hub.store.apps([hub.team.key])] == ["explore"] and hub.store.apps([]) == []


# --- What it may use


def test_an_app_only_reads_and_has_limits_of_its_own(store):
    hub = Hub(store, mem_limit="512M", cpu_limit=0.5)
    given = hub.settings, account_name(hub.team), hub.groups, hub.team.key, "visual", "a1"
    job, app = resolve_job(*given), resolve_job(*given, kind=APP)
    assert job.can_write and job.limits["mem_limit"] == "4G"
    assert not app.can_write
    assert app.limits == {"cpu_limit": 0.5, "mem_limit": "512M", "cpu_request": 0.25, "mem_request": "512M"}


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"memory": "1G"}, "use only"),
        ({"max_running": -1}, "whole number"),
        ({"max_running": 1.5}, "whole number"),
        ({"max_running": True}, "whole number"),
        ({"idle_minutes": 0}, "positive"),
        ({"mem_limit": "much"}, "amount of memory"),
        ({"always_on": "yes"}, "true or false"),
        ([], "use only"),
    ],
)
def test_settings_that_make_no_sense_are_refused(options, message):
    with pytest.raises(SettingsError, match=message):
        _served("apps", options, AppLimits)
    assert _served("apps", {"max_running": 0}, AppLimits).max_running == 0


@pytest.mark.parametrize(
    ("asked", "message"),
    [
        ({"pack": "other"}, "no pack"),
        ({"title": "x" * 201}, "title"),
        ({"parameters": []}, None),
        ({"parameters": [1]}, "Parameters"),
        ({"share": "yes"}, "true or false"),
        ({"always_on": True}, "administrator"),
    ],
)
def test_what_can_be_published(hub, asked, message):
    if message is None:
        assert check_app("explore-it", {"pack": "visual"} | asked, hub.team, hub.settings)["title"] == "Explore it"
        return
    with pytest.raises(JobError, match=message):
        check_app("explore", {"pack": "visual"} | asked, hub.team, hub.settings)


def test_a_team_without_apps_cant_publish_or_open_one(store):
    hub = Hub(store, max_running=0)
    with pytest.raises(JobError, match="administrator"):
        check_app("explore", {"pack": "visual"}, hub.team, hub.settings)
    assert not opens(hub, hub.app(), "retail/fraud")


# --- Releases


def manifest(text):
    return read_manifest({"statsforge-jobs.toml": text.encode()}, "prod")[1]


def test_a_release_brings_apps():
    text = 'name = "reports"\n[jobs.load]\nfile = "load.py"\n[apps.explore]\nfile = "explore.py"\ntitle = "Explore"\n'
    found = manifest(text + "[environments.prod.apps.explore]\nshare = true\n[environments.sit.apps.explore]\n")
    assert found["load"]["kind"] == "job"
    assert found["explore"] | {"parameters": {}} == {
        "file": "explore.py", "title": "Explore", "share": True, "parameters": {}, "kind": APP,
    }  # fmt: skip
    wrong = {
        '[apps.load]\nfile = "a.py"': "can only be one of",
        '[apps.b]\nfile = "a.py"\nschedule = "0 1 * * *"': "unknown setting schedule",
        "[environments.prod.apps.load]\nshare = true": "isn't an app",
        '[environments.prod.apps.explore]\nfile = "b.py"': "can't change file",
    }
    for more, message in wrong.items():
        with pytest.raises(JobError, match=message):
            manifest(text + more)


def test_settings_replace_keeps_the_usual_limits():
    assert replace(JobAccount("a"), max_running=3).apps == AppLimits()
