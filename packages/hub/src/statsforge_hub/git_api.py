"""The page where people connect their Git account, and what the package gateway and sessions ask about it."""

import json
from urllib.parse import urlsplit

from jupyterhub.apihandlers.base import APIHandler
from jupyterhub.handlers.base import BaseHandler
from tornado import web

from . import audit
from .git_accounts import GitAccounts, GitRefused, GitUnavailable, valid_token
from .jobs_api import _Handler
from .settings import GitServer

COOKIE = "statsforge-git"
GATEWAY = "data-gateway"  # both gateways sign in to the hub as this
AWAY = "The Git server isn't answering. Try again shortly."


class _Page(BaseHandler):
    def initialize(self, accounts: GitAccounts):
        self.accounts, self.statsforge = accounts, accounts.settings.current

    @property
    def place(self) -> str:
        return f"{self.hub.base_url}git"

    def servers(self) -> dict[str, tuple[GitServer, dict[str, tuple]]]:
        """The servers that this person's teams use, and which places each team may reach there."""
        found = {}
        teams = (self.statsforge.team(group.name) for group in self.current_user.groups)
        for team in sorted((team for team in teams if team), key=lambda team: team.title):
            for name, places in team.git.items():
                found.setdefault(name, (self.statsforge.git_servers[name], {}))[1][team.title] = places
        return found

    def server(self, name: str) -> GitServer:
        servers = self.servers()
        if name not in servers:
            raise web.HTTPError(404, "None of your teams use this Git server.")
        return servers[name][0]

    async def show(self, problem: str = "", done: str = ""):
        connected = self.accounts.of(self.current_user.name)
        servers = [
            {"about": server, "host": urlsplit(server.url).netloc, "teams": teams, "account": connected.get(name)}
            for name, (server, teams) in self.servers().items()
        ]
        self.set_header("Cache-Control", "no-store")
        self.finish(await self.render_template("git.html", servers=servers, problem=problem, done=done))

    def audit(self, event: str, server: GitServer, **more):
        address = self.request.remote_ip or ""
        audit.write(event, self.current_user.name, target=server.name, address=address, **more)


class Overview(_Page):
    @web.authenticated
    async def get(self):
        await self.show()


class Connect(_Page):
    @web.authenticated
    async def post(self, name):
        server = self.server(name)
        if not server.client_id:
            raise web.HTTPError(404, "This server takes personal tokens.")
        started = self.accounts.begin()
        self.set_secure_cookie(
            COOKIE,
            json.dumps(started | {"server": name, "person": self.current_user.name}),
            expires_days=None,
            max_age=900,
            path=self.place,
            httponly=True,
            samesite="Lax",  # GitHub sends people back here from its own site
            secure=self.accounts.callback.startswith("https://"),
        )
        self.redirect(self.accounts.address(server, started, self.accounts.callback))


class Callback(_Page):
    @web.authenticated
    async def get(self):
        started = json.loads(self.get_secure_cookie(COOKIE, max_age_days=1) or b"{}")
        self.clear_cookie(COOKIE, path=self.place)
        # Someone else's answer from GitHub must not connect their account to this person.
        if (
            not started
            or self.get_argument("state", "") != started["state"]
            or started["person"] != self.current_user.name
        ):
            self.set_status(400)
            return await self.show(problem="That took too long, or was started somewhere else. Try again.")
        server = self.server(started["server"])
        if not (code := self.get_argument("code", "")):
            return await self.show(problem="You didn't allow it, so nothing is connected.")
        try:
            login = await self.accounts.finish(self.current_user.name, server, code, started, self.accounts.callback)
        except GitRefused as error:
            return await self.show(problem=str(error))
        except GitUnavailable as error:
            self.log.warning("Can't connect an account at %s: %s", server.url, error)
            return await self.show(problem=AWAY)
        self.audit("git.connect", server, account=login)
        return self.redirect(self.place)


class SaveToken(_Page):
    @web.authenticated
    async def post(self, name):
        server = self.server(name)
        if server.client_id:
            raise web.HTTPError(404, "This server doesn't take personal tokens.")
        username, email = (self.get_body_argument(key, "").strip()[:255] for key in ("username", "email"))
        token = self.get_body_argument("token", "").strip()
        if not valid_token(token) or any(not one.isprintable() or ":" in one for one in (username, email)):
            return await self.show(problem="That isn't a token. Copy all of it, and nothing else.")
        await self.accounts.save_token(self.current_user.name, server, username, token, email)
        self.audit("git.connect", server, account=username)
        return self.redirect(self.place)


class Disconnect(_Page):
    @web.authenticated
    async def post(self, name):
        server = self.statsforge.git_servers.get(name)
        if server:  # also after a team has lost the server
            await self.accounts.forget(self.current_user.name, server)
            self.audit("git.disconnect", server)
        self.redirect(self.place)


class ForGateway(APIHandler):
    """Gives the gateway a person's token. It has already checked their session, team and repository."""

    def initialize(self, accounts: GitAccounts):
        self.accounts = accounts

    async def get(self, name):
        caller = self.current_user
        if getattr(caller, "kind", "") != "service" or caller.name != GATEWAY:
            raise web.HTTPError(403, "Only the package gateway can ask for this.")
        server = self.accounts.settings.git_servers.get(name)
        if not server:
            raise web.HTTPError(404, "No such Git server.")
        self.set_header("Cache-Control", "no-store")
        try:
            found = await self.accounts.token(
                self.get_argument("person"), server, self.get_argument("renew", "") == "1"
            )
        except GitRefused as error:
            raise web.HTTPError(409, str(error)) from None
        except GitUnavailable as error:
            self.log.warning("Can't renew an account at %s: %s", server.url, error)
            raise web.HTTPError(503, AWAY) from None
        self.finish(found)


class ForSession(_Handler):
    """Tells a session whose name to put on commits."""

    def initialize(self, scheduler, accounts: GitAccounts):
        super().initialize(scheduler)
        self.accounts = accounts

    def get(self):
        user, _, _ = self.session()
        self.answer({"accounts": self.accounts.of(user.name)})


def handlers(accounts: GitAccounts, scheduler) -> list:
    page, name = {"accounts": accounts}, "([a-z0-9-]+)"
    return [
        ("/git", Overview, page),
        ("/git/callback", Callback, page),
        (f"/git/{name}/connect", Connect, page),
        (f"/git/{name}/token", SaveToken, page),
        (f"/git/{name}/disconnect", Disconnect, page),
        (f"/api/statsforge/git/{name}/token", ForGateway, page),
        ("/api/statsforge/git", ForSession, page | {"scheduler": scheduler}),
    ]
