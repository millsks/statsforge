"""Releases: a version of a team's jobs and all of their code, from one commit in Git.

A company's pipeline sends one, after people have reviewed it there. It never changes, so going back means using an
earlier one again. The same release goes from one environment to the next, and the settings file says which one this is.
"""

import hashlib
import io
import posixpath
import re
import tarfile
import tomllib
from dataclasses import dataclass, field

from .apps import check_app
from .claims import is_slug
from .forms import check_form
from .job_options import check, check_code
from .job_store import APP, FORM, JOB, JobStore, now
from .jobs import JobError, next_time
from .settings import Settings, Team

MANIFEST = "statsforge-jobs.toml"
MOST_BYTES, MOST_UNPACKED, MOST_FILES = 20 << 20, 100 << 20, 5000
APP_OPTIONS = {"file", "title", "parameters", "pack", "project", "only_in", "share", "always_on"}
OPTIONS = {
    *("file", "schedule", "time_zone", "parameters", "pack", "retries", "retry_minutes", "late_after", "notify"),
    *("after", "only_in", "project"),
}
FORM_OPTIONS = {"file", "title", "parameters", "pack", "project", "only_in", "share", "time_zone", "ask"}
KINDS = {"jobs": (JOB, "a job", OPTIONS), "apps": (APP, "an app", APP_OPTIONS), "forms": (FORM, "a form", FORM_OPTIONS)}
WAITING, LIVE, REPLACED, REJECTED = "waiting", "live", "replaced", "rejected"


def unpack(bundle: bytes) -> dict[str, bytes]:
    """The files in a release. Refuses anything that could write outside its folder, or fill the disk."""
    if len(bundle) > MOST_BYTES:
        raise JobError(f"A release can be {MOST_BYTES >> 20} MB at most. Leave data out of the repository.")
    files, size = {}, 0
    try:
        with tarfile.open(fileobj=io.BytesIO(bundle), mode="r|gz") as archive:
            for member in archive:
                if member.isdir():
                    continue
                parts = member.name.split("/")
                if not member.isfile() or member.name.startswith("/") or ".." in parts or "\\" in member.name:
                    raise JobError(f"{member.name!r} can't be in a release. It can hold only files, and no links.")
                size += member.size
                if size > MOST_UNPACKED or len(files) >= MOST_FILES:
                    raise JobError("The release holds too much. Leave data out of the repository.")
                files["/".join(part for part in parts if part != ".")] = archive.extractfile(member).read()
    except (tarfile.TarError, EOFError, OSError) as error:
        raise JobError(f"The release didn't arrive in one piece: {error}") from None
    return files


def read_manifest(files: dict[str, bytes], environment: str) -> tuple[str, dict[str, dict]]:
    """The release's name, and the jobs, apps and forms that it has in this environment, each with its ``kind``."""
    if MANIFEST not in files:
        raise JobError(f"There is no {MANIFEST} in the release.")
    try:
        content = tomllib.loads(files[MANIFEST].decode())
    except ValueError as error:
        raise JobError(f"{MANIFEST}: {error}") from None
    if unknown := set(content) - {"name", *KINDS, "environments"}:
        raise JobError(f"{MANIFEST}: unknown setting {', '.join(sorted(unknown))}")
    name, places = content.get("name"), content.get("environments", {})
    tables = {what: content.get(what, {}) for what in KINDS}
    if not is_slug(name):
        raise JobError(f"{MANIFEST}: set name, with lowercase letters, numbers and single hyphens")
    written = all(isinstance(one, dict) for one in (*tables.values(), places))
    if not written or not all(isinstance(one, dict) for table in (*tables.values(), places) for one in table.values()):
        raise JobError(
            f"{MANIFEST}: write jobs as [jobs.<name>] and [environments.<name>.jobs.<name>], and apps and forms alike"
        )
    names = [one for table in tables.values() for one in table]
    if twice := {one for one in names if names.count(one) > 1}:
        raise JobError(f"{MANIFEST}: {', '.join(sorted(twice))} can only be one of a job, an app and a form")
    for where, place in places.items():
        for kind, known in tables.items():
            for job, changes in place.get(kind, {}).items():
                if job not in known:
                    raise JobError(f"{MANIFEST}: environments.{where} changes {job!r}, which isn't {KINDS[kind][1]}")
                if {"file", "project", "only_in"} & set(changes):  # or production could run what nobody tested
                    one = f"environments.{where}.{kind}.{job}"
                    raise JobError(f"{MANIFEST}: {one} can't change file, project or only_in")
    found, here = {}, places.get(environment, {})
    every = [(what, job, options) for what, table in tables.items() for job, options in table.items()]
    for what, job, options in every:
        changes, (kind, _, allowed) = here.get(what, {}).get(job, {}), KINDS[what]
        if unknown := {*options, *changes} - allowed:
            raise JobError(f"{MANIFEST}: {job} has an unknown setting {', '.join(sorted(unknown))}")
        if environment not in options.get("only_in", [environment]):
            continue
        parameters = [one.get("parameters", {}) for one in (options, changes)]
        if not all(isinstance(one, dict) for one in parameters):
            raise JobError(f"{MANIFEST}: parameters of {job} is a table")
        found[job] = options | changes | {"parameters": parameters[0] | parameters[1], "kind": kind}
    return name, found


def lock_of(project: str) -> str:
    """The name of its lock file in a release. The project can be the whole repository, as ``.``."""
    return posixpath.normpath(posixpath.join(project, "pixi.lock"))


def jobs_in(bundle: bytes, environment: str) -> dict[str, dict]:
    """The jobs of a release here, and the folder with their own packages, if they bring any."""
    _, found = read_manifest(unpack(bundle), environment)
    return {
        name: options | {"project": posixpath.normpath(options["project"]) if options.get("project") else ""}
        for name, options in found.items()
    }


@dataclass
class Plan:
    """What a release changes. Nothing is stored until ``apply``."""

    name: str
    jobs: dict[str, dict]
    removed: list[str]
    about: dict[str, list[str]] = field(default_factory=dict)


COMPARED = (
    "file",
    "code_hash",
    "pack",
    "project",
    "lock_hash",
    "schedule",
    "time_zone",
    "parameters",
    "retries",
    "retry_minutes",
    "late_after",
    "kind",
    "title",
    "shared",
    "always_on",
    "ask",
)


def plan(bundle: bytes, team: Team, settings: Settings, store: JobStore) -> Plan:
    """Check a release against the team's jobs as they are now. Raises JobError with what is wrong."""
    files = unpack(bundle)
    name, asked = read_manifest(files, settings.hub["environment"])
    existing = everything(store, team)
    ours = {one for one, job in existing.items() if job["release_name"] == name}
    if taken := [one for one in asked if one in existing and one not in ours]:
        other = existing[taken[0]]["release_name"]
        whose = f"the release {other!r}" if other else "someone, by hand. Delete it first"
        raise JobError(f"The {existing[taken[0]]['kind']} {taken[0]!r} already exists, and was made by {whose}.")
    removed = sorted(ours - set(asked))
    combined = {one: job for one, job in existing.items() if one not in ours and job["kind"] == JOB}
    for one, options in [(one, options) for one, options in asked.items() if options["kind"] == JOB]:
        after = options.get("after", [])
        combined[one] = {"follows": [after] if isinstance(after, str) else after if isinstance(after, list) else []}
    for one, job in combined.items():
        if one not in asked and (lost := set(job["follows"]) & set(removed)):
            raise JobError(f"The job {one!r} still follows {', '.join(sorted(lost))}, which this release removes.")
    jobs = {}
    for one, options in asked.items():
        try:
            jobs[one] = _values(one, options, combined, files, team, settings)
        except JobError as error:
            raise JobError(f"{one}: {error}") from None
    about = {"added": [], "changed": [], "same": [], "removed": removed}
    for one, values in jobs.items():
        before = existing.get(one)
        lists = ("notify", "follows")
        same = before and all(before[key] == values[key] for key in COMPARED)
        same = same and all(sorted(before[key]) == sorted(values[key]) for key in lists)
        about["same" if same else "changed" if before else "added"].append(one)
    return Plan(name, jobs, removed, about)


def _values(name, options, combined, files, team, settings) -> dict:
    file = options.get("file")
    if not isinstance(file, str) or file not in files:
        raise JobError(f"there is no file {file!r} in the release")
    check_code(file, files[file])
    code = {"file": file, "code": files[file], "code_hash": hashlib.sha256(files[file]).hexdigest()}
    own = {"project": "", "lock_hash": ""}
    own |= _own_packages(options["project"], files, team, settings) if "project" in options else {}
    if options["kind"] == APP:
        return check_app(name, options, team, settings) | code | own
    if options["kind"] == FORM:
        return check_form(name, options, team, settings) | code | own
    after = options.get("after", [])
    asked = options | {"after": [after] if isinstance(after, str) else after}
    if isinstance(asked.get("notify"), str):
        asked["notify"] = [asked["notify"]]
    usual = {"kind": JOB, "title": "", "shared": False, "always_on": False, "ask": []}
    return check(name, asked, team, settings, combined) | usual | code | own


def everything(store: JobStore, team: Team) -> dict[str, dict]:
    """The team's jobs, apps and forms, by name. No two can have the same one."""
    return {one["name"]: one for kind in (JOB, APP, FORM) for one in store.jobs(team.key, kind)}


def _own_packages(project, files: dict[str, bytes], team: Team, settings: Settings) -> dict:
    """The Pixi project that a job brings, instead of the packages in the pack. Finds here what would fail later."""
    place = posixpath.normpath(project) if isinstance(project, str) and project else ""
    manifest, lock = (posixpath.normpath(f"{place}/{name}") for name in ("pixi.toml", "pixi.lock"))
    if not place or manifest not in files or lock not in files:
        raise JobError(f"project is a folder in the release with a pixi.toml and a pixi.lock, and {project!r} isn't")
    offered = settings.projects_for(team)
    if not offered:
        raise JobError("this organization doesn't allow projects, so a job can't bring its own packages")
    sources = {_address(one["address"]): name for name, one in offered["sources"].items()}
    # Lock files made elsewhere have the address that the gateway gets a source from. The job finds it there too.
    sources |= {_address(one.url): name for name, one in settings.sources.items() if name in offered["sources"]}
    usual = {_address(one) for one in (*offered["channels"], offered["pypi_index"])}
    for address in lock_sources(files[lock].decode("utf-8", "replace")):
        name = sources.get(address)
        if name and offered["sources"][name]["personal"]:
            raise JobError(f"{lock} uses {name!r}, which needs a person's own token, and nobody is there when it runs")
        if not name and address not in usual:
            raise JobError(
                f"{lock} uses {address}, which isn't a package source here. "
                f"This team has {', '.join(sorted({*sources, *usual}))}."
            )
    return {"project": place, "lock_hash": hashlib.sha256(files[lock]).hexdigest()}


def lock_sources(lock: str) -> set[str]:
    """The channels and Python indexes in a lock file. Pixi writes each on a line of its own."""
    return {_address(one) for one in re.findall(r"""^ +- (?:url: )?["']?(https?://[^\s"']+)""", lock, re.M)}


def _address(channel: str) -> str:
    return (channel if "://" in channel else f"https://conda.anaconda.org/{channel}").rstrip("/")


def label(release: dict) -> str:
    return f"{release['name']} {release['number']} ({release['commit'][:7]})"


def apply(release: dict, team: Team, settings: Settings, store: JobStore):
    """Use a release: a new one, or an earlier one again."""
    found = plan(release["bundle"], team, settings, store)
    existing, moment, jobs = everything(store, team), now(), {}
    for name, values in found.jobs.items():
        before = existing.get(name)
        kept = {}
        if before and all(before[key] == values[key] for key in ("schedule", "time_zone")):
            kept["next_at"] = before["next_at"]  # so a release at 17:00 doesn't lose the run that is due then
        else:
            kept["next_at"] = next_time(values["schedule"], values["time_zone"], moment)
        same_chain = before and sorted(before["follows"]) == sorted(values["follows"])
        kept["followed_at"] = before["followed_at"] if same_chain else moment
        kept["enabled"] = before["enabled"] if before else True  # someone who paused a job had a reason
        if not kept["enabled"]:
            kept["next_at"] = None
        jobs[name] = (
            values
            | kept
            | {
                "author": release["author"],
                "changed": moment,
                "covers": release["covers"],
                "approved_by": release["approved_by"],
                "approved_for": release["approved_for"],
                "release_id": release["id"],
                "release_name": release["name"],
                "release": label(release),
            }
        )
    store.use_release(release, jobs, found.removed)
    return found


def same_person(user: str, author: str, emails: set[str] = frozenset()) -> bool:
    """Git knows people by email, and the hub by the name that they sign in with. This finds the usual matches.

    ``emails`` are those of their connected account, if they have one.
    """
    user, author = user.casefold(), author.casefold()
    return bool(author) and (author in emails or user == author or user.partition("@")[0] == author.partition("@")[0])
