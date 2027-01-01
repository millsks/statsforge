"""Start scheduled jobs when they are due, and keep track of them until they end.

Each run is a session of the team's job account, so it goes through the same launch rules, and the gateways check it
like any other. JupyterHub's own API starts and stops it. There is one hub, so nothing else schedules at the same time.
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cronsim import CronSim, CronSimError
from tornado.httpclient import AsyncHTTPClient, HTTPClientError, HTTPRequest
from tornado.ioloop import PeriodicCallback

from . import audit, job_chains
from .claims import claims_in
from .job_access import JobAccessRefused, account_name
from .job_alerts import EMAIL, LATE, QUIET_FOR, WORKS
from .job_alerts import FAILED as FAILURE
from .job_store import APP, FAILED, FORM, JOB, SKIPPED, STARTING, STOPPED, SUCCEEDED, WAITING, JobStore, now
from .settings import Settings

EVERY = 10  # seconds between looks
SERVER = "run-"  # what a run's session is called, followed by the run's ID
APP_SERVER, FORM_SERVER = "app-", "form-"  # the same for these. The gateways let them read, and never write.
SERVERS = {JOB: SERVER, APP: APP_SERVER, FORM: FORM_SERVER}
GIVE_UP = timedelta(hours=1)  # for a run that can't start because something isn't answering
GRACE = timedelta(minutes=5)  # the run stops itself at its limit, and this is for one that doesn't
FEWEST_MINUTES = 5


NEEDS_APPROVAL = "It needs approval first, because it can see more than its author: "


class JobError(ValueError):
    """The message is safe to show."""


# --- Schedules ---------------------------------------------------------------------------


def next_time(schedule: str, time_zone: str, after: datetime) -> datetime | None:
    """The next time that a schedule names, in UTC. When clocks change, cronsim follows Debian's cron."""
    if not schedule:
        return None
    local = after.replace(tzinfo=UTC).astimezone(ZoneInfo(time_zone))
    try:
        return next(CronSim(schedule, local)).astimezone(UTC).replace(tzinfo=None)
    except StopIteration:
        return None


def latest_and_next(job: dict, moment: datetime) -> tuple[datetime, datetime | None]:
    """The latest time that has come, and the one after. After an outage, a job runs once and not for each miss."""
    due, following = job["next_at"], next_time(job["schedule"], job["time_zone"], moment)
    # Looks back from now, so a long outage doesn't mean going through every time that passed.
    for back in (timedelta(hours=1), timedelta(days=1), timedelta(days=32), moment - due):
        found = max(moment - back, due - timedelta(seconds=1))
        while (found := next_time(job["schedule"], job["time_zone"], found)) and found <= moment:
            due = max(due, found)
        if due > job["next_at"] or found is None:
            break
    return due, following


def check_schedule(schedule: str, time_zone: str):
    """Refuse a schedule that is wrong, that never comes, or that comes too often."""
    if not schedule:
        return
    try:
        ZoneInfo(time_zone)
    except ZoneInfoNotFoundError, ValueError, OSError:
        raise JobError(f"{time_zone!r} isn't a time zone. Use a name such as America/Chicago.") from None
    if len(schedule.split()) != 5:
        raise JobError("A schedule has five parts: minute, hour, day of the month, month and day of the week.")
    try:
        times = [next_time(schedule, time_zone, now())]
        while times[-1] and len(times) < 30:
            times.append(next_time(schedule, time_zone, times[-1]))
    except CronSimError as error:
        raise JobError(f"{schedule!r} isn't a schedule: {error}. An example is 0 6 * * 1-5, weekdays at 6.") from None
    if times[0] is None:
        raise JobError(f"{schedule!r} never comes.")
    known = [one for one in times if one]
    least = min((b - a for a, b in zip(known, known[1:], strict=False)), default=timedelta(days=1))
    if least < timedelta(minutes=FEWEST_MINUTES):
        raise JobError(f"A job can run every {FEWEST_MINUTES} minutes at most.")


# --- Rules -------------------------------------------------------------------------------


def waits_for_approval(job: dict, account: frozenset[str]) -> frozenset[str]:
    """What the account can see that neither the author nor an approver could."""
    return account - job["covers"] - job["approved_for"]


def server_name(run: dict) -> str:
    return f"{SERVERS[run['kind']]}{run['id']}"


def run_behind(server: str) -> str:
    """The ID of the run that a session of a job account is for."""
    return next((server.removeprefix(one) for one in SERVERS.values() if server.startswith(one)), "")


def only_reads(server: str) -> bool:
    """Whether a session of a job account answers readers, so that nothing they do may change data."""
    return server.startswith((APP_SERVER, FORM_SERVER))


def longest(run: dict, team) -> tuple[timedelta | None, str]:
    """How long a run may take, and the same for people. An app goes on for as long as somebody uses it."""
    if run["kind"] == APP:
        return None, ""
    if run["kind"] == FORM:
        return timedelta(minutes=team.jobs.forms.max_minutes), f"{team.jobs.forms.max_minutes:g} minutes"
    return timedelta(hours=team.jobs.max_hours), f"{team.jobs.max_hours:g} hours"


def may_see(run: dict, groups) -> bool:
    """A run may have seen data that a rule hides from some of the team, so its output is for those who see it too."""
    return run["claims"] <= claims_in(groups)


# --- The scheduler -----------------------------------------------------------------------


class Scheduler:
    def __init__(self, settings: Settings, store: JobStore, users, authenticator, api_url: str, token: str, tls=None):
        self.settings, self.store, self.users, self.authenticator = settings, store, users, authenticator
        self.api_url, self._token, self.tls = api_url.rstrip("/"), token, tls
        self.log = authenticator.log
        self.tidy = []  # more to do once an hour
        self.history = None  # what remembers how results were made
        self.pages = None  # what teams have published
        self.usage = None  # what counts how much each team uses
        self.apps = None  # what looks after live apps
        self.forms = None  # what looks after the reports that readers run
        self._looking, self._tidied, self._hub_is_up = asyncio.Lock(), 0.0, False

    def start(self):
        self._timer = PeriodicCallback(self.look, EVERY * 1000)
        self._timer.start()

    def look_now(self):
        """For someone who is waiting. If a round is already going, the next one finds it."""
        self._asked = asyncio.ensure_future(self.look())

    def teams(self) -> dict:
        return {team.key: team for org in self.settings.organizations.values() for team in org.teams.values()}

    def access_seen(self, team, groups):
        """An account can gain access while a run is going, and then the run's output holds more too."""
        claims = claims_in(groups)
        for run in self.store.active():
            if run["team"] == team.key and run["state"] != WAITING and not claims <= run["claims"]:
                self.store.change_run(run["id"], claims=claims | run["claims"])

    async def look(self):
        """One round. A problem with one run doesn't stop the others, or the next round."""
        if self._looking.locked():
            return
        async with self._looking:
            if not self._hub_is_up:
                try:  # until it answers, it hasn't looked at which sessions are still there
                    await self._ask("GET", "/")
                except Exception:
                    return
                self._hub_is_up = True
            steps = (self._add_due, self._follow, self._look_after_apps, self._react, self._start_followers)
            steps = (*steps, self._notice_late)
            for step in (*steps, self._start_waiting, self._tidy):
                try:
                    await step()
                except Exception:
                    self.log.exception("The job scheduler had a problem, and will try again")

    async def _add_due(self):
        for job in self.store.due(now()):
            try:
                due, following = latest_and_next(job, now())
            except (CronSimError, ZoneInfoNotFoundError) as error:
                self.log.error("Turned off the job %s of %s: %s", job["name"], job["team"], error)
                self.store.change_job(job["id"], enabled=False, next_at=None)
                continue
            # First, so that a crash between the two can lose a run but never start one twice.
            self.store.change_job(job["id"], next_at=following)
            # One may wait for the run before it. More would only pile up behind a slow job.
            if any(run["job_id"] == job["id"] and run["state"] == WAITING for run in self.store.active()):
                self.store.add_run(job, due, state=SKIPPED, reason="An earlier run was still waiting to start.")
            else:
                self.store.add_run(job, due)

    async def _start_waiting(self):
        teams, active = self.teams(), self.store.active()
        for key in dict.fromkeys(run["team"] for run in active):
            waiting = [run for run in active if run["team"] == key and run["state"] == WAITING]
            team = teams.get(key)
            if not team or not team.jobs:
                for run in waiting:
                    self._end(run, FAILED, "The team has no job account any more.", final=True)
                continue
            going = {run["job_id"] for run in active if run["state"] != WAITING}
            # A job never overlaps itself, and a retry waits for its time. Several readers can run one form.
            ready = [
                run
                for run in waiting
                if (run["job_id"] not in going or run["kind"] == FORM)
                and (run["not_before"] or run["created"]) <= now()
            ]
            places = {JOB: team.jobs.max_running, APP: team.jobs.apps.max_running, FORM: team.jobs.forms.max_running}
            for kind, most in places.items():
                ours = [run for run in active if run["team"] == key and run["kind"] == kind]
                free = most - sum(run["state"] != WAITING for run in ours)
                for run in [run for run in ready if run["kind"] == kind][: max(0, free)]:
                    await self._start(run, team)

    async def _start(self, run: dict, team):
        job = self.store.job(run["team"], run["job_name"])
        account = account_name(team)
        try:
            groups = await self.authenticator.job_groups(team)
        except Exception as error:
            self._could_not_start(run, error)
            return
        claims = claims_in(groups)
        if run["repeat_of"]:
            if extra := claims - self.history.claims_of(run["repeat_of"]):
                self._end(
                    run, FAILED, f"The job account can see more now than then: {', '.join(sorted(extra))}.", final=True
                )
                return
        elif not job or job["id"] != run["job_id"]:
            self._end(run, STOPPED, "It was deleted.", tell=False)
            return
        elif not (run := self._as_the_job_is_now(run, job, claims)):
            return
        if not self.store.change_run(run["id"], (WAITING,), state=STARTING, started=now(), claims=claims):
            return
        try:
            await self._ask("POST", f"/users/{quote(account, safe='')}", ignore=(409,))
            address = f"/users/{quote(account, safe='')}/servers/{server_name(run)}"
            await self._ask("POST", address, {"team": run["team"], "pack": run["pack"]}, timeout=90)
        except Exception as error:
            self._could_not_start(run, error)

    def _as_the_job_is_now(self, run: dict, job: dict, claims) -> dict | None:
        # A form may ask something else now, so the choices that someone made don't have to fit it.
        if job["release_id"] != run["release_id"] and job["release_id"] and run["kind"] != FORM:
            run = self.store.renew(run["id"], job)
        if job["changed"] > run["created"]:
            self._end(run, STOPPED, "It was changed before this run could start.", tell=False)
            return None
        if extra := waits_for_approval(job, claims):
            self._end(run, FAILED, NEEDS_APPROVAL + _list(extra), final=True)
            return None
        return run

    def expected(self, username: str, server: str) -> tuple | None:
        """For the launch rules: the run that a session is for, if the scheduler is starting it now."""
        run = self.store.run(run_behind(server)) if run_behind(server) else None
        team = self.teams().get(run["team"]) if run and run["state"] == STARTING else None
        if not team or account_name(team) != username:
            return None
        if server != server_name(run):
            return None
        return run["team"], run["pack"], run["id"], run["image"], bool(run["repeat_of"]), run["kind"]

    def _could_not_start(self, run: dict, error: Exception):
        reason, final = _why(error)
        since = max(run["created"], run["not_before"] or run["created"])
        if final or now() - since > GIVE_UP:
            self._end(run, FAILED, reason, final=final)
        elif self.store.change_run(run["id"], (WAITING, STARTING), state=WAITING, started=None, reason=reason):
            self.log.warning("The job %s of %s will try again to start: %s", run["job_name"], run["team"], reason)

    async def _follow(self):
        """Notice runs whose session is gone, or that go on for too long, and clean up after those that ended."""
        teams, active = self.teams(), self.store.active()
        for run in active:
            if run["state"] == WAITING:
                continue
            team = teams.get(run["team"])
            spawner = self._spawner(run, team)
            most, in_words = longest(run, team) if team and team.jobs else (None, "")
            if spawner is None or not (spawner.pending or spawner.ready):
                self._end(run, FAILED, _what_happened(spawner, run))
            elif not team or not team.jobs:
                self._end(run, STOPPED, "The team has no job account any more.")
            elif most and now() - run["started"] > most + GRACE:
                self._end(run, STOPPED, f"It ran for the longest time allowed, {in_words}.")
            elif (job := self.store.job(run["team"], run["job_name"])) and job["id"] == run["job_id"]:
                if job["changed"] < run["created"] and (extra := waits_for_approval(job, run["claims"])):
                    self._end(run, STOPPED, NEEDS_APPROVAL + _list(extra))
        going = {server_name(run) for run in self.store.active() if run["state"] != WAITING}
        for team in teams.values():
            user = self._account(team)
            there = list(user.orm_spawners) if user else []
            for name in [name for name in there if run_behind(name) and name not in going]:
                await self._remove(account_name(team), name)

    def _account(self, team):
        try:
            return self.users[account_name(team)]
        except KeyError:  # none of its jobs has run yet
            return None

    def _spawner(self, run, team):
        user = self._account(team) if team else None
        name = server_name(run)
        return user.spawners[name] if user and name in user.orm_spawners else None

    def spawner_of(self, run: dict):
        return self._spawner(run, self.teams().get(run["team"]))

    async def _look_after_apps(self):
        if self.apps:
            await self.apps.look()

    async def _remove(self, account: str, server: str):
        address = f"/users/{quote(account, safe='')}/servers/{server}"
        try:
            await self._ask("DELETE", address, {"remove": True}, ignore=(404,))
        except Exception as error:  # it's still starting or stopping, and the next round tries again
            self.log.debug("Can't remove the session of a finished job yet: %s", error)

    async def _react(self):
        """Try again what failed, or tell people. A run is only done with once that is in the database."""
        teams = self.teams()
        for run in self.store.unhandled():
            job, team = self.store.job(run["team"], run["job_name"]), teams.get(run["team"])
            if not job or job["id"] != run["job_id"] or not team or not team.jobs or run["kind"] != JOB:
                self.store.handle(run)
                continue
            # Whoever changed or paused the job doesn't expect the old code to come back.
            # With a release, the job tries again with the new version.
            same = (job["changed"] <= run["created"] or job["release_id"]) and (job["enabled"] or run["asked_by"])
            if run["state"] == FAILED and not run["final"] and run["attempt"] <= job["retries"] and same:
                self.store.retry(run, timedelta(minutes=job["retry_minutes"]))
                self.log.info("The job %s of %s will be tried again", run["job_name"], run["team"])
                continue
            changes, kind = {}, None
            if run["state"] == SUCCEEDED:
                if job["told_failed"]:
                    changes, kind = {"told_failed": None}, WORKS
                if job["told_late"] and run["ended"] <= run["due"] + timedelta(minutes=job["late_after"]):
                    changes["told_late"] = None
            elif run["state"] in (FAILED, STOPPED) and run["tell"] and not run["asked_by"]:
                if not job["told_failed"] or now() - job["told_failed"] >= QUIET_FOR:
                    kind = FAILURE
            alerts = self._alerts(kind, run, job, team)
            if alerts and kind == FAILURE:
                changes = {"told_failed": now()}
            self.store.handle(run, job, changes, alerts)

    async def _start_followers(self):
        """Start jobs whose turn has come, now that the ones before them have succeeded."""
        waiting = {run["job_id"] for run in self.store.active() if run["state"] == WAITING}
        for key in dict.fromkeys(job["team"] for job in self.store.followers()):
            jobs, latest = {one["name"]: one for one in self.store.jobs(key)}, self.store.latest(key)
            for job in job_chains.ready(jobs, latest):
                if job["id"] not in waiting:
                    runs = [latest[name] for name in job["follows"]]
                    last = max(runs, key=lambda run: run["ended"])
                    self.store.follow(job, max(run["due"] for run in runs), last["time_zone"], last["ended"])

    async def _notice_late(self):
        teams = self.teams()
        for run in self.store.late(now()):
            job, team = self.store.job(run["team"], run["job_name"]), teams.get(run["team"])
            if not job or job["id"] != run["job_id"] or not team or not team.jobs:
                self.store.told_late(run)
            elif job["told_late"] and now() - job["told_late"] < QUIET_FOR:
                self.store.told_late(run)
            else:
                alerts = self._alerts(LATE, run, job, team)
                self.store.told_late(run, job, {"told_late": now()} if alerts else {}, alerts)

    def _alerts(self, kind: str | None, run: dict, job: dict, team) -> list[dict]:
        """One for each way of telling people, or none if there is nobody to tell."""
        if not kind:
            return []
        state = "It hasn't started." if run["state"] == WAITING else "It is still running."
        about = {"title": team.title, "time_zone": run["time_zone"], "attempt": run["attempt"], "state": state}
        jobs = {one["name"]: one for one in self.store.jobs(team.key)}
        about |= {"reason": run["reason"], "followers": sorted(job_chains.after(job["name"], jobs))}
        about |= {name: run[name].isoformat() for name in ("due", "ended", "late_at") if run[name]}
        return self.addressed(kind, about, {*team.jobs.notify, *job["notify"]}, team)

    def addressed(self, kind: str, about: dict, notify, team) -> list[dict]:
        """Channels may have gone from the settings since a job named them."""
        alert = {"team": team.key, "kind": kind, "about": json.dumps(about), "recipients": "[]"}
        people = sorted(one for one in notify if "@" in one)
        channels = [self.settings.channels[one] for one in sorted(notify) if one in self.settings.channels]
        found = [alert | {"channel": channel.name} for channel in channels if channel.open_to(team.key)]
        if people and self.settings.email:
            found.append(alert | {"channel": EMAIL, "recipients": json.dumps(people)})
        return found

    def _end(self, run: dict, state: str, reason: str, final: bool = False, tell: bool = True) -> bool:
        ended = self.store.change_run(run["id"], state=state, reason=reason, final=final, tell=tell)
        if ended:
            self.audit(run, state, reason)
        return ended

    def audit(self, run: dict, state: str, reason: str = "", by: str = ""):
        result = audit.SUCCESS if state == SUCCEEDED or by else audit.FAILED
        about = {"target": run["job_name"], "run": run["id"], "state": state, "reason": reason, "result": result}
        audit.write(f"{run['kind']}.end", by or audit.SYSTEM, run["team"], **about)
        if self.usage and run["kind"] != APP:  # it looks at those while they run
            self.usage.run_ended(run, state)

    async def stop(self, run: dict, by: str) -> bool:
        if not self.store.change_run(run["id"], state=STOPPED, reason=f"Stopped by {by}."):
            return False
        self.audit(run, STOPPED, by=by)
        await self._clear(run)
        return True

    async def finish(self, run: dict, state: str, reason: str):
        """End a run now, and not in the next round."""
        if self._end(run, state, reason):
            await self._clear(run)

    async def _clear(self, run: dict):
        team = self.teams().get(run["team"])
        if team and self._spawner(run, team):
            await self._remove(account_name(team), server_name(run))

    async def _tidy(self):
        moment = asyncio.get_running_loop().time()
        if self._tidied and moment - self._tidied < 3600:
            return
        self._tidied = moment
        for tidy in self.tidy:
            tidy()
        self.store.tidy({key: team.jobs.keep_runs for key, team in self.teams().items() if team.jobs})

    async def _ask(self, method: str, path: str, body: dict | None = None, ignore=(), timeout: float = 30):
        request = HTTPRequest(
            self.api_url + path,
            method=method,
            headers={"Authorization": f"token {self._token}", "Content-Type": "application/json"},
            body=None if method == "GET" else json.dumps(body or {}),
            allow_nonstandard_methods=True,
            request_timeout=timeout,
            ssl_options=self.tls,
        )
        try:
            return await AsyncHTTPClient().fetch(request)
        except HTTPClientError as error:
            if error.code not in ignore:
                raise


def _list(claims) -> str:
    return ", ".join(sorted(claims))


def _why(error: Exception) -> tuple[str, bool]:
    """Why a run didn't start, and whether trying again is pointless."""
    if isinstance(error, JobAccessRefused):
        return str(error), True
    code = getattr(error, "code", None) or getattr(error, "status_code", None)
    message = getattr(error, "jupyterhub_message", "")
    if response := getattr(error, "response", None):
        try:
            message = json.loads(response.body).get("message", "")
        except ValueError, AttributeError:
            message = ""
    final = code is not None and 400 <= code < 500 and code not in (408, 409, 429)
    return message or "The hub or the sign-in service isn't answering.", final


def _what_happened(spawner, run) -> str:
    if run["state"] == STARTING:
        failure = getattr(spawner, "_spawn_future", None) if spawner else None
        if failure is not None and failure.done() and not failure.cancelled() and (error := failure.exception()):
            return f"It couldn't start: {getattr(error, 'jupyterhub_message', '') or type(error).__name__}"
        return "It couldn't start. The hub's log says why."
    return "It ended without saying how it went. It may have run out of memory, or its access was removed."
