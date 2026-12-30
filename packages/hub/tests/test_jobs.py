"""The scheduler, the accounts that jobs run as, and what the hub keeps about them."""

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from statsforge_hub import jobs
from statsforge_hub.claims import EntitlementRules
from statsforge_hub.job_access import JobAccessRefused, JobSignIn, account_name, account_team, groups_for
from statsforge_hub.job_store import FAILED, RUNNING, SKIPPED, STARTING, STOPPED, SUCCEEDED, WAITING, JobStore, now
from statsforge_hub.jobs import JobError, Scheduler, check_schedule, latest_and_next, next_time
from statsforge_hub.settings import JobAccount, Team

FRAUD = Team("retail", "fraud", "Fraud", 5, 1, "1G", jobs=JobAccount("fraud-jobs"))
CREDIT = Team("retail", "credit", "Credit", 5, 1, "1G", jobs=JobAccount("credit-jobs", max_running=1))
SETTINGS = SimpleNamespace(
    organizations={"retail": SimpleNamespace(teams={"fraud": FRAUD, "credit": CREDIT})},
    team=lambda key: {"retail/fraud": FRAUD, "retail/credit": CREDIT}.get(key),
)
CHICAGO = "America/Chicago"


def at(text):
    return datetime.fromisoformat(text)


# --- Schedules


def test_schedules_follow_the_clock_on_the_wall():
    # 5 p.m. in Chicago, in winter and in summer.
    assert next_time("0 17 * * *", CHICAGO, at("2026-12-30T12:00")) == at("2026-12-30T23:00")
    assert next_time("0 17 * * *", CHICAGO, at("2026-07-01T12:00")) == at("2026-07-01T22:00")
    # 2:30 doesn't exist on the night that clocks go forward, and the job still runs once.
    spring = next_time("30 2 * * *", CHICAGO, at("2027-03-14T06:00"))
    assert at("2027-03-14T07:30") <= spring <= at("2027-03-14T09:00")
    # 1:30 comes twice on the night that they go back, and the job runs once.
    autumn = next_time("30 1 * * *", CHICAGO, at("2026-11-01T05:00"))
    assert next_time("30 1 * * *", CHICAGO, autumn) == at("2026-11-02T07:30")
    assert next_time("", "", at("2026-01-01T00:00")) is None


@pytest.mark.parametrize(
    ("schedule", "zone", "message"),
    [
        ("0 6 * *", CHICAGO, "five parts"),
        ("0 6 * * * *", CHICAGO, "five parts"),
        ("0 25 * * *", CHICAGO, "isn't a schedule"),
        ("0 6 31 2 *", CHICAGO, "isn't a schedule|never comes"),
        ("* * * * *", CHICAGO, "every 5 minutes"),
        ("0,2 6 * * *", CHICAGO, "every 5 minutes"),
        ("0 6 * * *", "Chicago", "time zone"),
        ("0 6 * * *", "../etc/passwd", "time zone"),
    ],
)
def test_schedules_that_make_no_sense_are_refused(schedule, zone, message):
    with pytest.raises(JobError, match=message):
        check_schedule(schedule, zone)


def test_usual_schedules_are_accepted():
    for schedule in ("0 6 * * 1-5", "*/5 * * * *", "0 0 1 * *", "0 6 L * *", "0 0 1 1 *", ""):
        check_schedule(schedule, CHICAGO)


def test_a_missed_time_is_the_latest_one():
    def missed(schedule, first, moment):
        return latest_and_next({"schedule": schedule, "time_zone": "UTC", "next_at": at(first)}, at(moment))

    # Down from 16:55 to 17:05.
    assert missed("0 17 * * *", "2026-12-30T17:00", "2026-12-30T17:05") == (
        at("2026-12-30T17:00"),
        at("2026-12-31T17:00"),
    )
    assert missed("0 * * * *", "2026-12-30T01:00", "2026-12-30T06:20") == (
        at("2026-12-30T06:00"),
        at("2026-12-30T07:00"),
    )
    assert missed("0 0 1 * *", "2026-01-01T00:00", "2026-12-30T00:00") == (
        at("2026-12-01T00:00"),
        at("2027-01-01T00:00"),
    )
    assert missed("*/5 * * * *", "2020-01-01T00:00", "2026-12-30T00:03")[0] == at("2026-12-30T00:00")


# --- What jobs sign in as


def test_an_account_reaches_only_its_own_team():
    entries = ["statsforge:retail:fraud:member", "statsforge:retail:credit:admin", "pii", "other"]
    assert groups_for(FRAUD, entries, EntitlementRules(), {"pii"}) == {
        "retail/fraud",
        "retail/fraud:member",
        "claim:pii",
    }
    assert groups_for(FRAUD, entries[1:], EntitlementRules(), {"pii"}) == set()
    assert account_team(SETTINGS, account_name(FRAUD)) is FRAUD
    assert account_team(SETTINGS, "retail:fraud") is None and account_team(SETTINGS, "job:retail:gone") is None


KEYS = {name: rsa.generate_private_key(public_exponent=65537, key_size=2048) for name in ("old", "new", "strange")}


class Provider:
    def __init__(self):
        self.claims = {"iss": "https://sso", "client_id": "fraud-jobs", "entitlements": ["a"], "exp": time.time() + 60}
        self.listed, self.signer, self.asked = ["old"], "old", []

    async def fetch(self, url, label, **options):
        self.asked.append((url, options))
        if url == "keys":
            listed = [
                jwt.algorithms.RSAAlgorithm.to_jwk(KEYS[n].public_key(), as_dict=True) | {"kid": n} for n in self.listed
            ]
            return {"keys": listed}
        return {"access_token": self.token()}

    def token(self):
        return jwt.encode(self.claims, KEYS[self.signer], "RS256", headers={"kid": self.signer})

    def read(self, sign_in=None, basic=False, keys="keys", issuer="https://sso"):
        sign_in = sign_in or JobSignIn(self.fetch, lambda team: "s3cret&")
        return asyncio.run(sign_in.entitlements(FRAUD, "entitlements", "token", keys, issuer, basic))


def test_entitlements_come_from_a_signed_token():
    provider = Provider()
    sign_in = JobSignIn(provider.fetch, lambda team: "s3cret&", ["jobs", "groups"])
    assert provider.read(sign_in) == ["a"]
    body = provider.asked[0][1]["body"]
    assert "grant_type=client_credentials" in body and "scope=jobs+groups" in body and "client_secret=s3cret%26" in body
    provider.read(sign_in, basic=True)
    asked = [options for url, options in provider.asked if url == "token"][1]
    assert "secret" not in asked["body"] and asked["headers"]["Authorization"].startswith("Basic ")
    assert [url for url, _ in provider.asked].count("keys") == 1
    # The provider starts using a new key.
    provider.listed, provider.signer = ["old", "new"], "new"
    assert provider.read(sign_in) == ["a"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"signer": "strange"}, "doesn't list"),
        ({"claims": {"iss": "https://elsewhere"}}, "can't be trusted"),
        ({"claims": {"exp": time.time() - 3600}}, "can't be trusted"),
        ({"claims": {"client_id": "credit-jobs"}}, "another client"),
        ({"claims": {"azp": "credit-jobs"}}, "another client"),
        ({"claims": {"entitlements": None}, "drop": "entitlements"}, "no 'entitlements' claim"),
        ({"claims": {}, "drop": "exp"}, "can't be trusted"),
        ({"token": lambda: "opaque"}, "signed token"),
        # Signed with something everybody knows, or with nothing.
        ({"token": lambda: jwt.encode({"entitlements": ["a"]}, "x" * 32, "HS256", headers={"kid": "old"})}, "trusted"),
        ({"token": lambda: jwt.encode({"entitlements": ["a"]}, None, "none", headers={"kid": "old"})}, "trusted"),
    ],
)
def test_a_token_that_cannot_be_trusted_gives_nothing(change, message):
    provider = Provider()
    provider.claims |= change.get("claims", {})
    provider.claims.pop(change.get("drop"), None)
    provider.signer = change.get("signer", "old")
    provider.token = change.get("token", provider.token)
    with pytest.raises(JobAccessRefused, match=message):
        provider.read()


def test_a_token_needs_known_keys_and_the_right_audience():
    provider = Provider()
    with pytest.raises(JobAccessRefused, match="jwks_url"):
        provider.read(keys="")
    strict = JobSignIn(provider.fetch, lambda team: "x", audience="statsforge")
    with pytest.raises(JobAccessRefused, match="trusted"):
        provider.read(strict)
    provider.claims["aud"] = ["statsforge"]
    assert provider.read(strict) == ["a"]


# --- The scheduler


@pytest.fixture
def store(tmp_path):
    return JobStore(f"sqlite:///{tmp_path}/hub.sqlite")


def add(store, name="daily", team=FRAUD, **values):
    usual = {
        "file": "a.py", "code": b"print(1)", "code_hash": "h", "pack": "science", "schedule": "0 17 * * *",
        "time_zone": "UTC", "parameters": {"n": 1}, "enabled": True, "author": "ana", "changed": now(),
        "covers": [], "approved_by": "", "approved_for": [], "next_at": None,
    }  # fmt: skip
    return store.add_job(name=name, team=team.key, **usual | values)


class Hub:
    """JupyterHub's part: accounts with sessions that start and stop."""

    def __init__(self, store):
        self.asked, self.sessions, self.groups, self.answers = [], {}, {}, {}
        authenticator = SimpleNamespace(log=logging.getLogger("jobs"), job_groups=self.job_groups)
        self.scheduler = Scheduler(SETTINGS, store, self, authenticator, "http://hub", "t")
        self.scheduler._ask = self.ask

    def __getitem__(self, name):
        sessions = {key[1]: value for key, value in self.sessions.items() if key[0] == name}
        return SimpleNamespace(name=name, orm_spawners=sessions, spawners=sessions)

    async def job_groups(self, team):
        groups = self.groups.get(team.key, {team.key, f"{team.key}:member"})
        if isinstance(groups, Exception):
            raise groups
        self.scheduler.access_seen(team, groups)
        return groups

    async def ask(self, method, path, body=None, ignore=(), timeout=0):
        self.asked.append((method, path))
        if answer := self.answers.get(method):
            raise answer
        if "/servers/" in path:
            account, server = re.fullmatch(r"/users/(.+)/servers/(.+)", path.replace("%3A", ":")).groups()
            if method == "POST":
                assert self.scheduler.expected(account, server)[:2] == (body["team"], body["pack"])
                self.sessions[account, server] = SimpleNamespace(ready=True, pending=None)
            else:
                self.sessions.pop((account, server), None)

    def look(self):
        asyncio.run(self.scheduler.look())


@pytest.fixture
def hub(store):
    return Hub(store)


def states(store, team=FRAUD):
    return [(run["state"], run["reason"]) for run in store.runs(team.key)]


def test_a_job_that_came_due_during_an_outage_runs_once(store, hub):
    due = now().replace(microsecond=0) - timedelta(minutes=5)
    job = add(store, schedule=f"{due.minute} {due.hour} * * *", next_at=due.replace(second=0))
    hub.look()
    (run,) = store.runs(FRAUD.key)
    assert (run["state"], run["due"]) == (STARTING, due.replace(second=0))
    assert store.job(FRAUD.key, "daily")["next_at"] == due.replace(second=0) + timedelta(days=1)
    hub.look()
    assert len(store.runs(FRAUD.key)) == 1 and store.run(run["id"])["code"] == b"print(1)"
    # The account's session goes once the run has ended, and the code with it.
    store.change_run(run["id"], state=SUCCEEDED)
    assert hub.sessions
    hub.look()
    assert not hub.sessions and store.run(run["id"])["code"] is None and job["id"] == run["job_id"]


def test_a_paused_job_does_not_run(store, hub):
    add(store, enabled=False, next_at=now() - timedelta(minutes=1))
    hub.look()
    assert states(store) == []


def test_the_next_run_waits_for_one_that_started_late(store, hub):
    """The hub comes back at 16:55 a day later, and the missed run is still going at 17:00."""
    job = add(store, next_at=now() - timedelta(minutes=1))
    hub.look()
    for expected in ([STARTING, WAITING], [SKIPPED, STARTING, WAITING]):
        store.change_job(job["id"], next_at=now() - timedelta(seconds=1))
        hub.look()
        assert sorted(state for state, _ in states(store)) == expected
    first, second = sorted(store.active(), key=lambda run: run["created"])
    store.change_run(first["id"], state=SUCCEEDED)
    hub.look()
    assert store.run(second["id"])["state"] == STARTING and second["due"] > first["due"]


def test_teams_wait_for_their_own_places(store, hub):
    for name in ("one", "two", "three"):
        for team in (FRAUD, CREDIT):
            store.add_run(add(store, name, team), now())
    hub.look()
    assert sorted(state for state, _ in states(store)) == [STARTING, STARTING, WAITING]
    assert sorted(state for state, _ in states(store, CREDIT)) == [STARTING, WAITING, WAITING]
    # In the order that they were asked for.
    assert next(run for run in store.runs(CREDIT.key) if run["state"] == STARTING)["job_name"] == "one"


def test_nothing_else_can_start_an_accounts_session(store, hub):
    run = store.add_run(add(store), now())
    account = account_name(FRAUD)
    assert hub.scheduler.expected(account, f"run-{run['id']}") is None  # it is waiting
    hub.look()
    assert hub.scheduler.expected(account, f"run-{run['id']}") == (FRAUD.key, "science", run["id"])
    assert hub.scheduler.expected(account_name(CREDIT), f"run-{run['id']}") is None
    assert hub.scheduler.expected(account, "run-x") is None and hub.scheduler.expected(account, "") is None


def test_a_job_that_sees_more_than_its_author_needs_approval(store, hub):
    hub.groups[FRAUD.key] = {FRAUD.key, f"{FRAUD.key}:member", "claim:pii"}
    job = add(store)
    store.add_run(job, now())
    hub.look()
    assert states(store) == [(FAILED, "It needs approval first, because it can see more than its author: pii")]
    store.change_job(job["id"], approved_by="cam", approved_for=["pii"])
    run = store.add_run(job, now())
    hub.look()
    assert store.run(run["id"])["state"] == STARTING
    assert not jobs.may_see(store.run(run["id"]), {FRAUD.key})
    assert jobs.may_see(store.run(run["id"]), {FRAUD.key, "claim:pii"})
    # The account gains something while it runs.
    asyncio.run(hub.scheduler.authenticator.job_groups(FRAUD))
    hub.groups[FRAUD.key] = {*hub.groups[FRAUD.key], "claim:hr"}
    asyncio.run(hub.scheduler.authenticator.job_groups(FRAUD))
    assert store.run(run["id"])["claims"] == {"pii", "hr"}
    hub.look()
    assert store.run(run["id"])["state"] == STOPPED


def test_a_job_that_changed_does_not_run_its_old_code(store, hub):
    job = add(store)
    store.add_run(job, now())
    store.change_job(job["id"], changed=now() + timedelta(seconds=1))
    hub.look()
    assert states(store) == [(STOPPED, "The job was changed before this run could start.")]


def test_access_that_is_gone_ends_it_and_an_outage_only_delays_it(store, hub):
    from statsforge_hub.auth import SignInUnavailable

    run = store.add_run(add(store), now())
    hub.groups[FRAUD.key] = SignInUnavailable()
    hub.look()
    (state, reason), *_ = states(store)
    assert state == WAITING and "sign-in service" in reason
    hub.groups[FRAUD.key] = JobAccessRefused("The sign-in service refused the team's job account.")
    hub.look()
    assert states(store) == [(FAILED, "The sign-in service refused the team's job account.")]
    # One that is running, and whose session the recheck stopped.
    del hub.groups[FRAUD.key]
    run = store.add_run(store.job(FRAUD.key, "daily"), now())
    hub.look()
    store.change_run(run["id"], state=RUNNING)
    hub.sessions[account_name(FRAUD), f"run-{run['id']}"].ready = False
    hub.look()
    assert store.run(run["id"])["state"] == FAILED and "access was removed" in store.run(run["id"])["reason"]


def test_a_start_that_fails_is_tried_again_for_an_hour(store, hub):
    run = store.add_run(add(store), now())
    hub.answers["POST"] = OSError("down")
    hub.look()
    assert states(store)[0][0] == WAITING
    store.change_run(run["id"], created=now() - timedelta(hours=2))
    store.change_job(run["job_id"], changed=now() - timedelta(hours=3))
    hub.look()
    assert states(store) == [(FAILED, "The hub or the sign-in service isn't answering.")]


def test_a_run_that_does_not_stop_itself_is_stopped(store, hub):
    run = store.add_run(add(store), now())
    hub.look()
    store.change_run(run["id"], state=RUNNING, started=now() - timedelta(hours=13))
    hub.look()
    assert states(store) == [(STOPPED, "It ran for the longest time allowed, 12 hours.")]
    hub.look()
    assert not hub.sessions


def test_stopping_and_the_audit_log(store, hub, caplog):
    run = store.add_run(add(store), now())
    hub.look()
    with caplog.at_level(logging.INFO):
        assert asyncio.run(hub.scheduler.stop(store.run(run["id"]), "fay"))
    assert not hub.sessions and states(store) == [(STOPPED, "Stopped by fay.")]
    assert json.loads(caplog.messages[-1].removeprefix("audit ")) == {
        "event": "job-end", "team": FRAUD.key, "job": "daily", "run": run["id"], "state": "stopped", "user": "fay",
    }  # fmt: skip
    assert not asyncio.run(hub.scheduler.stop(store.run(run["id"]), "fay"))
    assert not store.change_run(run["id"], state=SUCCEEDED)  # a run that ended stays as it was


def test_old_runs_are_forgotten(store):
    job, other = add(store), add(store, "other")
    for _ in range(4):
        store.change_run(store.add_run(job, now())["id"], state=SUCCEEDED)
    going, kept = store.add_run(job, now()), store.add_run(other, now(), state=SKIPPED)
    store.tidy({FRAUD.key: 2})
    left = {run["id"] for run in store.runs(FRAUD.key)}
    assert len(left) == 4 and {going["id"], kept["id"]} < left


def test_the_hub_is_asked_first_whether_it_is_up(store, hub):
    store.add_run(add(store), now())
    hub.answers["GET"] = OSError("starting")
    hub.look()
    assert states(store)[0][0] == WAITING
    del hub.answers["GET"]
    hub.look()
    assert states(store)[0][0] == STARTING
