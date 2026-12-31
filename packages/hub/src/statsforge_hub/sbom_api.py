"""For people: an SBOM of a run, a release, a lock file or what is installed in their session."""

import base64
import binascii
import posixpath

from tornado import web

from .history_api import _History
from .job_releases import jobs_in, label, unpack
from .jobs import JobError
from .sbom import SbomError, Sboms


def locks_in(bundle: bytes, projects) -> dict[str, bytes]:
    files = unpack(bundle)
    return {project: files[posixpath.join(project, "pixi.lock")] for project in sorted({*projects} - {""})}


def warnings_about(found: list[dict]) -> list[str]:
    """One sentence for each package with a vulnerability that is known to be exploited."""
    packages = {}
    for one in found:
        if one["exploited"]:
            packages.setdefault((one["package"], one["version"]), {})[one["id"]] = one["advice"]
    return [
        f"{name} {version} has a vulnerability that is known to be exploited: {', '.join(ids)}. "
        + next((f"{advice}." for advice in ids.values() if advice), "")
        for (name, version), ids in packages.items()
    ]


async def look_at_release(sboms: Sboms, bundle: bytes, jobs: dict[str, dict]) -> tuple[list[str], list[str]]:
    """What is known about the packages that a release brings: the warnings, and why something couldn't be checked."""
    found, problems = [], []
    for project, lock in locks_in(bundle, (job["project"] for job in jobs.values())).items():
        try:
            found += (await sboms.make(lock, project, check=True)).findings
        except SbomError as error:
            problems.append(f"{project}/pixi.lock couldn't be checked for vulnerabilities. {error}")
    return list(dict.fromkeys(one.strip() for one in warnings_about(found))), problems


class MakeSbom(_History):
    def initialize(self, scheduler, history, sboms: Sboms):
        super().initialize(scheduler, history)
        self.sboms = sboms

    async def post(self):
        user, _, key = self.session()
        if key not in {group.name for group in user.groups}:
            raise web.HTTPError(403, "You no longer have access to this team.")
        body = self.get_json_body() or {}
        content, name, version, about = self._find(key, body)
        try:
            made = await self.sboms.make(
                content,
                name,
                version,
                str(body.get("format") or "cyclonedx"),
                body.get("check") is True,
                str(body.get("environment") or "default"),
            )
        except SbomError as error:
            raise web.HTTPError(409, str(error)) from None
        self.audit("sbom", user=user.name, team=key, about=name)
        self.answer(
            {
                "document": made.document,
                "checked": made.checked,
                "findings": made.findings,
                "not_covered": made.not_covered,
                "about": about,
            }
        )

    def _find(self, team: str, body: dict) -> tuple[bytes, str, str, str]:
        if run_id := body.get("run"):
            run = self.history.maker(str(run_id))
            if not run or run["team"] != team:
                raise web.HTTPError(404, "There is no record of this run.")
            content = self.history.packages_of(run["packages"])
            if not content:
                raise web.HTTPError(409, "The packages of this run weren't written down. It is from before that began.")
            when = f"{run['created']:%Y-%m-%d %H:%M} UTC"
            return content, f"{team} {run['job']}", f"run {run_id}, {when}", f"the run {run_id} of {run['job']}, {when}"
        if release_id := body.get("release"):
            release = self.store.release(str(release_id))
            if not release or release["team"] != team:
                raise web.HTTPError(404, "No such release.")
            return self._of_release(team, release, body.get("project"))
        for name in ("lock", "installed"):
            if body.get(name):
                try:
                    content = base64.b64decode(str(body[name]), validate=True)
                except binascii.Error, ValueError:
                    raise web.HTTPError(400, "That didn't arrive in one piece.") from None
                title = str(body.get("name") or "packages")[:200]
                return content, f"{team} {title}", "", title
        raise web.HTTPError(400, "Name a run or a release, or send a lock file.")

    def _of_release(self, team: str, release: dict, project) -> tuple[bytes, str, str, str]:
        projects = {job["project"] for job in self._jobs(release, team).values()} - {""}
        if not projects:
            message = "This release brings no packages of its own. Its jobs use the pack's, so name a run instead."
            raise web.HTTPError(409, message)
        if project not in projects and (project or len(projects) > 1):
            raise web.HTTPError(409, f"Say which project: {', '.join(sorted(projects))}.")
        project = project or projects.pop()
        return (
            locks_in(release["bundle"], [project])[project],
            f"{team} {release['name']}/{project}",
            label(release),
            f"the release {label(release)}, {project}",
        )

    def _jobs(self, release: dict, team: str) -> dict[str, dict]:
        try:
            return jobs_in(release["bundle"], self.scheduler.settings.hub["environment"])
        except JobError as error:
            raise web.HTTPError(409, str(error)) from None


def handlers(scheduler, history, sboms: Sboms) -> list:
    return [("/api/statsforge/sbom", MakeSbom, {"scheduler": scheduler, "history": history, "sboms": sboms})]
