"""How a pipeline sends a release, and how people look at one, approve it or go back to an earlier one."""

import base64
import re

from tornado import web

from . import audit
from .claims import is_slug
from .job_access import JobAccessRefused
from .job_callers import Known, _Caller
from .job_releases import LIVE, REJECTED, REPLACED, WAITING, apply, label, plan, same_person
from .job_store import now
from .jobs import JobError, claims_in
from .jobs_api import _Handler
from .sbom_api import look_at_release


def _shown(release: dict) -> dict:
    kept = ("id", "name", "number", "commit", "version", "source", "author", "sent_by", "created", "state")
    more = ("approved_by", "decided", "about")
    return {name: release[name] for name in (*kept, *more)} | {"release": label(release)}


class _Releases:
    emails_of = staticmethod(lambda user: frozenset())  # what the Git server knows them by

    """What a pipeline and a person can both do."""

    def _use(self, release, team, by: str, event: str):
        try:
            apply(release, team, self.scheduler.settings, self.store)
        except JobError as error:
            raise web.HTTPError(409, str(error)) from None
        self.audit(event, by, team, label(release), commit=release["commit"])
        self.scheduler.look_now()

    def go_back(self, team, name: str, number, by: str):
        """Use an earlier release again. It was allowed before, so it needs no approval in the middle of the night."""
        found = self.store.releases(team.key, name)
        if not found:
            raise web.HTTPError(404, f"No release called {name!r}.")
        earlier = [one for one in found if one["state"] == REPLACED]
        if number is None:
            live = max((one["number"] for one in found if one["state"] == LIVE), default=0)
            earlier = [one for one in earlier if one["number"] < live]
        else:
            earlier = [one for one in earlier if one["number"] == number]
        if not earlier:
            raise web.HTTPError(409, "There is no such release that was in use before.")
        release = self.store.release(max(earlier, key=lambda one: one["number"])["id"])
        self._use(release, team, by, "release.rollback")
        self.answer(_shown(self.store.release(release["id"])))


def _number(body: dict):
    number = body.get("number")
    if number is not None and (isinstance(number, bool) or not isinstance(number, int)):
        raise web.HTTPError(400, "number is the number of a release.")
    return number


class SendRelease(_Releases, _Caller):
    clients = "releasers"
    sboms = None

    async def post(self, organization, team):
        client, team, groups = await self.caller(organization, team)
        body, settings = self.get_json_body() or {}, self.scheduler.settings
        here = settings.hub["environment"]
        if body.get("environment") != here:
            raise web.HTTPError(409, f"This is {here!r}, and the release is meant for {body.get('environment')!r}.")
        commit, version, source = (str(body.get(name) or "") for name in ("commit", "version", "source"))
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit) or len(version) > 100 or len(source) > 500:
            raise web.HTTPError(400, "Name the commit, and a version and a source if you like.")
        try:
            bundle = base64.b64decode(str(body.get("bundle") or ""), validate=True)
            found = plan(bundle, team, settings, self.store)
        except ValueError as error:  # also text that isn't base64
            raise web.HTTPError(400, str(error)) from None
        refused = await self.look_at_packages(bundle, found)
        if body.get("check") is True:
            self.answer({"state": "checked", "about": found.about, "name": found.name})
            return
        if refused:
            self.audited = True
            why = " ".join(refused)
            self.audit("release.send", client, team, found.name, commit=commit, result=audit.REFUSED, reason=why)
            raise web.HTTPError(409, f"This environment refuses the release. {' '.join(refused)}")
        try:
            account = claims_in(await self.scheduler.authenticator.job_groups(team))
        except JobAccessRefused as error:
            raise web.HTTPError(409, str(error)) from None
        covers = claims_in(groups)
        # A pipeline that lost the answer sends it again.
        last = next(iter(self.store.releases(team.key, found.name)), None)
        if last and last["state"] in (LIVE, WAITING) and self.store.release(last["id"])["bundle"] == bundle:
            self.answer(_shown(last))
            return
        release = self.store.add_release(
            team=team.key,
            name=found.name,
            commit=commit,
            version=version,
            source=source,
            author=str(body.get("author") or "")[:255],
            sent_by=client,
            bundle=bundle,
            about=found.about,
            covers=covers,
        )
        self.audit("release.send", client, team, label(release), commit=commit)
        # Data rules may hide something from whoever wrote this, as with a job that someone makes by hand.
        if not team.jobs.release_approval and account <= covers:
            self._use(release, team, client, "release.use")
        self.answer(_shown(self.store.release(release["id"])), 201)

    async def look_at_packages(self, bundle: bytes, found) -> list[str]:
        """Add what is known about its packages to what a release changes. Returns why it can't be used, if so."""
        mode = self.scheduler.settings.vulnerabilities["releases"]
        if mode == "off" or not self.sboms:
            return []
        warnings, problems = await look_at_release(self.sboms, bundle, found.jobs)
        if warnings or problems:
            found.about["warnings"] = warnings + problems
        return warnings + problems if mode == "refuse" else []


class SentRelease(_Caller):
    clients = "releasers"

    async def get(self, organization, team, release_id):
        _, team, _ = await self.caller(organization, team)
        release = self.store.release(release_id)
        if not release or release["team"] != team.key:
            raise web.HTTPError(404, "No such release.")
        self.answer(_shown(release))


class SendRollback(_Releases, _Caller):
    clients = "releasers"

    async def post(self, organization, team, name):
        client, team, _ = await self.caller(organization, team)
        self.go_back(team, name, _number(self.get_json_body() or {}), client)


class Releases(_Handler):
    def get(self):
        _, team, _ = self.person(write=False)
        self.answer({"releases": [_shown(one) for one in self.store.releases(team.key)]})


class Release(_Releases, _Handler):
    def _find(self, team, release_id):
        release = self.store.release(release_id)
        if not release or release["team"] != team.key:
            raise web.HTTPError(404, "No such release.")
        return release

    def get(self, release_id, action=None):
        _, team, _ = self.person(write=False)
        release = self._find(team, release_id)
        self.answer(_shown(release) | {"bundle": base64.b64encode(release["bundle"]).decode()})

    async def post(self, release_id, action):
        user, team, groups = self.person()
        release = self._find(team, release_id)
        if release["state"] != WAITING:
            raise web.HTTPError(409, f"This release isn't waiting for anyone. It is {release['state']}.")
        if action == "reject":
            self.store.change_release(release["id"], state=REJECTED, approved_by=user, decided=now())
            self.audit("release.reject", user, team, label(release), commit=release["commit"])
        else:
            if same_person(user, release["author"], self.emails_of(user)):
                raise web.HTTPError(403, "Someone other than the author has to approve it.")
            account = await self.account_claims(team)
            if hidden := account - claims_in(groups) - release["covers"]:
                raise web.HTTPError(
                    403, f"You can't approve it, because it can see more than you: {', '.join(sorted(hidden))}."
                )
            allowed = {"approved_by": user, "approved_for": account, "decided": now()}
            self._use(release | allowed, team, user, "release.approve")
            self.store.change_release(release["id"], **allowed)
        self.answer(_shown(self.store.release(release["id"])))


class Rollback(_Releases, _Handler):
    def post(self, name):
        user, team, _ = self.person()
        if not is_slug(name):
            raise web.HTTPError(404, "No such release.")
        self.go_back(team, name, _number(self.get_json_body() or {}), user)


def handlers(scheduler, emails_of=None, sboms=None) -> list:
    SendRelease.sboms = sboms
    if emails_of:
        _Releases.emails_of = staticmethod(emails_of)
    people = {"scheduler": scheduler}
    pipelines = people | {"known": Known()}
    team, name, one = "/api/statsforge/teams/([a-z0-9-]+)/([a-z0-9-]+)", "([a-z0-9-]+)", "([0-9a-f]{16})"
    return [
        (f"{team}/releases", SendRelease, pipelines),
        (f"{team}/releases/{one}", SentRelease, pipelines),
        (f"{team}/releases/{name}/rollback", SendRollback, pipelines),
        ("/api/statsforge/releases", Releases, people),
        (f"/api/statsforge/releases/{one}", Release, people),
        (f"/api/statsforge/releases/{one}/(approve|reject)", Release, people),
        (f"/api/statsforge/releases/{name}/rollback", Rollback, people),
    ]
