"""Forms: who may run one, when it runs, and who gets to see the result."""

import asyncio
import gzip
import logging
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")

import sqlalchemy
from statsforge_hub.apps import Apps
from statsforge_hub.forms import MOST_FILES, RESULTS, Forms, Results, check_form
from statsforge_hub.job_access import account_name
from statsforge_hub.job_releases import read_manifest
from statsforge_hub.job_store import FAILED, FORM, RUNNING, STARTING, STOPPED, SUCCEEDED, WAITING, JobStore, now
from statsforge_hub.jobs import JobError, Scheduler
from statsforge_hub.launch import resolve_job
from statsforge_hub.pages import PageRefused, Reader
from statsforge_hub.questions import check_questions
from statsforge_hub.settings import FormLimits, JobAccount, Pack, SettingsError, Team, _served

LIBRARY = {"warehouse": {"kind": "postgres", "schema": "fraud"}}
TEAM = "retail/fraud"
ASK = {"region": {"type": "choice", "options": ["North", "South"]}, "since": {"type": "date", "default": "today"}}
PAGE = gzip.compress(b"<h1>North</h1>")


class Hub:
    """JupyterHub's part, with one team."""

    def __init__(self, url, **limits):
        account = JobAccount("fraud-jobs", max_running=1, forms=FormLimits(**limits))
        self.team = Team("retail", "fraud", "Fraud", 5, 1, "4G", LIBRARY, jobs=account)
        self.settings = SimpleNamespace(
            organizations={"retail": SimpleNamespace(teams={"fraud": self.team}, packs=["science"])},
            packs={"science": Pack("science", "Science", "1", "science")},
            team=lambda key: self.team if key == TEAM else None,
            rules=[SimpleNamespace(schema="fraud", claims={"pii"})],
        )
        self.groups, self.sessions, self.store = {TEAM, f"{TEAM}:member"}, {}, JobStore(url)
        authenticator = SimpleNamespace(log=logging.getLogger("forms"), job_groups=self.job_groups)
        self.scheduler = Scheduler(self.settings, self.store, self, authenticator, "http://hub", "t")
        self.scheduler._ask, self.scheduler.look_now = self.ask, lambda: None
        self.scheduler.apps = Apps(self.scheduler, b"secret")
        self.forms = self.scheduler.forms = Forms(self.scheduler, Results(url))

    def __getitem__(self, name):
        return SimpleNamespace(name=name, orm_spawners=self.sessions, spawners=self.sessions)

    async def job_groups(self, team):
        return self.groups

    async def ask(self, method, path, body=None, ignore=(), timeout=0):
        if found := re.search(r"/servers/(.+)", path):
            if method == "POST":
                assert self.scheduler.expected(account_name(self.team), found[1])[-1] in ("form", "job")
                self.sessions[found[1]] = SimpleNamespace(ready=True, pending=None)
            else:
                self.sessions.pop(found[1], None)

    def look(self):
        asyncio.run(self.scheduler.look())

    def form(self, name="sales", **values):
        usual = {
            "file": "sales.py", "code": b"x", "code_hash": "h", "pack": "science", "schedule": "", "time_zone": "UTC",
            "parameters": {"library": "fraud"}, "enabled": True, "author": "ana", "changed": now() - timedelta(hours=9),
            "covers": [], "approved_by": "", "approved_for": [], "kind": FORM, "title": name, "shared": False,
            "ask": check_questions(ASK), "notify": [], "follows": [],
        }  # fmt: skip
        return self.store.add_job(name=name, team=TEAM, **usual | values)

    def run(self, form, person="fay", **values):
        return asyncio.run(self.forms.run(form, person, {"region": "North"} | values))

    def states(self):
        return {run["asked_by"]: run["state"] for run in self.store.active()}


@pytest.fixture
def url(tmp_path):
    return f"sqlite:///{tmp_path}/hub.sqlite"


@pytest.fixture
def hub(url):
    found = Hub(url)
    yield found
    found.store.engine.dispose()
    found.forms.results.engine.dispose()


def opens(hub, form, *groups):
    return asyncio.run(hub.forms.may_open(form, Reader(frozenset(groups))))


def test_a_form_opens_like_an_app_of_its_team(hub):
    form = hub.form()
    assert opens(hub, form, TEAM) and not opens(hub, form, f"{TEAM}:viewer")
    assert opens(hub, form | {"shared": True}, f"{TEAM}:viewer")
    for others in ((), ("retail/credit",), ("retail/credit:viewer",)):
        assert not opens(hub, form | {"shared": True}, *others), others
    assert not opens(hub, form | {"enabled": False}, TEAM)
    hub.groups |= {"claim:pii"}
    hub.scheduler.apps._accounts.clear()
    assert not opens(hub, form, TEAM) and opens(hub, form, TEAM, "claim:pii")


def test_choices_come_on_top_of_what_the_author_fixed(hub):
    form = hub.form()
    run = hub.run(form, since="2026-12-01")
    assert run["parameters"] == {"library": "fraud", "region": "North", "since": "2026-12-01"}
    assert hub.store.job(TEAM, "sales")["parameters"] == {"library": "fraud"}
    assert hub.forms.for_run(run) == {"reader": "fay", "dates": ["since"]}
    assert [one["name"] for one in hub.store.job(TEAM, "sales")["ask"]] == ["region", "since"]


def test_several_people_run_it_at_once_and_the_rest_wait_in_turn(hub):
    form = hub.form()
    job = hub.form("daily", kind="job")
    hub.store.add_run(job, now(), asked_by="ana")
    runs = {person: hub.run(form, person) for person in ("fay", "ben", "vic", "pat")}
    hub.look()
    assert hub.states() == {"ana": STARTING, "fay": STARTING, "ben": STARTING, "vic": WAITING, "pat": WAITING}
    started = {name for name in hub.sessions if name.startswith("form-")}
    assert started == {f"form-{runs[one]['id']}" for one in ("fay", "ben")}
    assert [hub.forms.waits_behind(runs[one]) for one in ("fay", "vic", "pat")] == [0, 0, 1]
    hub.store.change_run(runs["fay"]["id"], state=SUCCEEDED)
    hub.look()
    assert hub.states()["vic"] == STARTING and hub.states()["pat"] == WAITING


def test_one_person_has_one_report_of_a_team_at_a_time(hub):
    form, other = hub.form(), hub.form("other")
    hub.run(form)
    for one in (form, other):
        with pytest.raises(JobError, match="already have a report of Fraud"):
            hub.run(one)
    hub.run(other, "ben")


def test_a_form_that_sees_more_than_its_author_waits_for_approval(hub):
    form = hub.form()
    hub.groups |= {"claim:secret"}
    with pytest.raises(JobError, match="still has to approve"):
        hub.run(form)
    hub.run(form | {"approved_for": frozenset({"secret"})})


def test_a_new_version_doesnt_run_with_choices_for_the_old_one(hub):
    form = hub.form()
    run = hub.run(form)
    hub.store.change_job(form["id"], changed=now() + timedelta(seconds=1), release_id="r2")
    hub.look()
    ended = hub.store.run(run["id"])
    assert ended["state"] == STOPPED and "changed before" in ended["reason"]


def test_a_report_that_takes_too_long_is_stopped_and_nothing_tries_again(hub):
    form = hub.form()
    run = hub.run(form)
    hub.look()
    hub.store.change_run(run["id"], state=RUNNING, started=now() - timedelta(minutes=21))
    hub.look()
    assert hub.store.run(run["id"])["reason"] == "It ran for the longest time allowed, 15 minutes."
    hub.look()
    assert not hub.store.active() and not hub.sessions and hub.store.run(run["id"])["handled"]


# --- Results


def answered(hub, form, person="fay", claims=()):
    hub.store.change_run((run := hub.store.add_run(form, now(), asked_by=person))["id"], claims=set(claims))
    run = hub.store.run(run["id"])
    hub.forms.results.answer(run, hub.forms.claims_of(run), "Sales", PAGE)
    return run


def test_a_result_belongs_to_whoever_asked(hub):
    form = hub.form()
    run = answered(hub, form, claims=["pii", "other"])
    results = hub.forms.results
    about = results.about(run["id"])
    assert (about["person"], about["title"], about["claims"]) == ("fay", "Sales", {"pii"})
    assert about["choices"] == {"library": "fraud"} and results.page(run["id"]) == PAGE
    assert [one["run"] for one in results.of(form, "fay")] == [run["id"]] and results.of(form, "ana") == []
    results.answer(run, frozenset(), "Sales again", PAGE)
    assert results.about(run["id"])["title"] == "Sales again"


def test_files_to_download(hub):
    run, results = answered(hub, hub.form()), hub.forms.results
    results.add_file(run, "sales (North).xlsx", b"one")
    results.add_file(run, "sales (North).xlsx", b"two")
    assert results.file(run["id"], "sales (North).xlsx") == b"two"
    assert results.about(run["id"])["files"] == [{"name": "sales (North).xlsx", "size": 3}]
    for wrong in ("../a.xlsx", "a/b.csv", ".bashrc", "a", "a\n.csv", "", 'a".csv', "x" * 120 + ".csv"):
        with pytest.raises(PageRefused, match="can't be downloaded"):
            results.add_file(run, wrong, b"x")
    for number in range(MOST_FILES - 1):
        results.add_file(run, f"{number}.csv", b"x")
    with pytest.raises(PageRefused, match="10 files at most"):
        results.add_file(run, "more.csv", b"x")
    other = hub.store.add_run(hub.store.job(TEAM, "sales"), now(), asked_by="ben")
    with pytest.raises(PageRefused, match="nothing to show yet"):
        results.add_file(other, "a.csv", b"x")


def test_results_go_away_after_some_days_and_with_their_form(hub):
    form, other = hub.form(), hub.form("other")
    old, new, gone = answered(hub, form), answered(hub, form), answered(hub, other)
    results = hub.forms.results
    results.add_file(old, "a.csv", b"x")
    with results.engine.begin() as connection:
        past = now() - timedelta(days=8)
        connection.execute(sqlalchemy.update(RESULTS).where(RESULTS.c.run == old["id"]).values(created=past))
    hub.store.delete_job(other["id"])
    hub.forms.forget_old()
    assert results.about(old["id"]) is None and results.file(old["id"], "a.csv") is None
    assert results.about(gone["id"]) is None and results.about(new["id"])
    for _ in range(25):
        answered(hub, form)
    answered(hub, form, "ben")
    hub.forms.forget_old()
    with results.engine.connect() as connection:
        people = list(connection.execute(sqlalchemy.select(RESULTS.c.person)).scalars())
    assert people.count("fay") == 20 and people.count("ben") == 1


# --- What may be published


def test_a_form_only_reads_and_has_limits_of_its_own(url):
    hub = Hub(url, mem_limit="512M", cpu_limit=0.5)
    found = resolve_job(hub.settings, account_name(hub.team), hub.groups, TEAM, "science", "a1", kind=FORM)
    assert not found.can_write and found.limits["mem_limit"] == "512M" == found.limits["mem_request"]


def test_what_can_be_published(url):
    hub = Hub(url)
    asked = {"pack": "science", "ask": ASK, "parameters": {"library": "fraud"}, "time_zone": "America/Chicago"}
    found = check_form("sales-by-region", asked, hub.team, hub.settings)
    assert (found["title"], found["kind"], found["time_zone"]) == ("Sales by region", FORM, "America/Chicago")
    for more, message in (
        ({"ask": {"library": {"type": "text"}}}, "both a parameter"),
        ({"time_zone": "Mars"}, "time zone"),
        ({"time_zone": 5}, "time zone"),
        ({"pack": "other"}, "no pack"),
        ({"ask": []}, None),
        ({"ask": ["region"]}, "ask is a table"),
    ):
        if message is None:
            assert check_form("sales", asked | more, hub.team, hub.settings)["ask"] == []
            continue
        with pytest.raises(JobError, match=message):
            check_form("sales", asked | more, hub.team, hub.settings)
    with pytest.raises(JobError, match="administrator"):
        check_form("sales", asked, Hub(url, max_running=0).team, hub.settings)


def test_settings():
    assert _served("forms", {"keep_days": 1, "max_minutes": 2.5}, FormLimits) == FormLimits(
        keep_days=1, max_minutes=2.5
    )
    for wrong, message in (
        ({"idle_minutes": 3}, "use only"),
        ({"keep_days": 0}, "positive"),
        ({"max_running": -1}, "0 turns"),
    ):
        with pytest.raises(SettingsError, match=message):
            _served("forms", wrong, FormLimits)


def test_a_release_brings_forms():
    text = 'name = "reports"\n[forms.sales]\nfile = "sales.py"\n'
    text += '[forms.sales.ask.region]\ntype = "choice"\noptions = ["N"]\n'
    found = read_manifest({"statsforge-jobs.toml": text.encode()}, "prod")[1]["sales"]
    assert found["kind"] == FORM and found["ask"] == {"region": {"type": "choice", "options": ["N"]}}
    for more, message in {
        '[apps.sales]\nfile = "a.py"': "can only be one of",
        "[environments.prod.forms.other]\nshare = true": "isn't a form",
        '[forms.b]\nfile = "a.py"\nalways_on = true': "unknown setting always_on",
    }.items():
        with pytest.raises(JobError, match=message):
            read_manifest({"statsforge-jobs.toml": f"{text}{more}".encode()}, "prod")


def test_failures_say_nothing_that_the_program_wrote():
    from statsforge_hub.forms_api import BROKEN, NOTHING, _Result

    def state(**run):
        return _Result.state(SimpleNamespace(), {"reason": "It printed a secret"} | run, None)["said"]

    assert state(state=FAILED) == BROKEN and state(state=SUCCEEDED) == NOTHING
