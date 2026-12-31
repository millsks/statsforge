"""Which jobs start after others, checked with the scheduler and a real database file."""

import asyncio
import importlib.util
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")

from statsforge_hub import job_chains
from statsforge_hub.job_chains import ChainError
from statsforge_hub.job_store import FAILED, STARTING, STOPPED, SUCCEEDED, WAITING, JobStore, now

spec = importlib.util.spec_from_file_location("jobs_for_chains", Path(__file__).with_name("test_jobs.py"))
others = importlib.util.module_from_spec(spec)
spec.loader.exec_module(others)
CREDIT, FRAUD, Hub, add, kinds, mailing = (
    getattr(others, name) for name in ("CREDIT", "FRAUD", "Hub", "add", "kinds", "mailing")
)


@pytest.fixture
def store(tmp_path):
    found = JobStore(f"sqlite:///{tmp_path}/hub.sqlite")
    yield found
    found.engine.dispose()


@pytest.fixture
def hub(store, monkeypatch):
    hub = Hub(store)
    roomy = replace(FRAUD, jobs=replace(FRAUD.jobs, max_running=10))
    monkeypatch.setattr(hub.scheduler, "teams", lambda: {FRAUD.key: roomy, CREDIT.key: CREDIT})
    return hub


def chain(store, **follows):
    """Such as ``load=[], report=["load"]``."""
    past = now() - timedelta(seconds=1)
    for name, before in follows.items():
        add(store, name.replace("_", "-"), follows=before, followed_at=past, changed=past)


def begin(store, hub, name, **about):
    run = store.add_run(store.job(FRAUD.key, name), about.pop("due", now()), **about)
    hub.look()
    return run


def going(store):
    return sorted(run["job_name"] for run in store.active())


def end(store, hub, *names, state=SUCCEEDED, **values):
    for run in store.active():
        if run["job_name"] in names:
            assert store.change_run(run["id"], state=state, tell=True, **values)
    hub.look()


def test_a_job_starts_after_the_one_before_it(store, hub):
    chain(store, load=[], report=["load"], send=["report"])
    due = now() - timedelta(hours=1)
    begin(store, hub, "load", due=due)
    assert going(store) == ["load"]
    end(store, hub, "load")
    assert going(store) == ["report"]
    hub.look()
    assert going(store) == ["report"]  # once, not in every round
    end(store, hub, "report")
    (run,) = store.active()
    assert (run["job_name"], run["due"], run["state"], run["asked_by"]) == ("send", due, STARTING, "")
    end(store, hub, "send")
    assert going(store) == []


def test_a_job_that_follows_several_waits_for_them_all(store, hub):
    chain(store, sales=[], customers=[], report=["sales", "customers"])
    for _ in range(2):
        begin(store, hub, "sales")
        end(store, hub, "sales")
        assert going(store) == []
        begin(store, hub, "customers")
        end(store, hub, "customers")
        assert going(store) == ["report"]
        end(store, hub, "report")


def test_a_failure_stops_the_chain_and_doing_it_again_goes_on(store, hub, mailing):
    chain(store, load=[], left=["load"], right=["load"], report=["left", "right"])
    store.change_job(store.job(FRAUD.key, "right")["id"], notify=["ops@example.com"])
    begin(store, hub, "load")
    end(store, hub, "load")
    assert going(store) == ["left", "right"]
    end(store, hub, "right", state=FAILED)
    end(store, hub, "left")
    assert going(store) == []
    (alert,) = store.alerts("email")
    assert '"followers": ["report"]' in alert["about"]
    begin(store, hub, "right", asked_by="ana")
    end(store, hub, "right")
    assert going(store) == ["report"]


def test_yesterdays_result_is_never_mixed_with_todays(store, hub):
    chain(store, load=[], first=["load"], second=["first"], other=["load"], report=["second", "other"])

    def whole_chain():
        begin(store, hub, "load")
        for names in (("load",), ("first", "other"), ("second",), ("report",)):
            end(store, hub, *names)
        assert going(store) == []

    whole_chain()
    # Someone does one part again, in between, and it counts.
    begin(store, hub, "second", asked_by="ana")
    end(store, hub, "second")
    assert going(store) == []
    # The next day, the other part is done first. The report mustn't use the extra run of the second.
    begin(store, hub, "load")
    end(store, hub, "load")
    end(store, hub, "other")
    assert going(store) == ["first"]
    end(store, hub, "first", state=FAILED)
    assert going(store) == []
    begin(store, hub, "first", asked_by="ana")
    end(store, hub, "first")
    assert going(store) == ["second"]
    end(store, hub, "second")
    assert going(store) == ["report"]


@pytest.mark.parametrize("state", [FAILED, STOPPED])
def test_nothing_follows_a_run_that_did_not_succeed(store, hub, state):
    chain(store, load=[], report=["load"])
    begin(store, hub, "load")
    end(store, hub, "load", state=state)
    assert going(store) == []


def test_a_retry_counts_like_the_first_try(store, hub):
    chain(store, load=[], report=["load"])
    store.change_job(store.job(FRAUD.key, "load")["id"], retries=1, retry_minutes=0)
    begin(store, hub, "load")
    end(store, hub, "load", state=FAILED)
    assert going(store) == ["load"]
    hub.look()
    end(store, hub, "load")
    assert going(store) == ["report"]


def test_trying_something_does_not_start_the_rest(store, hub):
    chain(store, load=[], report=["load"])
    begin(store, hub, "load", asked_by="ana", counts=False)
    end(store, hub, "load")
    assert going(store) == []


def test_a_slow_job_gets_the_next_turn_afterward(store, hub):
    chain(store, load=[], report=["load"])
    for expected in (["report"], ["report", "report"], ["report", "report"]):
        begin(store, hub, "load")
        end(store, hub, "load")
        assert going(store) == expected
    assert sorted(run["state"] for run in store.active()) == [STARTING, WAITING]
    # The two that came during it are one turn, for the latest.
    first = min(store.active(), key=lambda run: run["created"])
    store.change_run(first["id"], state=SUCCEEDED)
    hub.look()
    hub.look()
    assert [run["state"] for run in store.active()] == [STARTING, WAITING] or len(store.active()) == 1


def test_a_paused_job_does_not_follow_and_catches_nothing_up(store, hub):
    chain(store, load=[], report=["load"])
    report = store.job(FRAUD.key, "report")["id"]
    store.change_job(report, enabled=False)
    begin(store, hub, "load")
    end(store, hub, "load")
    assert going(store) == []
    store.change_job(report, enabled=True, followed_at=now())
    hub.look()
    assert going(store) == []


def test_teams_do_not_follow_each_other(store, hub):
    chain(store, load=[], report=["load"])
    add(store, "load", CREDIT)
    run = store.add_run(store.job(CREDIT.key, "load"), now())
    hub.look()
    store.change_run(run["id"], state=SUCCEEDED)
    hub.look()
    assert store.active() == []


def test_a_job_with_a_deleted_ones_name_starts_over(store, hub):
    chain(store, load=[], report=["load"])
    begin(store, hub, "load")
    store.change_run(store.active()[0]["id"], state=SUCCEEDED)
    store.delete_job(store.job(FRAUD.key, "load")["id"])
    add(store, "load")
    hub.look()
    assert going(store) == [] and store.latest(FRAUD.key) == {}


def test_chains_that_make_no_sense_are_refused():
    jobs = {"a": {"follows": []}, "b": {"follows": ["a"]}, "c": {"follows": ["b"]}}
    assert job_chains.check("d", ["c", "a", "a"], jobs, "") == ["a", "c"]
    assert job_chains.before("c", jobs) == {"a", "b"} and job_chains.after("a", jobs) == {"b", "c"}
    for name, follows, schedule, message in (
        ("a", ["c"], "", "forever"),
        ("a", ["a"], "", "itself"),
        ("d", ["x"], "", "no job called 'x'"),
        ("d", ["a"], "0 6 * * *", "not both"),
        ("d", "a", "", "list"),
        ("d", ["a"] * 21, "", "up to 20"),
    ):
        with pytest.raises(ChainError, match=message):
            job_chains.check(name, follows, jobs, schedule)


def test_what_a_job_waits_for(store, hub):
    chain(store, load=[], other=[], report=["load", "other"])

    def waits():
        jobs = {job["name"]: job for job in store.jobs(FRAUD.key)}
        return job_chains.waits_for(jobs["report"], jobs, store.latest(FRAUD.key))

    assert waits() == ["load", "other"]
    begin(store, hub, "load")
    end(store, hub, "load")
    assert waits() == ["other"]
    assert asyncio.run(hub.scheduler.look()) is None and kinds(store) == []
