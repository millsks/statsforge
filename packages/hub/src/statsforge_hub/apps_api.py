"""How sessions publish live apps, how people open them, and how an app asks who may come in.

The app is shown like a published page, in a sealed frame without the reader's sign-in. The frame's address holds a
ticket, and the session that runs the app asks here whether that still lets somebody in.
"""

import base64

from tornado import web

from .apps import Apps, check_app, state_of
from .claims import VIEWER, claims_in
from .job_access import JobAccessRefused, is_account
from .job_options import check_code
from .job_store import APP, now
from .jobs import JobError, may_see, run_behind, waits_for_approval
from .jobs_api import HIDDEN, JobAction, _Handler
from .pages_api import NOT_FOUND, _Shown
from .sealed import FRAME

SAID = {
    "starting": "The app is starting. This can take a minute.",
    "full": "Your app is waiting, because the team is already running as many apps as it may.",
    "failed": "The app couldn't start. Statsforge tries again in a few minutes. The team that made it can see why.",
    "asleep": "The app stopped, because nobody was using it. It starts again when you come back to this page.",
}


# --- From a session -----------------------------------------------------------------------


class _Apps(_Handler):
    """Forms are published in the same way, and their handlers only name what differs."""

    kind = APP
    readers = "Readers can open apps, but not publish or change them."
    differs = ("always_on",)

    @property
    def served(self) -> Apps:
        return self.scheduler.apps

    def check(self, name: str, body: dict, team) -> dict:
        return check_app(name, body, team, self.scheduler.settings)

    def state(self, app: dict) -> str:
        return state_of(self.served.running(app))

    def job(self, team, name) -> dict:
        found = self.store.job(team.key, name)
        if found and found["kind"] == self.kind:
            return found
        raise web.HTTPError(404, f"The team has no {self.kind} called {name!r}.")

    async def shown(self, app: dict, team) -> dict:
        kept = ("name", "title", "file", "pack", "parameters", "shared", "enabled", "author", "changed")
        more = ("release", "approved_by", "code_hash", "project", *self.differs)
        address = f"{self.scheduler.settings.hub['public_url'].rstrip('/')}/hub/{self.kind}s/{team.key}/{app['name']}"
        about = {name: app[name] for name in (*kept, *more)} | {"address": address}
        about |= {"state": self.state(app), "needs": [], "needs_approval_for": []}
        try:
            about["needs"] = sorted(await self.served.needs(app, team))
            about["needs_approval_for"] = sorted(waits_for_approval(app, await self.account_claims(team)))
        except JobAccessRefused, web.HTTPError:  # the list is still useful
            about["state"] = "the team's job account can't sign in"
        return about


class AllApps(_Apps):
    async def get(self):
        _, team, _ = self.person(write=False)
        found = [await self.shown(app, team) for app in self.store.apps([team.key], self.kind)]
        self.answer({f"{self.kind}s": found, "viewer": VIEWER})


class App(_Apps):
    async def get(self, name):
        """With the code, for someone who has to approve it."""
        _, team, _ = self.person(write=False)
        app = self.job(team, name)
        self.answer(await self.shown(app, team) | {"code": base64.b64encode(app["code"]).decode()})

    async def put(self, name):
        author, team, groups = self.person()
        existing, body = self._existing(team, name), self.get_json_body() or {}
        self._by_hand(team, existing)
        file, code, code_hash = self.code_in(body)
        # Publishing a new version doesn't change who may open it, or what it's called.
        kept = {"share": existing["shared"], "title": existing["title"]} if existing else {}
        body = kept | {option: value for option, value in body.items() if value is not None}
        try:
            check_code(file, code)
            values = self.check(name, body, team)
        except JobError as error:
            raise web.HTTPError(400, str(error)) from None
        await self.account_claims(team)  # says now if the account doesn't work
        values |= {"file": file, "code": code, "code_hash": code_hash, "author": author, "changed": now()}
        values |= {"covers": claims_in(groups), "approved_by": "", "approved_for": [], "enabled": True}
        if existing:
            self.store.change_job(existing["id"], **values)
        else:
            self.store.add_job(team=team.key, name=name, **values)
        self.audit(f"{self.kind}.publish", author, team, name, code=code_hash)
        if values["shared"] != bool(existing and existing["shared"]):
            self.audit(f"{self.kind}.share", author, team, name, shared=values["shared"])
        self.scheduler.look_now()  # an earlier version stops
        self.answer(await self.shown(self.job(team, name), team), 200 if existing else 201)

    async def patch(self, name):
        user, team, _ = self.person()
        app, shared = self.job(team, name), (self.get_json_body() or {}).get("share")
        self._by_hand(team, app)
        if not isinstance(shared, bool):
            raise web.HTTPError(400, "share is true or false.")
        if app["shared"] != shared:
            self.store.change_job(app["id"], shared=shared)
            self.audit(f"{self.kind}.share", user, team, name, shared=shared)
        self.answer(await self.shown(self.job(team, name), team))

    async def delete(self, name):
        user, team, _ = self.person()
        app = self.job(team, name)
        await take_down(self.scheduler, app, user)
        self.audit(f"{self.kind}.take-down", user, team, name)
        self.answer({"release": app["release"]})


async def take_down(scheduler, app: dict, user: str):
    """One from a release stays in the list, or the next release would put it back without anyone deciding that."""
    if app["release_id"]:
        scheduler.store.change_job(app["id"], enabled=False)
    else:
        scheduler.store.delete_job(app["id"])
    for run in [run for run in scheduler.store.active() if run["job_id"] == app["id"]]:
        await scheduler.stop(run, user)


class AppAction(_Apps, JobAction):
    async def post(self, name, action):
        user, team, groups = self.person()
        app = self.job(team, name)
        if action == "approve":
            await self._approve(user, team, groups, app)
        else:
            self.store.change_job(app["id"], enabled=True)
        self.audit(f"{self.kind}.{action}", user, team, name)
        self.answer(await self.shown(self.job(team, name), team))


class AppLog(_Apps):
    def get(self, name):
        _, team, groups = self.person(write=False)
        app = self.job(team, name)
        runs = [run for run in self.store.runs(team.key, name, limit=50, kind=self.kind) if run["job_id"] == app["id"]]
        if asked := self.get_query_argument("run", ""):
            runs = [run for run in runs if run["id"] == asked]
        if not runs:
            self.answer({"log": "", "state": "", "reason": "", "started": None})
            return
        run = self.store.run(runs[0]["id"])
        about = {key: run[key] for key in ("state", "reason", "started")}
        self.answer(about | {"log": run["log"] if may_see(run, groups) else HIDDEN})


class Admit(_Handler):
    """For the session that runs an app: whether a browser may come in, and may stay."""

    def post(self):
        user, server, key = self.session()
        run = self.store.run(run_behind(server)) if is_account(user.name) else None
        app = self.store.job(key, run["job_name"]) if run and run["team"] == key and run["kind"] == APP else None
        if not app or app["id"] != run["job_id"]:
            raise web.HTTPError(403, "This session runs no app.")
        ticket = str((self.get_json_body() or {}).get("ticket", ""))
        self.answer({"welcome": self.scheduler.apps.admit(app, run, ticket, self._reader)})

    def _reader(self, number: int):
        try:
            return self.users[number]
        except KeyError:
            return None


# --- In the browser ------------------------------------------------------------------------


class _Opened(_Shown):
    """``scheduler`` has the apps and forms. The rest is as for finished pages."""

    kind = APP

    def initialize(self, scheduler, pages):
        super().initialize(scheduler, pages)
        self.scheduler, self.store, self.apps, self.forms = scheduler, scheduler.store, scheduler.apps, scheduler.forms

    @property
    def place(self) -> str:
        return f"{self.hub.base_url}{self.kind}s"

    async def find_app(self, team: str, name: str) -> dict:
        app, served = self.store.job(team, name), self.apps if self.kind == APP else self.forms
        try:
            if app and app["kind"] == self.kind and await served.may_open(app, self.reader):
                return app
        except (JobAccessRefused, web.HTTPError) as error:
            self.log.warning("Nobody can open the %s %s of %s: %s", self.kind, name, team, error)
            why = f"The team's job account can't sign in, so its {self.kind}s can't open now."
            raise web.HTTPError(503, why) from None
        raise web.HTTPError(404, NOT_FOUND.replace("page", self.kind))


class ShowApp(_Opened):
    @web.authenticated
    async def get(self, team, name):
        app = await self.find_app(team, name)
        self.audit("app.open", app)
        about = {"app": app, "team": self.statsforge.team(team), "place": self.place, "frame": FRAME}
        about |= {"pages": f"{self.hub.base_url}pages", "may_take_down": self.may_take_down(team), "said": SAID}
        self.set_header("Cache-Control", "no-store")
        self.set_header("Content-Security-Policy", f"{self.content_security_policy}; frame-src 'self'")
        self.finish(await self.render_template("app_shown.html", **about))


class UseApp(_Opened):
    """The page around an app asks this every few seconds. It starts the app, and keeps the reader's ticket alive."""

    @web.authenticated
    async def post(self, team, name):
        app, reading = await self.find_app(team, name), self.get_body_argument("hidden", "") != "1"
        state, run = self.apps.use(app, reading)
        answer = {"state": state}
        if state == "ready":
            ticket = self.apps.tickets.renew(self.get_body_argument("ticket", ""), self.current_user.id, app["id"])
            if address := self.apps.address(app, run, ticket):
                answer |= {"ticket": ticket, "address": address, "run": run["id"]}
            else:
                answer = {"state": "starting"}
        self.set_header("Cache-Control", "no-store")
        self.finish(answer)


class TakeDownApp(_Opened):
    @web.authenticated
    async def post(self, team, name):
        app = self.store.job(team, name)
        if app is None or app["kind"] != self.kind or not self.may_take_down(team):
            raise web.HTTPError(404, NOT_FOUND.replace("page", self.kind))
        await take_down(self.scheduler, app, self.current_user.name)
        self.audit(f"{self.kind}.take-down", app)
        platform = self.get_body_argument("back", "") == "platform"
        self.redirect(f"{self.hub.base_url}{'platform/pages' if platform else 'pages'}")


def handlers(scheduler, pages) -> list:
    about = {"scheduler": scheduler}
    readers = about | {"pages": pages}
    app, api = "/apps/([a-z0-9-]+/[a-z0-9-]+)/([a-z0-9-]+)", "/api/statsforge/apps"
    return [
        (api, AllApps, about),
        (f"{api}/([a-z0-9-]+)", App, about),
        (f"{api}/([a-z0-9-]+)/(approve|put-back)", AppAction, about),
        (f"{api}/([a-z0-9-]+)/log", AppLog, about),
        ("/api/statsforge/own-app/admit", Admit, about),
        (app, ShowApp, readers),
        (f"{app}/use", UseApp, readers),
        (f"{app}/take-down", TakeDownApp, readers),
    ]
