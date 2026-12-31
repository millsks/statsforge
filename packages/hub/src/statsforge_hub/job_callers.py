"""How a company's own scheduler starts jobs and reads how they went, through the web address that people use.

A caller is a client at the identity provider, like a team's job account. It sends its client ID and secret, or a token
that it got for them. Its entitlements decide which team it may act for, and the team's settings have to name it too.
Otherwise a token that was made for some other application would work here.
"""

import base64
import binascii
import hashlib
import hmac
import secrets
import time
from datetime import UTC, datetime

from tornado import web

from .job_access import JobAccessRefused
from .job_store import ACTIVE, SUCCEEDED
from .jobs import may_see
from .jobs_api import HIDDEN, _shown_run, _Starts
from .launch import has_write_role

# Seconds that a client and its secret aren't checked again, so asking often doesn't bother the provider.
KNOWN_FOR = 300


class Known:
    """Remembers sign-ins for a while. It keeps no secret, only something that one can be compared with."""

    def __init__(self, clock=time.monotonic):
        self._key, self._seen, self.clock = secrets.token_bytes(32), {}, clock

    def _mark(self, *parts: str) -> str:
        return hmac.new(self._key, "\0".join(parts).encode(), hashlib.sha256).hexdigest()

    def get(self, *parts: str):
        groups, until = self._seen.get(self._mark(*parts), (None, 0))
        return groups if self.clock() < until else None

    def put(self, groups, *parts: str):
        now = self.clock()
        self._seen = {mark: found for mark, found in self._seen.items() if found[1] > now}
        self._seen[self._mark(*parts)] = groups, now + KNOWN_FOR


class _Caller(_Starts):
    clients = "schedulers"  # the team's setting that names them

    def initialize(self, scheduler, known):
        super().initialize(scheduler)
        self.known = known

    async def get_current_user(self):
        """Not a JupyterHub user, so none of JupyterHub's own ways to sign in apply."""
        self._jupyterhub_user = None

    def check_xsrf_cookie(self):
        """Nothing here goes by a cookie."""

    def _refuse(self, message: str = "Sign in with a client ID and secret that this team allows for this."):
        self.set_header("WWW-Authenticate", 'Basic realm="Statsforge"')
        raise web.HTTPError(401, message)

    async def caller(self, organization: str, name: str):
        """The client's ID, marked so that it can't be taken for a person, its team and what it may see."""
        self.asked_team = f"{organization}/{name}"
        team = self.scheduler.teams().get(self.asked_team)
        allowed = getattr(team.jobs, self.clients) if team and team.jobs else ()
        kind, _, value = self.request.headers.get("Authorization", "").partition(" ")
        value, sign_in = value.strip(), self.scheduler.authenticator.scheduler_groups
        try:
            if kind.lower() == "bearer" and allowed:
                client, groups = await sign_in(team, allowed, token=value)
            elif kind.lower() == "basic":
                client, secret = self._pair(value)
                self.claimed = client
                if client not in allowed:  # before asking the provider, so nobody can try secrets out here
                    self._refuse()
                groups = self.known.get(team.key, client, secret)
                if groups is None:
                    _, groups = await sign_in(team, allowed, client=client, secret=secret)
                    self.known.put(groups, team.key, client, secret)
            else:
                self._refuse()
        except JobAccessRefused as error:
            self.log.warning("Refused a client that asked for %s/%s: %s", organization, name, error)
            self._refuse()
        if not has_write_role(team.key, groups):
            raise web.HTTPError(403, "This client's entitlements don't let it run jobs for the team.")
        return f"{self.clients.removesuffix('s')}:{client}", team, groups

    def _pair(self, value: str) -> tuple[str, str]:
        try:
            client, _, secret = base64.b64decode(value, validate=True).decode().partition(":")
        except binascii.Error, ValueError:
            self._refuse()
        return client, secret


class CallerRuns(_Caller):
    async def post(self, organization, team, name):
        client, team, _ = await self.caller(organization, team)
        body = self.get_json_body() or {}
        key = body.get("key", "")
        if not isinstance(key, str) or len(key) > 64:
            raise web.HTTPError(400, "key is text of up to 64 characters.")
        # A caller that lost the answer can ask again, without starting the job a second time.
        if key and (run := self.store.asked(team.key, client, key)):
            self.answer(_shown_run(run))
            return
        about = {"counts": body.get("followers") is True, "ask_key": key}
        await self.start(client, team, self.job(team, name), due=self._due(body.get("due")), **about)

    def _due(self, given) -> datetime | None:
        if given in (None, ""):
            return None
        try:
            due = datetime.fromisoformat(given)
        except TypeError, ValueError:
            raise web.HTTPError(400, "due is a date and time, such as 2026-12-30T17:00:00-06:00.") from None
        if due.tzinfo is None:
            raise web.HTTPError(400, "due needs a time zone, such as 2026-12-30T17:00:00-06:00.")
        return due.astimezone(UTC).replace(tzinfo=None)


class CallerRun(_Caller):
    def _find(self, team, run_id):
        run = self.store.run(run_id)
        if not run or run["team"] != team.key:
            raise web.HTTPError(404, "No such run.")
        return run

    async def get(self, organization, team, run_id, part=None):
        _, team, groups = await self.caller(organization, team)
        run = self._find(team, run_id)
        while later := self.store.later_attempt(run["id"]):  # the caller wants to know how it ends, whatever it took
            run = self.store.run(later)
        ended = run["state"] not in ACTIVE and (run["handled"] or run["state"] == SUCCEEDED)
        hidden = "" if may_see(run, groups) else HIDDEN
        about = _shown_run(run) | {"done": ended, "log": "" if hidden else run["log"], "hidden": hidden}
        if part:  # for callers that look only at the status
            self.answer(about, 202 if not ended else 200 if run["state"] == SUCCEEDED else 409)
        else:
            self.answer(about)

    async def delete(self, organization, team, run_id, part=None):
        client, team, _ = await self.caller(organization, team)
        run = self._find(team, run_id)
        while later := self.store.later_attempt(run["id"]):
            run = self.store.run(later)
        if not await self.scheduler.stop(run, client):
            raise web.HTTPError(409, "The run has already ended.")
        self.answer(_shown_run(self.store.run(run["id"])))


def handlers(scheduler) -> list:
    about = {"scheduler": scheduler, "known": Known()}
    base = "/api/statsforge/teams/([a-z0-9-]+)/([a-z0-9-]+)"
    return [
        (f"{base}/jobs/([a-z0-9-]+)/run", CallerRuns, about),
        (f"{base}/runs/([0-9a-f]+)", CallerRun, about),
        (f"{base}/runs/([0-9a-f]+)/(result)", CallerRun, about),
    ]
