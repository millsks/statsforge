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

from . import job_chains
from .claims import is_slug
from .job_access import JobAccessRefused, is_account
from .job_alerts import TEST
from .job_store import ACTIVE, FAILED, RUNNING, STARTING, STOPPED, SUCCEEDED, now
from .jobs import SERVER, JobError, check_schedule, claims_in, may_see, next_time, waits_for_approval
from .launch import has_write_role
from .settings import SettingsError, check_notify

SCOPE = "access:servers!server="
HIDDEN = "This run could see data that is hidden from you, so its log and output are too."
MOST_CODE, MOST_LOG, MOST_OUTPUT, MOST_PARAMETERS = 5 << 20, 1 << 20, 20 << 20, 64 << 10


class _Handler(APIHandler):
    def initialize(self, scheduler):
        self.scheduler, self.store = scheduler, scheduler.store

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
        team = (spawner.user_options or {}).get("team", "")
        return user, name, team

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
        if found := self.store.job(team.key, name):
            return found
        raise web.HTTPError(404, f"No job called {name!r}.")

    def recipients(self, given, team) -> list[str]:
        settings = self.scheduler.settings
        try:
            return list(check_notify(given, team.key, settings.email, settings.channels))
        except SettingsError as error:
            raise web.HTTPError(400, str(error)) from None

    def audit(self, event: str, **about):
        self.log.info("audit %s", json.dumps({"event": event, **about}))

    def answer(self, content, status: int = 200):
        self.set_status(status)
        self.set_header("Content-Type", "application/json")
        self.finish(json.dumps(content, default=lambda moment: f"{moment.isoformat(timespec='seconds')}Z"))


def _shown(job: dict, account: frozenset[str] | None = None) -> dict:
    kept = ("name", "file", "code_hash", "pack", "schedule", "time_zone", "parameters", "enabled", "author", "changed")
    more = ("approved_by", "next_at", "retries", "retry_minutes", "late_after")
    found = {name: job[name] for name in (*kept, *more)}
    found |= {"notify": sorted(job["notify"]), "after": sorted(job["follows"])}
    if account is not None:
        found["needs_approval_for"] = sorted(waits_for_approval(job, account))
    return found


def _shown_run(run: dict) -> dict:
    kept = ("id", "job_name", "state", "asked_by", "due", "created", "started", "ended", "reason", "code_hash")
    return {name: run[name] for name in (*kept, "pack", "author", "has_output", "attempt") if name in run}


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
        values = self._checked(name, body, team)
        account = await self.account_claims(team)
        existing = self.store.job(team.key, name)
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
        self.audit("job-save", user=author, team=team.key, job=name, code=values["code_hash"])
        self.answer(_shown(self.job(team, name), account), 200 if existing else 201)

    def _checked(self, name, body: dict, team) -> dict:
        def text(key, usual=""):
            value = body.get(key, usual)
            if not isinstance(value, str):
                raise web.HTTPError(400, f"{key} has to be text.")
            return value.strip()

        if not is_slug(name):
            raise web.HTTPError(400, "Name the job with lowercase letters, numbers and single hyphens.")
        try:
            code = base64.b64decode(text("code"), validate=True)
        except binascii.Error, ValueError:
            raise web.HTTPError(400, "The code didn't arrive in one piece.") from None
        file = text("file")
        if not file.endswith((".py", ".ipynb")) or "/" in file or len(file) > 200:
            raise web.HTTPError(400, "A job runs a .py file or a notebook.")
        if not code or len(code) > MOST_CODE:
            raise web.HTTPError(400, f"The file has to hold something, and at most {MOST_CODE >> 20} MB.")
        pack = text("pack")
        if pack not in self.scheduler.settings.organizations[team.organization].packs:
            raise web.HTTPError(400, f"This organization has no pack called {pack!r}.")
        parameters = body.get("parameters", {})
        if not isinstance(parameters, dict) or len(json.dumps(parameters)) > MOST_PARAMETERS:
            raise web.HTTPError(400, "Parameters are names with values, and at most 64 KB together.")
        schedule, zone = " ".join(text("schedule").split()), text("time_zone")
        if schedule and not zone:
            raise web.HTTPError(400, "Give the time zone of the schedule, such as America/Chicago.")
        jobs = {job["name"]: job for job in self.store.jobs(team.key)}
        try:
            check_schedule(schedule, zone)
            follows = job_chains.check(name, body.get("after", []), jobs, schedule)
        except (JobError, job_chains.ChainError) as error:
            raise web.HTTPError(400, str(error)) from None
        minutes = {
            name: self._minutes(body, name, usual, most)
            for name, usual, most in (("retries", 0, 5), ("retry_minutes", 5, 24 * 60), ("late_after", 0, 7 * 24 * 60))
        }
        return {
            **minutes,
            "follows": follows,
            "notify": self.recipients(body.get("notify", []), team),
            "file": file,
            "code": code,
            "code_hash": hashlib.sha256(code).hexdigest(),
            "pack": pack,
            "parameters": parameters,
            "schedule": schedule,
            "time_zone": zone,
        }

    def _minutes(self, body: dict, name: str, usual: int, most: int) -> int:
        value = body.get(name, usual)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= most:
            raise web.HTTPError(400, f"{name} is a whole number, and {most} at most.")
        return value

    async def delete(self, name):
        user, team, _ = self.person()
        job = self.job(team, name)
        if waiting := [one["name"] for one in self.store.jobs(team.key) if name in one["follows"]]:
            raise web.HTTPError(409, f"Change or delete what comes after it first: {', '.join(waiting)}.")
        self.store.delete_job(job["id"])
        for run in [run for run in self.store.active() if run["job_id"] == job["id"]]:
            await self.scheduler.stop(run, user)
        self.audit("job-delete", user=user, team=team.key, job=name)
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
        self.audit("job-ask", user=user, team=team.key, job=job["name"], run=run["id"])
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
        self.audit(f"job-{action}", user=user, team=team.key, job=name)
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
        self.audit("job-alert-test", user=user, team=team.key, notify=notify)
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


def _why(state: str, code, team) -> str:
    """In the hub's own words. The reason goes into emails, so a job doesn't get to write it."""
    if state == SUCCEEDED:
        return ""
    if state == STOPPED:
        return f"It ran for the longest time allowed, {team.jobs.max_hours:g} hours."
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
        run = self.store.run(server.removeprefix(SERVER)) if is_account(user.name) else None
        if not run or run["state"] not in (STARTING, RUNNING):
            raise web.HTTPError(403, "This session has no job to run.")
        return run

    def get(self):
        run = self._own()
        self.store.change_run(run["id"], (STARTING,), state=RUNNING)
        team = self.scheduler.teams()[run["team"]]
        self.answer(
            {
                "job": run["job_name"],
                "run": run["id"],
                "file": run["file"],
                "code": base64.b64encode(run["code"]).decode(),
                "parameters": run["parameters"],
                "due": run["due"],
                "time_zone": run["time_zone"],
                "seconds": team.jobs.max_hours * 3600,
            }
        )

    def put(self):
        run, body = self._own(), self.get_json_body() or {}
        team = self.scheduler.teams()[run["team"]]
        values = {"log": str(body.get("log", ""))[-MOST_LOG:].replace("\x00", "")}
        state = body.get("state")
        if state in (SUCCEEDED, FAILED, STOPPED):
            values |= {"state": state, "reason": _why(state, body.get("code"), team), "tell": True}
            if body.get("output"):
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
