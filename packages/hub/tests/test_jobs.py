"""The scheduler, the accounts that jobs run as, and what the hub keeps about them."""

import asyncio
import base64
import contextlib
import email
import email.policy
import json
import logging
import re
import ssl
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")

import jwt
import sqlalchemy
from cryptography.hazmat.primitives.asymmetric import rsa
from statsforge import devmail
from statsforge_hub import audit, certificates, job_alerts, jobs, logs
from statsforge_hub.claims import EntitlementRules
from statsforge_hub.job_access import JobAccessRefused, JobSignIn, account_name, account_team, groups_for
from statsforge_hub.job_alerts import Mailer, Poster
from statsforge_hub.job_store import FAILED, RUNNING, SKIPPED, STARTING, STOPPED, SUCCEEDED, WAITING, JobStore, now
from statsforge_hub.jobs import JobError, Scheduler, check_schedule, latest_and_next, next_time
from statsforge_hub.settings import Channel, Email, JobAccount, SettingsError, Team, check_notify
from tornado.testing import bind_unused_port

FRAUD = Team("retail", "fraud", "Fraud", 5, 1, "1G", jobs=JobAccount("fraud-jobs"))
CREDIT = Team("retail", "credit", "Credit", 5, 1, "1G", jobs=JobAccount("credit-jobs", max_running=1))
SETTINGS = SimpleNamespace(
    organizations={"retail": SimpleNamespace(teams={"fraud": FRAUD, "credit": CREDIT})},
    email=None,
    channels={},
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
    found = JobStore(f"sqlite:///{tmp_path}/hub.sqlite")
    yield found
    found.engine.dispose()


def add(store, name="daily", team=FRAUD, **values):
    # Never due while a test runs, whatever the time is.
    usual = {
        "file": "a.py", "code": b"print(1)", "code_hash": "h", "pack": "science",
        "schedule": f"0 {(now().hour + 12) % 24} * * *",
        "time_zone": "UTC", "parameters": {"n": 1}, "enabled": True, "author": "ana", "changed": now(),
        "covers": [], "approved_by": "", "approved_for": [], "next_at": None,
        "retries": 0, "retry_minutes": 5, "late_after": 0, "notify": [],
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
    assert hub.scheduler.expected(account, f"run-{run['id']}") == (FRAUD.key, "science", run["id"], "", False, "job")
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
    assert states(store) == [(STOPPED, "It was changed before this run could start.")]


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


def test_stopping_and_the_audit_log(store, hub, capsys, monkeypatch):
    monkeypatch.setattr(logs, "_format", "json")
    run = store.add_run(add(store), now())
    hub.look()
    assert asyncio.run(hub.scheduler.stop(store.run(run["id"]), "fay"))
    assert not hub.sessions and states(store) == [(STOPPED, "Stopped by fay.")]
    record = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert record["event_name"] == "statsforge.job.end" and record["trace_id"] == audit.trace_of_run(run["id"])
    about = {"user.name": "fay", "statsforge.team": FRAUD.key, "statsforge.target.name": "daily"}
    assert (about | {"statsforge.run": run["id"], "statsforge.state": "stopped"}).items() <= record[
        "attributes"
    ].items()
    assert not asyncio.run(hub.scheduler.stop(store.run(run["id"]), "fay"))
    assert not store.change_run(run["id"], state=SUCCEEDED)  # a run that ended stays as it was


def test_old_runs_are_forgotten(store):
    job, other = add(store), add(store, "other")
    for _ in range(4):
        done = store.add_run(job, now())
        store.change_run(done["id"], state=SUCCEEDED)
        store.handle(done)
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


# --- Trying again, and telling people


EMAIL = Email("127.0.0.1", 25, "statsforge@example.com", ("example.com",), "none")


CHANNELS = {
    "ops-teams": Channel("ops-teams", "teams"),
    "ops-slack": Channel("ops-slack", "slack"),
    "credit-only": Channel("credit-only", "slack", teams=("retail/credit",)),
    "pager": Channel(
        "pager",
        "api",
        url="http://127.0.0.1:1/x",
        headers={"X-Token": "{secret}"},
        body={"key": "{team}/{job}", "severity": 3, "tags": ["{event}"], "summary": "{title}", "odd": "{nothing} {}"},
        body_works={"key": "{team}/{job}", "resolve": True},
    ),
}


@pytest.fixture
def mailing(monkeypatch):
    monkeypatch.setattr(SETTINGS, "email", EMAIL, raising=False)


def fail(store, hub, run, reason="The program ended with code 1.", **values):
    store.change_run(run["id"], state=FAILED, reason=reason, **{"tell": True, **values})
    hub.look()


def newest(store):
    return store.run(store.runs(FRAUD.key)[0]["id"])


def kinds(store):
    return [(alert["kind"], json.loads(alert["recipients"])) for alert in store.alerts("email")]


def test_a_failure_is_tried_again_after_a_while(store, hub, mailing):
    due = now().replace(microsecond=0) - timedelta(seconds=30)
    job = add(store, retries=2, retry_minutes=10, notify=["ops@example.com"], next_at=due)
    hub.look()
    first = newest(store)
    fail(store, hub, first)
    second = newest(store)
    assert (second["attempt"], second["retry_of"], second["state"], second["due"]) == (2, first["id"], WAITING, due)
    assert second["code"] == b"print(1)" and "will be tried again" in second["reason"]
    assert store.later_attempt(first["id"]) == second["id"] and store.run(first["id"])["code"] is None
    hub.look()
    assert store.run(second["id"])["state"] == WAITING  # not before ten minutes have passed
    for number in (2, 3):
        store.change_run(newest(store)["id"], not_before=now() - timedelta(seconds=1))
        hub.look()
        assert (newest(store)["state"], newest(store)["attempt"]) == (STARTING, number)
        assert kinds(store) == []
        fail(store, hub, newest(store))
    # That was the last one, so people hear about it.
    assert len(store.runs(FRAUD.key)) == 3 and kinds(store) == [("failed", ["ops@example.com"])]
    assert json.loads(store.alerts("email")[0]["about"])["attempt"] == 3
    assert store.job(FRAUD.key, "daily")["told_failed"] and job["told_failed"] is None


@pytest.mark.parametrize("change", ["final", "changed", "paused", "deleted", "stopped"])
def test_some_failures_are_not_tried_again(store, hub, mailing, change):
    job = add(store, retries=5, notify=["ops@example.com"])
    run = store.add_run(job, now())
    hub.look()
    if change == "changed":
        store.change_job(job["id"], changed=now())
    elif change == "paused":
        store.change_job(job["id"], enabled=False)
    elif change == "deleted":
        store.delete_job(job["id"])
    elif change == "stopped":
        asyncio.run(hub.scheduler.stop(store.run(run["id"]), "ana"))
    fail(store, hub, run, final=change == "final")
    assert len(store.runs(FRAUD.key)) == 1
    # Someone who stopped or deleted it knows already.
    assert kinds(store) == ([] if change in ("deleted", "stopped") else [("failed", ["ops@example.com"])])


def test_a_job_that_keeps_failing_sends_one_email_a_day(store, hub, mailing):
    job = add(store, notify=["ops@example.com"])

    def once(state, **values):
        run = store.add_run(store.job(FRAUD.key, "daily"), now(), **values)
        hub.look()
        store.change_run(run["id"], state=state, reason="x", tell=True)
        hub.look()

    once(FAILED)
    once(FAILED)
    assert len(kinds(store)) == 1
    store.change_job(job["id"], told_failed=now() - timedelta(days=1, minutes=1))
    once(FAILED)
    assert [kind for kind, _ in kinds(store)] == ["failed", "failed"]
    once(SUCCEEDED)
    once(SUCCEEDED)
    assert [kind for kind, _ in kinds(store)] == ["failed", "failed", "works"]
    once(FAILED, asked_by="ana")  # she is watching it
    once(FAILED)
    assert [kind for kind, _ in kinds(store)] == ["failed", "failed", "works", "failed"]


def test_a_late_job_is_mentioned_once(store, hub, mailing):
    due = now() - timedelta(minutes=62)
    schedule = f"{due.minute} {due.hour} * * *"  # or the usual one would come due again for an hour of each day
    add(store, late_after=60, notify=["ops@example.com"], next_at=due, schedule=schedule)
    hub.look()
    hub.look()
    assert [kind for kind, _ in kinds(store)] == ["late"]
    assert "hasn't started" in json.loads(store.alerts("email")[0]["about"])["state"]
    run = newest(store)
    assert run["state"] == STARTING  # it goes on all the same
    assert store.run(run["id"])["late_at"] is None
    asked = store.add_run(add(store, "other", late_after=1), now() - timedelta(hours=1), asked_by="ana")
    assert asked["late_at"] is None


def test_nobody_to_tell(store, hub, monkeypatch):
    monkeypatch.setattr(SETTINGS, "email", None, raising=False)
    fail(store, hub, store.add_run(add(store, notify=["ops@example.com"]), now()))
    assert kinds(store) == [] and not store.job(FRAUD.key, "daily")["told_failed"]


def test_tables_from_an_earlier_version_get_the_new_columns(tmp_path):
    url = f"sqlite:///{tmp_path}/old.sqlite"
    old = JobStore(url)
    add(old)
    with old.engine.begin() as connection:
        for column in ("retries", "notify", "late_after"):
            connection.execute(sqlalchemy.text(f"ALTER TABLE statsforge_jobs DROP COLUMN {column}"))
        connection.execute(sqlalchemy.text("ALTER TABLE statsforge_job_runs DROP COLUMN handled"))
        connection.execute(sqlalchemy.text("DROP TABLE statsforge_job_alerts"))
    newer = JobStore(url)
    job = newer.job(FRAUD.key, "daily")
    assert (job["retries"], job["notify"], job["late_after"], job["name"]) == (0, frozenset(), 0, "daily")
    again = JobStore(url)  # nothing left to do
    for one in (old, newer, again):
        one.engine.dispose()


# --- Email


@contextlib.contextmanager
def mail_server(folder, **options):
    """Runs beside the test, because smtplib waits for answers."""
    loop, port, ready = asyncio.new_event_loop(), [], threading.Event()

    def serve():
        asyncio.set_event_loop(loop)

        async def begin():
            socket, number = bind_unused_port()
            devmail.MailServer(folder, **options).add_socket(socket)
            port.append(number)
            ready.set()

        loop.run_until_complete(begin())
        loop.run_forever()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    assert ready.wait(10)
    try:
        yield port[0]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(10)


def an_alert(store, hub, *recipients, **values):
    job = {"notify": recipients or ["ops@example.com"], "time_zone": CHICAGO, **values}
    run = store.add_run(add(store, **job), at("2026-12-30T23:00"))
    fail(store, hub, run)


def send(store, email, password="", log=None):
    mailer = Mailer(email, store, lambda: password, "https://statsforge.example.com", log or logging.getLogger("mail"))
    asyncio.run(mailer.send())
    return mailer


def test_what_the_email_says(store, hub, mailing, tmp_path):
    an_alert(store, hub, "b@example.com", "a@example.com")
    with mail_server(tmp_path / "mail") as port:
        send(store, replace(EMAIL, port=port))
        send(store, replace(EMAIL, port=port))
    (file,) = (tmp_path / "mail").iterdir()
    message = email.message_from_bytes(file.read_bytes(), policy=email.policy.default)
    assert message["Subject"] == "[Statsforge] daily failed (Fraud)"
    assert message["To"] == "a@example.com, b@example.com" and message["From"] == "statsforge@example.com"
    text = message.get_content()
    assert "Due: Wednesday, December 30, 2026 at 17:00 CST" in text and "Why: The program ended with code 1." in text
    assert "https://statsforge.example.com" in text and f'jobs.log("{store.runs(FRAUD.key)[0]["id"]}")' in text
    assert store.alerts("email") == []


def test_an_encrypted_mail_server_with_a_password(store, hub, mailing, tmp_path):
    folder = tmp_path / "tls"
    certificates.make(folder)
    pair = certificates.Authority(folder, certificates.APPLICATION).issue("mail", ["127.0.0.1", "localhost"])
    for name, content in zip(("mail.crt", "mail.key"), pair, strict=True):
        (folder / name).write_bytes(content)
    tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    tls.load_cert_chain(folder / "mail.crt", folder / "mail.key")
    an_alert(store, hub)
    sign_in = base64.b64encode(b"\0statsforge\0right").decode()
    with mail_server(tmp_path / "mail", tls=tls, sign_in=sign_in) as port:
        ours = replace(EMAIL, port=port, security="starttls", username="statsforge", server="localhost")
        # An authority that nobody knows, and then a wrong password. The email waits.
        assert send(store, ours, "right")._down
        ours = replace(ours, ca_file=str(folder / "application-ca.crt"))
        assert send(store, ours, "wrong")._down
        assert len(store.alerts("email")) == 1 and not (tmp_path / "mail").exists()
        assert not send(store, ours, "right")._down
    assert store.alerts("email") == [] and len(list((tmp_path / "mail").iterdir())) == 1
    # A server that can't encrypt gets nothing.
    an_alert(store, hub, name="other")
    with mail_server(tmp_path / "plain") as port:
        assert send(store, replace(EMAIL, port=port, security="starttls"))._down
    assert not (tmp_path / "plain").exists()


def test_a_refused_email_does_not_hold_up_the_others(store, hub, mailing, tmp_path, caplog):
    for name, to in (("one", "gone@example.com"), ("two", "full@example.com"), ("three", "ops@example.com")):
        an_alert(store, hub, to, name=name)
    refuse = {"gone@example.com": "550 nobody here"}
    with mail_server(tmp_path / "mail", refuse=refuse) as port:
        send(store, replace(EMAIL, port=port))
        assert len(list((tmp_path / "mail").iterdir())) == 2 and store.alerts("email") == []
        assert "gone@example.com" in caplog.text
        refuse["full@example.com"] = "451 try later"
        an_alert(store, hub, "full@example.com", name="four")
        send(store, replace(EMAIL, port=port))
        assert len(store.alerts("email")) == 1


def test_an_old_email_is_given_up(store, hub, mailing, monkeypatch):
    an_alert(store, hub)
    assert send(store, replace(EMAIL, port=1))._down and len(store.alerts("email")) == 1
    monkeypatch.setattr(job_alerts, "GIVE_UP", timedelta(0))
    send(store, replace(EMAIL, port=1))
    assert store.alerts("email") == []


@pytest.mark.parametrize(
    ("address", "allowed"),
    [
        ("ops@example.com", True),
        ("Ops.Team+x@EXAMPLE.com", True),
        ("ops@evil.example.com", False),
        ("ops@example.com.evil.org", False),
        ("ops@example.com\nBcc: x@evil.org", False),
        ("x@evil.org, ops@example.com", False),
        ("ops", False),
    ],
)
def test_email_goes_only_to_our_own_addresses(address, allowed):
    assert EMAIL.allows(address) is allowed


# --- Teams, Slack and other services


class Service:
    """Whatever is at the other end. ``answers`` are the first statuses it gives."""

    def __init__(self, *answers):
        self.got, self.answers, service = [], list(answers), self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                status = service.answers.pop(0) if service.answers else 202
                if status < 300:
                    service.got.append((dict(self.headers), body))
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/elsewhere")
                self.end_headers()

            do_GET = do_POST

            def log_message(self, *arguments):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/hook"


def tell(store, name, service, secret=None):
    channel = CHANNELS[name]
    if channel.kind == "api":
        channel = replace(channel, url=service.url)
    log, address = logging.getLogger("post"), "https://statsforge.example.com"
    poster = Poster(channel, store, lambda: secret or service.url, address, log)
    asyncio.run(poster.send())
    return poster


@pytest.fixture
def posting(monkeypatch):
    monkeypatch.setattr(SETTINGS, "channels", CHANNELS)
    monkeypatch.setattr(job_alerts.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def test_each_way_of_telling_people_gets_its_own_copy(store, hub, mailing, posting):
    # A channel that is gone, or that belongs to another team, is left out.
    an_alert(store, hub, "ops@example.com", "ops-teams", "ops-slack", "gone", "credit-only")
    assert [len(store.alerts(name)) for name in ("email", "ops-teams", "ops-slack", "gone", "credit-only")] == [
        *(1, 1, 1),
        *(0, 0),
    ]
    assert json.loads(store.alerts("email")[0]["recipients"]) == ["ops@example.com"]
    service = Service()
    tell(store, "ops-slack", service)
    assert not store.alerts("ops-slack") and store.alerts("ops-teams") and store.alerts("email")


def test_what_teams_and_slack_get(store, hub, posting):
    an_alert(store, hub, "ops-teams", "ops-slack")
    service, run_id = Service(), store.runs(FRAUD.key)[0]["id"]
    tell(store, "ops-teams", service)
    tell(store, "ops-slack", service)
    (_, teams), (_, slack) = service.got
    (attachment,) = teams["attachments"]
    assert teams["type"] == "message" and attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
    title, facts, _, command, _ = attachment["content"]["body"]
    assert title["text"] == "The job daily of Fraud failed" and command["text"] == f'jobs.log("{run_id}")'
    assert {"title": "Why", "value": "The program ended with code 1."} in facts["facts"]
    assert slack["text"] == "The job daily of Fraud failed" and slack["blocks"][0]["type"] == "header"
    assert "Due: Wednesday, December 30, 2026 at 17:00 CST" in slack["blocks"][1]["text"]["text"]


def test_a_name_cannot_do_anything_in_slack():
    alert = {"kind": "test", "about": json.dumps({"title": "<!channel> & co", "asked_by": "ana"})}
    message = job_alerts.for_slack(job_alerts.describe(alert, ""))
    assert "&lt;!channel&gt; &amp; co" in message["text"]
    assert all(block["text"]["type"] == "plain_text" for block in message["blocks"])


def test_a_service_gets_the_body_from_the_settings(store, hub, posting):
    job = add(store, notify=["pager"])
    fail(store, hub, store.add_run(job, now()), reason="{secret}")
    service = Service()
    tell(store, "pager", service, "s3cret")
    ((headers, body),) = service.got
    assert headers["X-Token"] == "s3cret" and "s3cret" not in json.dumps(body)
    assert body == {
        **{"key": "retail/fraud/daily", "severity": 3, "tags": ["failed"], "odd": "{nothing} {}"},
        "summary": "The job daily of Fraud failed",
    }
    done = store.add_run(store.job(FRAUD.key, "daily"), now())
    hub.look()
    store.change_run(done["id"], state=SUCCEEDED)
    hub.look()
    tell(store, "pager", service, "s3cret")
    assert service.got[1][1] == {"key": "retail/fraud/daily", "resolve": True}


def test_a_service_without_a_body_gets_everything():
    alert = {"kind": "test", "team": "a/b", "job_name": "", "run_id": ""}
    alert["about"] = json.dumps({"title": "B", "asked_by": "ana"})
    plain = Channel("x", "api", url="https://example.com/x")
    wanted = job_alerts.request(plain, alert, "", "")
    assert set(json.loads(wanted.data)) == {"event", "title", "team", "job", "run", "due", "reason", "text"}
    with pytest.raises(ValueError, match="https"):
        job_alerts.request(Channel("x", "slack"), alert, "", "http://hooks.example.com/x")


def test_a_channel_that_is_down_waits_and_one_that_refuses_does_not(store, hub, posting, caplog):
    for name in ("one", "two"):
        an_alert(store, hub, "ops-slack", name=name)
    # Down, a wrong address, too many at once, and a move to somewhere else, which might not be trusted.
    for status in (503, 404, 429, 302):
        service = Service(status)
        assert tell(store, "ops-slack", service)._down and not service.got
        assert len(store.alerts("ops-slack")) == 2
    service = Service(400)
    tell(store, "ops-slack", service)
    assert store.alerts("ops-slack") == [] and len(service.got) == 1 and "it answered 400" in caplog.text
    assert "/hook" not in caplog.text  # the address is a secret


def test_who_may_use_which_channel():
    def problem(*given, team="retail/fraud", email=EMAIL):
        try:
            return check_notify(list(given), team, email, CHANNELS)
        except SettingsError as error:
            return str(error)

    assert problem("Ops@example.com", "pager") == ("ops@example.com", "pager")
    assert "no channel called 'credit-only'. This team can use ops-slack, ops-teams, pager" in problem("credit-only")
    assert problem("credit-only", team="retail/credit") == ("credit-only",)
    assert "can't send email yet" in problem("ops@example.com", email=None)
    assert "can't get email from here" in problem("ops@example.org")
    assert "up to 10" in problem(*["pager"] * 11)
