"""What sessions ask the hub about scheduled jobs. People's sessions manage them, and a job's session reports back.

The caller is known by the session's own token, which says who and which team. Nothing in a request is trusted for that.
"""

import base64
import binascii
import hashlib
import json
import signal

from jupyterhub.apihandlers.base import APIHandler
from tornado import web

from . import audit, job_chains
from .job_access import JobAccessRefused, is_account
from .job_alerts import TEST
from .job_options import check, check_code
from .job_store import ACTIVE, APP, FAILED, FORM, JOB, RUNNING, STARTING, STOPPED, SUCCEEDED, now
from .jobs import (
    SERVER,
    JobError,
    claims_in,
    longest,
    may_see,
    next_time,
    only_reads,
    run_behind,
    waits_for_approval,
)
from .launch import has_write_role
from .settings import SettingsError, check_notify

SCOPE = "access:servers!server="
HIDDEN = "This run could see data that is hidden from you, so its log and output are too."
MOST_LOG, MOST_OUTPUT, MOST_PACKAGES = 1 << 20, 20 << 20, 5 << 20


class _Handler(APIHandler):
    traced = True
    kind = JOB
    asked_team = why_refused = ""
    readers = "Readers can look, but not change anything."

    def initialize(self, scheduler):
        self.scheduler, self.store = scheduler, scheduler.store

    async def prepare(self):
        audit.begin(self.request.headers.get("traceparent"))
        await super().prepare()

    def write_error(self, status_code, **about):
        error = about.get("exc_info", (None, None))[1]
        self.why_refused = getattr(error, "log_message", "") or ""
        super().write_error(status_code, **about)

    def session(self):
        """The person or account behind the request, the name of their session, and its team."""
        user = self.current_user
        scopes = [scope.removeprefix(SCOPE) for scope in self.expanded_scopes if scope.startswith(SCOPE)]
        if user is None:  # including someone whose saved sign-in the identity provider no longer accepts
            raise web.HTTPError(403, "Your sign-in has ended. Sign in to Statsforge again in the browser, then retry.")
        if getattr(user, "kind", "user") != "user" or len(scopes) != 1:
            raise web.HTTPError(403, "Only a Statsforge session can use jobs.")
        owner, _, name = scopes[0].partition("/")
        spawner = user.spawners[name] if owner == user.name and name in user.orm_spawners else None
        if spawner is None or not (spawner.ready or spawner.pending in ("spawn", "check")):
            raise web.HTTPError(403, "This session isn't running.")
        team = self.asked_team = (spawner.user_options or {}).get("team", "")
        return user, name, team

    def member(self, write: bool = True):
        """The person or job behind the request, the team, and the run if it is a job."""
        user, server, key = self.session()
        groups, team = {group.name for group in user.groups}, self.scheduler.settings.team(key)
        if team is None or key not in groups:
            raise web.HTTPError(403, "You no longer have access to this team.")
        if write and not has_write_role(key, groups):
            raise web.HTTPError(403, self.readers)
        run = self.store.run(server.removeprefix(SERVER)) if is_account(user.name) else None
        if is_account(user.name) and (run is None or run["team"] != key):
            if only_reads(server):
                raise web.HTTPError(403, "A live app or a form can only read data.")
            raise web.HTTPError(403, "This session has no job to run.")
        return user, team, run, groups

    def person(self, write: bool = True):
        """For managing jobs. A job can't do that, or one could give itself a longer life."""
        user, _, team = self.session()
        groups = {group.name for group in user.groups}
        if is_account(user.name):
            raise web.HTTPError(403, "A job can't manage jobs.")
        if team not in groups:
            raise web.HTTPError(403, "You no longer have access to this team.")
        found = self.scheduler.teams().get(team)
        if not found or not found.jobs:
            raise web.HTTPError(
                403, "This team can't schedule jobs yet. An administrator has to give it a job account first."
            )
        if write and not has_write_role(team, groups):
            raise web.HTTPError(403, "Readers can look at jobs, but not change or run them.")
        return user.name, found, groups

    async def account_claims(self, team) -> frozenset[str]:
        try:
            groups = await self.scheduler.authenticator.job_groups(team)
        except JobAccessRefused as error:
            raise web.HTTPError(409, str(error)) from None
        if not groups:
            raise web.HTTPError(409, "The team's job account has no entitlement for the team.")
        return claims_in(groups)

    def job(self, team, name) -> dict:
        found = self.store.job(team.key, name)
        if found and found["kind"] == self.kind:
            return found
        raise web.HTTPError(404, f"No job called {name!r}.")

    def recipients(self, given, team) -> list[str]:
        settings = self.scheduler.settings
        try:
            return list(check_notify(given, team.key, settings.email, settings.channels))
        except SettingsError as error:
            raise web.HTTPError(400, str(error)) from None

    @staticmethod
    def code_in(body: dict) -> tuple[str, bytes, str]:
        """The name of a file that someone sent, what it holds, and its fingerprint."""
        file = body.get("file")
        try:
            code = base64.b64decode(str(body.get("code") or ""), validate=True)
        except binascii.Error, ValueError:
            raise web.HTTPError(400, "The code didn't arrive in one piece.") from None
        if not isinstance(file, str) or "/" in file:
            raise web.HTTPError(400, "Give the name of the file, without its folder.")
        return file, code, hashlib.sha256(code).hexdigest()

    def _existing(self, team, name) -> dict | None:
        """What has this name now, if it's of the same kind."""
        found = self.store.job(team.key, name)
        if found and found["kind"] != self.kind:
            what = {APP: "an app", FORM: "a form", JOB: "a job"}[found["kind"]]
            raise web.HTTPError(409, f"The team already has {what} called {name!r}.")
        return found

    def _by_hand(self, team, job: dict | None):
        """Whether someone may change this from a notebook."""
        what = f"{self.kind}s"
        if job and job["release_id"]:
            raise web.HTTPError(403, f"It comes from the release {job['release']}. Change it in Git instead.")
        if team.jobs.releases_only:
            raise web.HTTPError(403, f"Here, {what} come only from releases. Change them in Git instead.")

    def audit(self, event: str, user: str, team, target: str, **details):
        audit.write(event, user, team.key, target=target, address=self.request.remote_ip or "", **details)

    def answer(self, content, status: int = 200):
        self.set_status(status)
        self.set_header("Content-Type", "application/json")
        self.finish(json.dumps(content, default=lambda moment: f"{moment.isoformat(timespec='seconds')}Z"))


def _shown(job: dict, account: frozenset[str] | None = None) -> dict:
    kept = ("name", "file", "code_hash", "pack", "schedule", "time_zone", "parameters", "enabled", "author", "changed")
    more = ("release", "approved_by", "next_at", "retries", "retry_minutes", "late_after", "project", "lock_hash")
    found = {name: job[name] for name in (*kept, *more)}
    found |= {"notify": sorted(job["notify"]), "after": sorted(job["follows"])}
    if account is not None:
        found["needs_approval_for"] = sorted(waits_for_approval(job, account))
    return found


def _shown_run(run: dict) -> dict:
    kept = ("id", "job_name", "state", "asked_by", "due", "created", "started", "ended", "reason", "code_hash")
    return {
        name: run[name]
        for name in (*kept, "pack", "author", "has_output", "attempt", "release", "lock_hash", "repeat_of")
        if name in run
    }


class Jobs(_Handler):
    async def get(self):
        _, team, _ = self.person(write=False)
        try:
            account = claims_in(await self.scheduler.authenticator.job_groups(team))
            problem = ""
        except (JobAccessRefused, web.HTTPError) as error:  # people can still look at their jobs
            account, problem = None, getattr(error, "jupyterhub_message", "") or str(error)
        latest = {}
        for run in self.store.runs(team.key, limit=1000):
            latest.setdefault(run["job_name"], run["state"])
        found = {job["name"]: job for job in self.store.jobs(team.key)}
        counted = self.store.latest(team.key)
        jobs = [
            _shown(job, account)
            | {"last_run": latest.get(name, ""), "waits_for": job_chains.waits_for(job, found, counted)}
            for name, job in found.items()
        ]
        self.answer({"jobs": jobs, "problem": problem})


class Job(_Handler):
    async def get(self, name):
        """With the code, for someone who has to approve it."""
        _, team, _ = self.person(write=False)
        job = self.job(team, name)
        code = base64.b64encode(job["code"]).decode()
        self.answer(_shown(job, await self.account_claims(team)) | {"code": code})

    async def put(self, name):
        author, team, groups = self.person()
        body = self.get_json_body() or {}
        existing = self._existing(team, name)
        self._by_hand(team, existing)
        values = self._checked(name, body, team)
        account = await self.account_claims(team)
        if existing and body.get("replace") is not True:
            raise web.HTTPError(409, f"There is already a job called {name!r}. Use replace=True to change it.")
        # Any change starts over with approval, or something else could run under the old one.
        values |= {
            "author": author,
            "changed": now(),
            "covers": claims_in(groups),
            "approved_by": "",
            "followed_at": now(),  # what succeeded before this was made doesn't start it
            "told_failed": None,
            "told_late": None,
            "approved_for": [],
        }
        values["next_at"] = next_time(values["schedule"], values["time_zone"], now())
        if existing:
            self.store.change_job(existing["id"], enabled=True, **values)
        else:
            self.store.add_job(team=team.key, name=name, enabled=True, **values)
        self.audit("job.save", author, team, name, code=values["code_hash"])
        self.answer(_shown(self.job(team, name), account), 200 if existing else 201)

    def _checked(self, name, body: dict, team) -> dict:
        jobs = {job["name"]: job for job in self.store.jobs(team.key)}
        file, code, code_hash = self.code_in(body)
        try:
            check_code(file, code)
            values = check(name, body, team, self.scheduler.settings, jobs)
        except JobError as error:
            raise web.HTTPError(400, str(error)) from None
        return values | {"file": file, "code": code, "code_hash": code_hash}

    async def delete(self, name):
        user, team, _ = self.person()
        job = self.job(team, name)
        self._by_hand(team, job)
        if waiting := [one["name"] for one in self.store.jobs(team.key) if name in one["follows"]]:
            raise web.HTTPError(409, f"Change or delete what comes after it first: {', '.join(waiting)}.")
        self.store.delete_job(job["id"])
        for run in [run for run in self.store.active() if run["job_id"] == job["id"]]:
            await self.scheduler.stop(run, user)
        self.audit("job.delete", user, team, name)
        self.answer({})


class _Starts(_Handler):
    async def start(self, user, team, job, **about):
        """Run a job because someone asked."""
        account = await self.account_claims(team)
        if extra := waits_for_approval(job, account):
            raise web.HTTPError(409, f"The job needs approval first, for {', '.join(sorted(extra))}.")
        if any(run["job_id"] == job["id"] for run in self.store.active()):
            raise web.HTTPError(409, "The job is already waiting or running.")
        run = self.store.add_run(job, about.pop("due", None) or now(), asked_by=user, **about)
        self.audit("job.ask", user, team, job["name"], run=run["id"])
        self.scheduler.look_now()
        self.answer(_shown_run(run), 201)


class JobAction(_Starts):
    async def post(self, name, action):
        user, team, groups = self.person()
        job = self.job(team, name)
        if action == "run":
            await self.start(user, team, job, counts=(self.get_json_body() or {}).get("followers") is True)
            return
        if action == "approve":
            await self._approve(user, team, groups, job)
        else:
            following = next_time(job["schedule"], job["time_zone"], now()) if action == "resume" else None
            self.store.change_job(job["id"], enabled=action == "resume", next_at=following, followed_at=now())
        self.audit(f"job.{action}", user, team, name)
        self.answer(_shown(self.job(team, name)))

    async def _approve(self, user, team, groups, job):
        account = await self.account_claims(team)
        extra = waits_for_approval(job, account)
        if not extra:
            raise web.HTTPError(409, "The job doesn't need approval.")
        if user == job["author"]:
            raise web.HTTPError(403, "Someone other than the author has to approve it.")
        if hidden := account - claims_in(groups):
            raise web.HTTPError(
                403, f"You can't approve it, because it can see more than you: {', '.join(sorted(hidden))}."
            )
        body = self.get_json_body() or {}
        if body.get("code_hash") != job["code_hash"]:
            raise web.HTTPError(409, "The job has changed since you looked at it. Look again, then approve it.")
        self.store.change_job(job["id"], approved_by=user, approved_for=account)


class TryAlert(_Handler):
    async def post(self):
        """Send a test, because a wrong channel shows only when something goes out."""
        user, team, _ = self.person()
        notify = self.recipients((self.get_json_body() or {}).get("notify", []), team)
        about = {"title": team.title, "asked_by": user}
        self.store.add_test(self.scheduler.addressed(TEST, about, notify, team))
        self.audit("job.alert-test", user, team, ", ".join(notify))
        self.answer({})


class Runs(_Handler):
    def get(self):
        _, team, _ = self.person(write=False)
        name = self.get_query_argument("job", None)
        self.answer({"runs": [_shown_run(run) for run in self.store.runs(team.key, name, limit=200)]})


class Run(_Handler):
    def _find(self, team, run_id):
        run = self.store.run(run_id)
        if not run or run["team"] != team.key:
            raise web.HTTPError(404, "No such run.")
        return run

    def get(self, run_id, part=None):
        _, team, groups = self.person(write=False)
        run = self._find(team, run_id)
        hidden = "" if may_see(run, groups) else HIDDEN
        if part == "output":
            if hidden:
                raise web.HTTPError(403, hidden)
            if not run["output"]:
                raise web.HTTPError(404, "This run has no output. Only notebooks do, once they have ended.")
            self.set_header("Content-Type", "application/x-ipynb+json")
            self.finish(run["output"])
            return
        again = {"tried_again": self.store.later_attempt(run_id)}
        # Until the scheduler has looked, nobody knows whether it will be tried again.
        again["settled"] = run["handled"] and not again["tried_again"]
        self.answer(_shown_run(run) | again | {"log": "" if hidden else run["log"], "hidden": hidden})

    async def delete(self, run_id, part=None):
        """Stop it. Anyone in the team may, readers too, because stopping something wrong shouldn't have to wait."""
        user, team, _ = self.person(write=False)
        run = self._find(team, run_id)
        if not await self.scheduler.stop(run, user):
            raise web.HTTPError(409, "The run has already ended.")
        self.answer(_shown_run(self.store.run(run_id)))


def _why(state: str, code, run, team) -> str:
    """In the hub's own words. The reason goes into emails, so a job doesn't get to write it."""
    if state == SUCCEEDED:
        return ""
    if state == STOPPED:
        return f"It ran for the longest time allowed, {longest(run, team)[1]}."
    if isinstance(code, bool) or not isinstance(code, int):
        return "Statsforge couldn't run it. Its log may say more."
    if code < 0:
        name = signal.Signals(-code).name if -code in signal.valid_signals() and -code < 32 else "a signal"
        return f"The program was ended by {name}. The log says more."
    return f"The program ended with code {code}. The log says more."


class Rerun(_Starts):
    async def post(self, run_id):
        """Do a run again that failed, in its place in the chain and for the same time, with the job as it is now."""
        user, team, _ = self.person()
        run = self.store.run(run_id)
        if not run or run["team"] != team.key:
            raise web.HTTPError(404, "No such run.")
        job = self.job(team, run["job_name"])
        if run["state"] not in (FAILED, STOPPED):
            raise web.HTTPError(409, "Only a run that failed or was stopped can be done again.")
        latest = self.store.latest(team.key).get(job["name"])
        if job["id"] != run["job_id"] or (run["counts"] and latest and latest["id"] != run["id"]):
            raise web.HTTPError(409, "The job has run again since then. Use the latest run.")
        zone = {"time_zone": job["time_zone"] or run["time_zone"]}
        await self.start(user, team, job | zone, due=run["due"], counts=run["counts"])


class OwnRun(_Handler):
    """For the session that runs a job: what to run, and how it went."""

    def _own(self):
        user, server, _ = self.session()
        run = self.store.run(run_behind(server)) if is_account(user.name) else None
        if not run or run["state"] not in (STARTING, RUNNING):
            raise web.HTTPError(403, "This session has no job to run.")
        return run

    def get(self):
        run = self._own()
        self.store.change_run(run["id"], (STARTING,), state=RUNNING)
        team = self.scheduler.teams()[run["team"]]
        release = self.store.release(run["release_id"]) if run["release_id"] else None
        bundle = release["bundle"] if release else b""
        most, traced = longest(run, team)[0], run["kind"] == JOB and bool(self.scheduler.history)
        if traced:
            if run["repeat_of"]:
                bundle = self.scheduler.history.bundle_of(run["repeat_of"])
            image = getattr(self.current_user.spawners[f"{SERVER}{run['id']}"], "image", "")
            self.scheduler.history.start(run, release, image)
        self.answer(
            {
                "bundle": base64.b64encode(bundle).decode(),
                "repeat": bool(run["repeat_of"]),
                "say_packages": traced and not run["project"],
                "origin": "/".join(self.scheduler.settings.hub["public_url"].split("/")[:3]),
                "form": self.scheduler.forms.for_run(run) if run["kind"] == FORM else None,
                "release": run["release"],
                "project": run["project"],
                "mirrors": self.scheduler.settings.mirrors(team) if run["project"] else {},
                "job": run["job_name"],
                "run": run["id"],
                "file": run["file"],
                "code": base64.b64encode(run["code"]).decode(),
                "parameters": run["parameters"],
                "due": run["due"],
                "time_zone": run["time_zone"],
                "seconds": most.total_seconds() if most else None,
            }
        )

    def put(self):
        run, body = self._own(), self.get_json_body() or {}
        if body.get("packages"):  # what is installed, said before any code of the job runs
            self._packages(run, str(body["packages"]))
            return
        if body.get("serving") is True:
            self.store.change_run(run["id"], (RUNNING,), serving=True)
            self.answer({})
            return
        team = self.scheduler.teams()[run["team"]]
        values = {"log": str(body.get("log", ""))[-MOST_LOG:].replace("\x00", "")}
        state = body.get("state")
        if state in (SUCCEEDED, FAILED, STOPPED):
            values |= {"state": state, "reason": _why(state, body.get("code"), run, team), "tell": True}
            if body.get("output") and run["kind"] == JOB:  # only the reader of a form may see what it found
                try:
                    output = base64.b64decode(body["output"], validate=True)
                except binascii.Error, ValueError:
                    output = b""
                values["output"] = output if len(output) <= MOST_OUTPUT else None
        self.store.change_run(run["id"], ACTIVE, **values)
        if "state" in values:
            self.scheduler.audit(run, state, values["reason"])
            self.scheduler.look_now()
        self.answer({})

    def _packages(self, run: dict, packages: str):
        try:
            content = base64.b64decode(packages, validate=True)
        except binascii.Error, ValueError:
            content = b""
        if self.scheduler.history and content and len(content) <= MOST_PACKAGES:
            self.scheduler.history.used_packages(run["id"], content)
        self.answer({})


def handlers(scheduler) -> list:
    about = {"scheduler": scheduler}
    name, run = "([a-z0-9-]+)", "([0-9a-f]+)"
    return [
        ("/api/statsforge/jobs", Jobs, about),
        (f"/api/statsforge/jobs/{name}", Job, about),
        (f"/api/statsforge/jobs/{name}/(run|approve|pause|resume)", JobAction, about),
        ("/api/statsforge/runs", Runs, about),
        (f"/api/statsforge/runs/{run}", Run, about),
        (f"/api/statsforge/runs/{run}/(output)", Run, about),
        (f"/api/statsforge/runs/{run}/rerun", Rerun, about),
        ("/api/statsforge/try-alert", TryAlert, about),
        ("/api/statsforge/own-run", OwnRun, about),
    ]
