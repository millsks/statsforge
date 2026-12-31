"""How sessions and jobs publish pages, and how people open them.

A page is HTML that someone on a team made, and it can hold programs. So it is shown in a frame without the reader's
sign-in, without a network, and without anything from other addresses. See ``sealed.py``.
"""

import base64
import binascii
import gzip

from jupyterhub.handlers.base import BaseHandler
from tornado import web

from . import audit
from .claims import PLATFORM_GROUP, VIEWER, is_slug
from .job_access import is_account
from .jobs import SERVER, claims_in
from .jobs_api import _Handler
from .launch import has_write_role
from .pages import LONGEST_TITLE, PageRefused, PageStore, Reader, claims_needed
from .sealed import FRAME, SEALED

NOT_FOUND = "There is no such page, or you can't open it. Ask the team that sent you here."


# --- From a session -----------------------------------------------------------------------


class _Pages(_Handler):
    def initialize(self, scheduler, pages: PageStore):
        super().initialize(scheduler)
        self.pages = pages

    def member(self, write: bool = True):
        """The person or job behind the request, the team, and the run if it is a job."""
        user, server, key = self.session()
        groups, team = {group.name for group in user.groups}, self.scheduler.settings.team(key)
        if team is None or key not in groups:
            raise web.HTTPError(403, "You no longer have access to this team.")
        if write and not has_write_role(key, groups):
            raise web.HTTPError(403, "Readers can open pages, but not publish or change them.")
        run = self.store.run(server.removeprefix(SERVER)) if is_account(user.name) else None
        if is_account(user.name) and (run is None or run["team"] != key):
            raise web.HTTPError(403, "This session has no job to run.")
        return user, team, run, groups

    def shown(self, page: dict) -> dict:
        kept = ("name", "title", "shared", "published_by", "job", "created", "updated", "version", "size")
        address = f"{self.scheduler.settings.hub['public_url'].rstrip('/')}/hub/pages/{page['team']}/{page['name']}"
        return {name: page[name] for name in kept} | {"address": address, "needs": sorted(page["claims"])}

    def page(self, team, name) -> dict:
        if found := self.pages.about(team.key, name):
            return found
        raise web.HTTPError(404, f"The team has no page called {name!r}.")


class Pages(_Pages):
    def get(self):
        _, team, _, _ = self.member(write=False)
        self.answer({"pages": [self.shown(page) for page in self.pages.of([team.key])], "viewer": VIEWER})

    def post(self):
        user, team, run, groups = self.member()
        if run and run["repeat_of"]:
            raise web.HTTPError(409, "A repeated run only compares, so it publishes nothing.")
        body = self.get_json_body() or {}
        name, title, shared = body.get("name"), str(body.get("title") or "").strip(), body.get("share")
        if not is_slug(name):
            raise web.HTTPError(
                400, "Use a name in lowercase letters, numbers and single hyphens, such as daily-sales."
            )
        if not title or len(title) > LONGEST_TITLE:
            raise web.HTTPError(400, f"Give the page a title of up to {LONGEST_TITLE} characters.")
        if shared is not None and not isinstance(shared, bool):
            raise web.HTTPError(400, "share is true or false.")
        claims = claims_needed(self.scheduler.settings, team, run["claims"] if run else claims_in(groups))
        by = {"published_by": run["author"] if run else user.name, "job": run["job_name"] if run else ""}
        before = self.pages.about(team.key, name)
        try:
            content = base64.b64decode(body.get("content") or "", validate=True)
            about = {"title": title, "claims": claims, "shared": shared, "run": run["id"] if run else "", **by}
            page = self.pages.publish(team.key, name, content, **about)
        except binascii.Error, TypeError:
            raise web.HTTPError(400, "That isn't a page.") from None
        except PageRefused as error:
            raise web.HTTPError(400, str(error)) from None
        about = {"version": page["version"], "fingerprint": page["fingerprint"]}
        self.audit("page.publish", user.name, team, name, **about, **({"run": run["id"]} if run else {}))
        if page["shared"] != bool(before and before["shared"]):
            self.audit("page.share", user.name, team, name, shared=page["shared"])
        self.answer(self.shown(page))


class Page(_Pages):
    def person(self):
        """A job refreshes its pages. Who may see them, and whether they stay, is for people to say."""
        user, team, run, _ = self.member()
        if run:
            raise web.HTTPError(403, "A job can publish a page, but not change or take down others.")
        return user, team

    def patch(self, name):
        user, team = self.person()
        shared = (self.get_json_body() or {}).get("share")
        if not isinstance(shared, bool):
            raise web.HTTPError(400, "share is true or false.")
        if self.page(team, name)["shared"] != shared:
            self.pages.share(team.key, name, shared)
            self.audit("page.share", user.name, team, name, shared=shared)
        self.answer(self.shown(self.page(team, name)))

    def delete(self, name):
        user, team = self.person()
        self.page(team, name)
        self.pages.take_down(team.key, name)
        self.audit("page.take-down", user.name, team, name)
        self.answer({})


# --- In the browser ------------------------------------------------------------------------


class _Shown(BaseHandler):
    def initialize(self, scheduler, pages: PageStore):
        self.statsforge, self.pages = scheduler.settings.current, pages

    async def prepare(self):
        self.traced = True
        audit.begin(self.request.headers.get("traceparent"))
        await super().prepare()

    @property
    def place(self) -> str:
        return f"{self.hub.base_url}pages"

    @property
    def reader(self) -> Reader:
        return Reader.of(self.current_user)

    def find(self, team: str, name: str) -> dict:
        """The same answer for a page that isn't there and one that isn't for them."""
        page = self.pages.about(team, name)
        if page is None or self.statsforge.team(team) is None or not self.reader.may_open(page):
            raise web.HTTPError(404, NOT_FOUND)
        return page

    def may_take_down(self, team: str) -> bool:
        groups = self.reader.groups
        return has_write_role(team, groups) or PLATFORM_GROUP in groups

    def audit(self, event: str, page: dict, **more):
        address = self.request.remote_ip or ""
        audit.write(event, self.current_user.name, page["team"], target=page["name"], address=address, **more)


class Overview(_Shown):
    @web.authenticated
    async def get(self):
        reader, teams = self.reader, []
        keys = sorted(key for key in reader.teams if self.statsforge.team(key))
        for key in keys:
            found = [page for page in self.pages.of([key]) if reader.may_open(page)]
            if found:
                teams.append({"about": self.statsforge.team(key), "pages": found})
        self.set_header("Cache-Control", "no-store")
        self.finish(await self.render_template("pages.html", teams=teams, place=self.place))


class Show(_Shown):
    @web.authenticated
    async def get(self, team, name):
        page = self.find(team, name)
        self.audit("page.view", page, version=page["version"])
        about = {"page": page, "team": self.statsforge.team(team), "place": self.place, "frame": FRAME}
        about["may_take_down"] = self.may_take_down(team)
        self.set_header("Cache-Control", "no-store")
        # Whatever the page does, the frame only ever shows something from here.
        self.set_header("Content-Security-Policy", f"{self.content_security_policy}; frame-src 'self'")
        self.finish(await self.render_template("page_shown.html", **about))


class Content(_Shown):
    @web.authenticated
    async def get(self, team, name, version):
        if self.request.headers.get("Sec-Fetch-Dest", "iframe") != "iframe":
            self.redirect(f"{self.place}/{team}/{name}")  # outside its frame, it could lead people somewhere else
            return
        page = self.find(team, name)
        content = self.pages.content(team, name, int(version)) if page["version"] == int(version) else None
        if content is None:
            raise web.HTTPError(404, "The page has just been updated. Open it again.")
        self.set_header("Content-Security-Policy", SEALED)
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.set_header("X-Content-Type-Options", "nosniff")
        self.set_header("Referrer-Policy", "no-referrer")
        if "gzip" in self.request.headers.get("Accept-Encoding", ""):
            self.set_header("Content-Encoding", "gzip")
            self.finish(content)
        else:
            self.finish(gzip.decompress(content))


class TakeDown(_Shown):
    @web.authenticated
    async def post(self, team, name):
        page = self.pages.about(team, name)
        if page is None or not self.may_take_down(team):
            raise web.HTTPError(404, NOT_FOUND)
        self.pages.take_down(team, name)
        self.audit("page.take-down", page)
        self.redirect(
            self.get_body_argument("back", "") == "platform" and f"{self.hub.base_url}platform/pages" or self.place
        )


def handlers(scheduler, pages: PageStore) -> list:
    about = {"scheduler": scheduler, "pages": pages}
    page = "/pages/([a-z0-9-]+/[a-z0-9-]+)/([a-z0-9-]+)"
    return [
        ("/api/statsforge/pages", Pages, about),
        ("/api/statsforge/pages/([a-z0-9-]+)", Page, about),
        ("/pages", Overview, about),
        (page, Show, about),
        (f"{page}/content/([0-9]+)", Content, about),
        (f"{page}/take-down", TakeDown, about),
    ]
