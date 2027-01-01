"""Live apps: programs of a team that answer people in the browser, for as long as somebody uses them.

An app runs like a scheduled job, as the team's job account, and not with the access of whoever reads it. So every
reader sees the same data, and it opens only for people with each claim that the account has for the team's data.
"""

import hashlib
import hmac
import posixpath
import secrets
import time
from datetime import timedelta
from pathlib import PurePosixPath

from .claims import claims_in, is_slug
from .job_access import JobAccessRefused
from .job_options import MOST_PARAMETERS, as_json
from .job_store import APP, FAILED, STOPPED, WAITING, now
from .jobs import JobError
from .pages import LONGEST_TITLE, Reader, claims_needed
from .settings import Settings, Team

READS_FOR = 300  # seconds that a ticket works after the page around the app last asked for it
LONGEST = 24 * 3600  # seconds that one ticket can work at all
WANTED_FOR = 120  # seconds that somebody counts as waiting after they last asked
TO_ANSWER = timedelta(minutes=10)  # for an app to start answering, with time to install its own packages
STEADY = timedelta(minutes=10)  # one that ran for longer didn't fail because of how it starts
REST, LONGEST_REST = 60, 1800  # seconds before the next try after a failure, which double each time


def check_served(name: str, asked: dict, team: Team, settings: Settings, what: str) -> dict:
    """What apps and forms have in common. ``what`` is one of the two, for people. Raises JobError."""
    if not is_slug(name):
        raise JobError(f"Name the {what} with lowercase letters, numbers and single hyphens.")
    title = asked.get("title") or name.replace("-", " ").capitalize()
    if not isinstance(title, str) or not title.strip() or len(title) > LONGEST_TITLE:
        raise JobError(f"Give the {what} a title of up to {LONGEST_TITLE} characters.")
    pack = asked.get("pack") or ""
    if pack not in settings.organizations[team.organization].packs:
        raise JobError(f"This organization has no pack called {pack!r}.")
    parameters = asked.get("parameters") or {}
    if not isinstance(parameters, dict) or len(as_json(parameters)) > MOST_PARAMETERS:
        raise JobError("Parameters are names with values, and at most 64 KB together.")
    if not isinstance(asked.get("share", False), bool):
        raise JobError("share is true or false.")
    return {
        "title": title.strip(),
        "pack": pack,
        "parameters": parameters,
        "shared": asked.get("share", False),
        "schedule": "",
        "time_zone": "",
        "retries": 0,
        "retry_minutes": 5,
        "late_after": 0,
        "notify": [],
        "follows": [],
    }


def check_app(name: str, asked: dict, team: Team, settings: Settings) -> dict:
    """The values to store for an app. Raises JobError."""
    found = check_served(name, asked, team, settings, "app")
    if not isinstance(asked.get("always_on", False), bool):
        raise JobError("always_on is true or false.")
    limits = team.jobs.apps
    if not limits.max_running:
        raise JobError("This team can't have live apps. An administrator can allow them.")
    if asked.get("always_on") and not limits.always_on:
        raise JobError("This team's apps stop when nobody uses them. An administrator can allow always_on.")
    return found | {"kind": APP, "ask": [], "always_on": asked.get("always_on", False)}


class Tickets:
    """What lets a reader's browser into an app.

    The app is shown in a frame that has no access to the reader's sign-in, so the address itself says who may come
    in. Each one is for one reader and one app. It stops working soon after they close the page.
    """

    def __init__(self, secret: bytes, clock=time.time):
        self._key = hmac.new(secret, b"statsforge-app-tickets", hashlib.sha256).digest()
        self.clock, self._began, self._used = clock, clock(), {}

    def give(self, reader: int, app: str) -> str:
        body = f"{reader}.{int(self.clock())}.{secrets.token_hex(8)}"
        ticket = f"{body}.{self._sign(body, app)}"
        self._used[ticket] = self.clock()
        return ticket

    def _sign(self, body: str, app: str) -> str:
        return hmac.new(self._key, f"{app} {body}".encode(), hashlib.sha256).hexdigest()

    def _reader(self, ticket: str, app: str) -> int | None:
        body, _, signature = ticket.rpartition(".")
        if not body or not hmac.compare_digest(signature.encode(), self._sign(body, app).encode()):
            return None
        reader, given, _ = body.split(".")
        return int(reader) if self.clock() - int(given) < LONGEST else None

    def renew(self, ticket: str, reader: int, app: str) -> str:
        """The same one while it can still be used, and otherwise a new one."""
        if self._reader(ticket, app) != reader:
            return self.give(reader, app)
        self._used[ticket] = self.clock()
        return ticket

    def reader(self, ticket: str, app: str) -> int | None:
        """Who it lets in, if anyone."""
        # After the hub has restarted, it doesn't know who was there. They have as long as anyone to say so.
        used = self._used.get(ticket, self._began)
        return self._reader(ticket, app) if self.clock() - used < READS_FOR else None

    def forget_old(self):
        self._used = {one: used for one, used in self._used.items() if self.clock() - used < READS_FOR}


class Apps:
    def __init__(self, scheduler, secret: bytes, clock=time.time):
        self.scheduler, self.store, self.clock = scheduler, scheduler.store, clock
        self.tickets = Tickets(secret, clock)
        self._read, self._wanted = {}, {}  # when somebody last used each app, and last asked for it
        self._accounts: dict[str, tuple] = {}  # what each team's account may see, for a minute

    # --- Who may open one ---------------------------------------------------------------

    async def needs(self, app: dict, team: Team) -> frozenset[str]:
        """The claims that a reader has to have. Raises JobAccessRefused if nobody can say."""
        run = self.running(app)
        if run and run["state"] != WAITING:  # it may hold something from when the account could see more
            return claims_needed(self.scheduler.settings, team, run["claims"])
        return claims_needed(self.scheduler.settings, team, await self.account_claims(team))

    async def account_claims(self, team: Team) -> frozenset[str]:
        """What the team's job account may see. Asked once a minute at most, however many people come."""
        found, until = self._accounts.get(team.key, (frozenset(), 0))
        if until < self.clock():
            groups = await self.scheduler.authenticator.job_groups(team)
            if not groups:
                raise JobAccessRefused("The team's job account has no entitlement for the team.")
            found = claims_in(groups)
            self._accounts[team.key] = found, self.clock() + 60
        return found

    async def may_open(self, app: dict, reader) -> bool:
        team = self.scheduler.teams().get(app["team"])
        if not app["enabled"] or not team or not team.jobs or not team.jobs.apps.max_running:
            return False
        if not reader.may_open(app | {"claims": frozenset()}):  # before asking anyone about the account
            return False
        return reader.may_open(app | {"claims": await self.needs(app, team)})

    def admit(self, app: dict, run: dict, ticket: str, user_of) -> bool:
        """Whether a browser may go on using an app. ``user_of`` finds a reader by the number in the ticket."""
        number, team = self.tickets.reader(ticket, app["id"]), self.scheduler.teams().get(app["team"])
        user = user_of(number) if number is not None else None
        if user is None or not team or not app["enabled"]:
            return False
        claims = claims_needed(self.scheduler.settings, team, run["claims"])
        return Reader.of(user).may_open(app | {"claims": claims})

    def teams_running(self) -> list[str]:
        return [run["team"] for run in self.store.active() if run["kind"] == APP and run["state"] != WAITING]

    def last_used(self, run: dict) -> float | None:
        return self._read.get(run["job_id"])

    # --- Starting one --------------------------------------------------------------------

    def running(self, app: dict) -> dict | None:
        return next((run for run in self.store.active() if run["job_id"] == app["id"]), None)

    def always_on(self, app: dict, team: Team) -> bool:
        return app["always_on"] and team.jobs.apps.always_on

    def rests(self, app: dict) -> float:
        """Seconds until an app may start again after it failed, so a broken one doesn't start all day."""
        failures, last = 0, None
        for run in self.store.runs(app["team"], app["name"], limit=8, kind=APP):
            if run["job_id"] != app["id"] or run["created"] < app["changed"] or run["state"] != FAILED:
                break
            if run["started"] and run["ended"] - run["started"] > STEADY:
                break
            failures, last = failures + 1, last or run["ended"]
        if not failures:
            return 0
        pause = min(LONGEST_REST, REST * 2 ** (failures - 1))
        return max(0, pause - (now() - last).total_seconds())

    def use(self, app: dict, reading: bool = True) -> tuple[str, dict | None]:
        """Someone has the app's page open. Starts the app if it isn't running, and says how far it is."""
        run, moment = self.running(app), self.clock()
        if reading:
            self._read[app["id"]] = self._wanted[app["id"]] = moment
        if run and run["created"] < app["changed"]:
            return "starting", None  # an earlier version, which is about to stop
        if run is None:
            if not reading:
                return "asleep", None
            if self.rests(app):
                return "failed", None
            run = self.start(app)
        if run["state"] == WAITING:
            return "full" if self._full(app["team"]) else "starting", run
        return "ready" if run["serving"] else "starting", run

    def start(self, app: dict) -> dict:
        run = self.store.add_run(self.store.job(app["team"], app["name"]), now(), counts=False)
        self.scheduler.look_now()
        return run

    def _full(self, team: str) -> bool:
        going = [run for run in self.store.active() if run["team"] == team and run["kind"] == APP]
        return sum(run["state"] != WAITING for run in going) >= self.scheduler.teams()[team].jobs.apps.max_running

    def address(self, app: dict, run: dict, ticket: str) -> str | None:
        """Where the frame finds the app, or None while JupyterHub doesn't know yet."""
        spawner = self.scheduler.spawner_of(run)
        if not spawner or not spawner.ready or not spawner.server:
            return None
        return posixpath.join(spawner.server.base_url, "statsforge/app", ticket, PurePosixPath(run["file"]).stem)

    # --- Looking after them --------------------------------------------------------------

    async def look(self):
        """Part of each round of the scheduler: stop what nobody uses or wants, and start what is always on."""
        self.tickets.forget_old()
        teams, active = self.scheduler.teams(), {}
        for run in self.store.active():
            if run["kind"] != APP:
                continue
            app, team = self.store.job(run["team"], run["job_name"]), teams.get(run["team"])
            state, why = self._ends(run, app, team)
            if state:
                await self.scheduler.finish(run, state, why)
                if app and app["enabled"] and run["created"] < app["changed"] and self._is_wanted(app):
                    self.start(app)
                continue
            active[run["job_id"]] = run
        for app in self.store.apps(teams):
            team = teams[app["team"]]
            if not team.jobs or app["id"] in active or not app["enabled"] or not self.always_on(app, team):
                continue
            if not self.running(app) and not self.rests(app):
                self.start(app)

    def _is_wanted(self, app: dict) -> bool:
        return self.clock() - self._wanted.get(app["id"], 0) < WANTED_FOR

    def _ends(self, run: dict, app: dict | None, team: Team | None) -> tuple[str, str]:
        if not app or app["id"] != run["job_id"] or not app["enabled"]:
            return STOPPED, "The app was taken down."
        if not team or not team.jobs or not team.jobs.apps.max_running:
            return STOPPED, "The team can't have live apps any more."
        if run["created"] < app["changed"]:
            return STOPPED, "A new version replaces it."
        always = self.always_on(app, team)
        if run["state"] == WAITING:
            new = now() - run["created"] < timedelta(seconds=WANTED_FOR)
            if new or always or self._is_wanted(app):
                return "", ""
            return STOPPED, "Nobody was waiting for it any more."
        if not run["serving"]:
            slow = now() - run["started"] > TO_ANSWER
            return (FAILED, "It didn't answer within 10 minutes. Its log may say why.") if slow else ("", "")
        # After the hub has restarted, it doesn't know when somebody last used it. Then it counts from now.
        quiet = self.clock() - self._read.setdefault(app["id"], self.clock())
        if not always and quiet > team.jobs.apps.idle_minutes * 60:
            return STOPPED, f"Nobody used it for {team.jobs.apps.idle_minutes:g} minutes."
        return "", ""


def state_of(run: dict | None) -> str:
    """For people: what an app is doing."""
    if run is None:
        return "asleep"
    if run["state"] == WAITING:
        return "waiting"
    return "running" if run["serving"] else "starting"
