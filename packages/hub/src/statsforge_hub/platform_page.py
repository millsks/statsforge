"""The page for administrators: who is running what, and how teams, packs and sources are set up.

Someone with the platform's own claim sees everything. An admin of a team sees that team. It changes nothing in the
settings, which come from a file that a company reviews in Git. The only thing people can do here is stop something.
"""

from datetime import UTC, datetime
from importlib.metadata import version

from jupyterhub.handlers.base import BaseHandler
from tornado import web

from . import audit
from .apps import state_of
from .claims import PLATFORM_GROUP
from .job_access import is_account
from .job_store import APP, FORM
from .settings import DataRule, Settings, Team, amount, storage_folder
from .usage import size

SECTIONS = {
    "now": "Running now",
    "usage": "Usage",
    "teams": "Teams",
    "pages": "Pages",
    "packages": "Packs and packages",
    "rules": "Data rules",
}
PERIODS = {1: "Today", 7: "7 days", 30: "30 days", 90: "90 days", 365: "12 months"}


def names(groups) -> set[str]:
    return {getattr(group, "name", group) for group in groups}


def may_look(user) -> bool:
    """For the link at the top of every page."""
    groups = names(user.groups) if user else set()
    return PLATFORM_GROUP in groups or any(group.endswith(":admin") and "/" in group for group in groups)


class Seen:
    """What one administrator may see."""

    def __init__(self, settings: Settings, groups):
        groups = names(groups)
        self.settings, self.everything = settings, PLATFORM_GROUP in groups
        self.teams = {
            team.key: team
            for organization in settings.organizations.values()
            for team in organization.teams.values()
            if self.everything or f"{team.key}:admin" in groups
        }

    def organizations(self) -> list[dict]:
        found = []
        for organization in self.settings.organizations.values():
            teams = [team for team in organization.teams.values() if team.key in self.teams]
            if teams:
                packs = [self.settings.packs[name] for name in organization.packs]
                found.append({"about": organization, "teams": [self._team(team) for team in teams], "packs": packs})
        return found

    def _team(self, team: Team) -> dict:
        return {
            "about": team,
            "libraries": [_library(name, library) for name, library in sorted(team.libraries.items())],
            "sources": sorted(name for name, source in self.settings.sources.items() if source.open_to(team.key)),
            "rules": sorted(rule.name for rule in self.settings.rules if _is_about(rule, team)),
            "keeps": _keeps(team),
        }

    def packs(self) -> list:
        """With a team in mind, only those that its organization has."""
        ours = {name for one in self.organizations() for name in one["about"].packs}
        return [pack for name, pack in self.settings.packs.items() if self.everything or name in ours]

    def sources(self) -> list[dict]:
        return [
            {"about": source, "teams": sorted(source.teams) or ["Everyone"]}
            for source in self.settings.sources.values()
            if self.everything or any(source.open_to(team) for team in self.teams)
        ]

    def rules(self) -> list[DataRule]:
        teams = self.teams.values()
        return [rule for rule in self.settings.rules if self.everything or any(_is_about(rule, one) for one in teams)]

    def shared(self) -> list[dict]:
        """Packages of one team that others may use."""
        rules = self.settings.team_packages.get("share", ())
        return [rule for rule in rules if self.everything or rule["team"] in self.teams]


def _library(name: str, library: dict) -> dict:
    kinds = {"postgres": "PostgreSQL", "s3": "Object storage", "sas": "SAS files"}
    if library["kind"] == "postgres":
        place = f"schema {library['schema']}"
    elif library["kind"] == "s3":
        place = storage_folder(library)
    else:
        place = library.get("path") or library.get("claim") or ""
    only_read = library["kind"] == "sas" or library.get("access", "write") != "write"
    access = "Read" if only_read else "Read and save"
    return {"name": name, "kind": kinds[library["kind"]], "place": place, "access": access}


def _is_about(rule: DataRule, team: Team) -> bool:
    return any(one.get("schema") == rule.schema for one in team.libraries.values())


def _keeps(team: Team) -> list[str]:
    """Only what isn't the usual."""
    kept = {
        "Records of results": team.history_days,
        "Copies of what jobs read": team.keep_inputs_days,
        "Packages of jobs": team.keep_packages_days,
    }
    return [f"{what}: {days:g} days" for what, days in kept.items() if days]


def ago(moment: datetime | None, now: datetime) -> str:
    if moment is None:
        return ""
    minutes = max(0, int((now - moment.replace(tzinfo=UTC)).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours < 48 else f"{hours // 24} days"


def sessions(users, seen: Seen, now: datetime) -> list[dict]:
    """People's sessions. Those of jobs show as runs."""
    found = []
    for user in list(users.values()):
        for name, spawner in [] if is_account(user.name) else list(user.spawners.items()):
            options = spawner.user_options or {}
            if not spawner.active or options.get("team") not in seen.teams:
                continue
            team, row = seen.teams[options["team"]], spawner.orm_spawner
            state = "Stopping" if spawner.pending == "stop" else "Starting" if not spawner.ready else "Running"
            found.append(
                {
                    "person": user.name,
                    "name": name,
                    "team": team,
                    "pack": options.get("pack", ""),
                    "state": state,
                    "running": ago(row.started, now),
                    "quiet": ago(row.last_activity, now),
                    "started": row.started.isoformat() if row.started else "",
                    "writes": getattr(spawner, "can_write", None) is not False,
                }
            )
    return sorted(found, key=lambda one: (one["team"].key, one["person"], one["name"]))


class _Page(BaseHandler):
    def initialize(self, scheduler):
        self.scheduler, self.store, self.statsforge = scheduler, scheduler.store, scheduler.settings.current

    async def prepare(self):
        self.traced = True
        audit.begin(self.request.headers.get("traceparent"))
        await super().prepare()

    @property
    def place(self) -> str:
        return f"{self.hub.base_url}platform"

    def seen(self) -> Seen:
        if not may_look(self.current_user):
            raise web.HTTPError(403, "Only administrators can see this page.")
        return Seen(self.statsforge, self.current_user.groups)

    def runs(self, seen: Seen, now: datetime) -> list[dict]:
        found = [run for run in self.store.active() if run["team"] in seen.teams]
        times = [{"running": ago(run["started"], now), "since": ago(run["due"], now)} for run in found]
        titles = [{"title": seen.teams[run["team"]].title} for run in found]
        return [run | time | title for run, time, title in zip(found, times, titles, strict=True)]

    def apps(self, runs: list[dict], now: datetime) -> list[dict]:
        found = []
        for run in runs:
            app, used = self.store.job(run["team"], run["job_name"]), self.scheduler.apps.last_used(run)
            title = app["title"] if app else run["job_name"]
            quiet = ago(datetime.fromtimestamp(used, UTC).replace(tzinfo=None), now) if used else ""
            found.append(run | {"app": title, "doing": state_of(run), "quiet": quiet})
        return found


class Look(_Page):
    @web.authenticated
    async def get(self, section="now"):
        seen, now = self.seen(), datetime.now(UTC)
        about = {"seen": seen, "section": section, "sections": SECTIONS, "place": self.place}
        if section == "now":
            open_sessions = sessions(self.users, seen, now)
            counts = {team: sum(one["team"].key == team for one in open_sessions) for team in seen.teams}
            runs = self.runs(seen, now)
            about |= {"sessions": open_sessions, "counts": counts, "runs": [run for run in runs if run["kind"] != APP]}
            about["apps"] = self.apps([run for run in runs if run["kind"] == APP], now)
            about["said"] = {"session": "The session is stopping.", "run": "The run was stopped."}.get(
                self.get_query_argument("stopped", "")
            )
        if section == "pages":
            about["pages"] = self.scheduler.pages.of(seen.teams)
            about["apps"] = [*self.store.apps(seen.teams), *self.store.apps(seen.teams, FORM)]
        if section == "usage":
            usage, days = self.scheduler.usage, self.days()
            about |= {
                "days": days,
                "periods": PERIODS,
                "size": size,
                "amount": amount,
                "usage": self.used(seen, usage, days),
            }
        if seen.everything:
            settings = self.statsforge
            about["platform"] = {
                "Environment": settings.hub["environment"],
                "Version": version("statsforge-hub"),
                "Settings file": settings.fingerprint[:12],
            }
            about["problem"] = getattr(self.scheduler.settings, "problem", "")
        self.set_header("Cache-Control", "no-store")
        self.finish(await self.render_template("platform.html", **about))

    def days(self) -> int:
        given = self.get_query_argument("days", "30")
        return int(given) if given.isdecimal() and int(given) in PERIODS else 30

    @staticmethod
    def used(seen: Seen, usage, days: int) -> list[dict]:
        found = []
        for organization in seen.organizations():
            teams = [team["about"] for team in organization["teams"]]
            each = [{"about": team, "used": usage.of([team.key], days)} for team in teams]
            whole = usage.of([team.key for team in teams], days) if len(teams) > 1 else None
            found.append({"about": organization["about"], "teams": each, "whole": whole})
        return found


class Download(Look):
    """The same by day, for a spreadsheet."""

    @web.authenticated
    async def get(self):
        content = self.scheduler.usage.as_csv(self.seen().teams, self.days())
        self.set_header("Content-Type", "text/csv; charset=utf-8")
        self.set_header("Content-Disposition", 'attachment; filename="statsforge-usage.csv"')
        self.set_header("Cache-Control", "no-store")
        self.finish(content)


class StopSession(_Page):
    @web.authenticated
    async def post(self):
        seen = self.seen()
        person, name = self.get_body_argument("person"), self.get_body_argument("name", "")
        found = [
            one
            for one in sessions(self.users, seen, datetime.now(UTC))
            # Not one that has started since they looked.
            if (one["person"], one["name"], one["started"]) == (person, name, self.get_body_argument("started"))
        ]
        if not found:
            raise web.HTTPError(404, "This session has already ended, or isn't one of yours to stop.")
        user = self.find_user(person)
        if user.spawners[name].ready:
            self.authenticator.stop_session(user, name, "An administrator stopped it.", by=self.current_user.name)
        self.redirect(f"{self.place}?stopped=session")


class StopRun(_Page):
    @web.authenticated
    async def post(self, run_id):
        seen, run = self.seen(), self.store.run(run_id)
        if not run or run["team"] not in seen.teams:
            raise web.HTTPError(404, "There is no such run.")
        if not await self.scheduler.stop(run, self.current_user.name):
            raise web.HTTPError(409, "The run has already ended.")
        self.redirect(f"{self.place}?stopped=run")


def handlers(scheduler) -> list:
    about = {"scheduler": scheduler}
    return [
        ("/platform", Look, about),
        ("/platform/(usage|teams|pages|packages|rules)", Look, about),
        ("/platform/usage.csv", Download, about),
        ("/platform/stop-session", StopSession, about),
        ("/platform/stop-run/([0-9a-f]+)", StopRun, about),
    ]
