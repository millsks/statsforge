"""Send a commit of a team's repository to one environment, from the company's pipeline.

What goes there is exactly what Git holds for that commit, and never a file that only lies in the folder.
"""

import base64
import subprocess
import sys
import time
import tomllib
import urllib.parse
from pathlib import Path

from .job import AWAY, FAILED, REFUSED, SUCCEEDED, TOO_LONG, Away, Refused, Statsforge, add_connection, connect

MANIFEST = "statsforge-jobs.toml"
MOST_BYTES = 20 << 20
KINDS = {"jobs": "a job", "apps": "an app", "forms": "a form"}


def git(folder: Path, *command: str) -> bytes:
    try:
        done = subprocess.run(["git", "-C", str(folder), *command], capture_output=True)  # noqa: S603, S607
    except OSError:
        raise Refused("Git isn't installed here.") from None
    if done.returncode:
        raise Refused(done.stderr.decode(errors="replace").strip() or f"git {command[0]} didn't work")
    return done.stdout


def check(folder: Path) -> tuple[dict, dict, dict]:
    """Find the usual mistakes without asking Statsforge, such as in a pull request. Returns jobs, apps and forms."""
    try:
        content = tomllib.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except OSError:
        raise Refused(f"There is no {MANIFEST} in {folder}.") from None
    except ValueError as error:
        raise Refused(f"{MANIFEST}: {error}") from None
    tables = {what: content.get(what, {}) for what in KINDS}
    written = all(isinstance(table, dict) for table in tables.values())
    if not isinstance(content.get("name"), str) or not written or not any(tables.values()):
        raise Refused(f"{MANIFEST} needs a name, and at least one [jobs.<name>], [apps.<name>] or [forms.<name>].")
    names = [name for table in tables.values() for name in table]
    if twice := {name for name in names if names.count(name) > 1}:
        raise Refused(f"{', '.join(sorted(twice))} can only be one of a job, an app and a form.")
    for name, job in [item for table in tables.values() for item in table.items()]:
        file = job.get("file") if isinstance(job, dict) else None
        if not isinstance(file, str) or not (folder / file).is_file():
            raise Refused(f"{name}: there is no file {file!r}.")
        project = job.get("project")
        if project is not None and not all(
            isinstance(project, str) and (folder / project / one).is_file() for one in ("pixi.toml", "pixi.lock")
        ):
            raise Refused(f"{name}: there is no pixi.toml with a pixi.lock in {project!r}.")
    for environment, changes in content.get("environments", {}).items():
        for what, a_what in KINDS.items():
            if unknown := set(changes.get(what, {})) - set(tables[what]):
                raise Refused(f"environments.{environment} changes {', '.join(sorted(unknown))}, which isn't {a_what}.")
    return tuple(tables.values())


def pack_up(folder: Path) -> dict:
    """The commit, with everything that Git holds for it."""
    if changed := git(folder, "status", "--porcelain", "--", ".").decode().strip():
        raise Refused(f"Some files aren't committed, so nobody could tell later what was sent:\n{changed}")
    check(folder)
    bundle = git(folder, "archive", "--format=tar.gz", "HEAD", ".")
    if len(bundle) > MOST_BYTES:
        raise Refused(
            f"The repository holds {len(bundle) >> 20} MB, and {MOST_BYTES >> 20} is the most. Leave data out."
        )
    remotes = git(folder, "remote").decode().split()
    source = git(folder, "remote", "get-url", remotes[0]).decode().strip() if remotes else ""
    return {
        "commit": git(folder, "rev-parse", "HEAD").decode().strip(),
        "author": git(folder, "log", "-1", "--format=%ae").decode().strip(),
        "source": without_password(source),
        "bundle": base64.b64encode(bundle).decode(),
    }


def without_password(address: str) -> str:
    """Pipelines often put a token in the address that they clone from."""
    parts = urllib.parse.urlsplit(address)
    return parts._replace(netloc=parts.netloc.rpartition("@")[2]).geturl() if parts.scheme else address


def show(release: dict):
    if about := release.get("about"):
        for warning in about.get("warnings", []):
            print(f"  Warning: {warning}")
        for what, names in about.items():
            if names and what != "warnings":
                print(f"  {what}: {', '.join(names)}")


def add_options(parser):
    actions = parser.add_subparsers(dest="action", required=True)
    checked = actions.add_parser("check", help=f"look for mistakes in {MANIFEST}, such as in a pull request")
    checked.add_argument("folder", nargs="?", type=Path, default=Path())
    push = actions.add_parser("push", help="send the current commit to one environment")
    push.add_argument("team", help="organization/team, such as retail-banking/fraud-analytics")
    push.add_argument("folder", nargs="?", type=Path, default=Path(), help="the one with the settings file in it")
    push.add_argument("--to", required=True, help="the environment, such as sit; it has to match the one at --url")
    push.add_argument("--label", default="", help="a version for people, such as v1.4.0")
    push.add_argument("--author", default="", help="who wrote it, if that isn't the author of the last commit")
    push.add_argument("--check", action="store_true", help="only say what would change there")
    push.add_argument("--wait", type=float, default=0, metavar="HOURS", help="wait this long for someone to approve it")
    add_connection(push)
    back = actions.add_parser("rollback", help="use an earlier release again")
    back.add_argument("team")
    back.add_argument("name", help=f"the name in {MANIFEST}")
    back.add_argument("--number", type=int, help="which one, if not the one before")
    add_connection(back)


def run(args) -> int:
    try:
        if args.action == "check":
            for what, found in zip(("job", "app", "form"), check(args.folder), strict=True):
                if found:
                    print(f"{MANIFEST} has {len(found)} {what}{'s' if len(found) > 1 else ''}: {', '.join(found)}")
            return SUCCEEDED
        if args.action == "push":
            package = pack_up(args.folder)
        there = connect(args)
        if args.action == "push":
            return _push(there, args, package)
        path = f"/releases/{urllib.parse.quote(args.name, safe='')}/rollback"
        print(f"In use now: {there.ask('POST', path, {'number': args.number})['release']}")
        return SUCCEEDED
    except Refused as error:
        print(f"statsforge: {error}", file=sys.stderr)
        return REFUSED
    except Away as error:
        print(f"statsforge: {error}", file=sys.stderr)
        return AWAY


def _push(there: Statsforge, args, package: dict) -> int:
    about = {"environment": args.to, "version": args.label, "check": args.check}
    release = there.ask("POST", "/releases", package | about | ({"author": args.author} if args.author else {}))
    if args.check:
        print(f"This would change in {args.to}:")
        show(release)
        return SUCCEEDED
    print(f"Sent {release['release']} to {args.to}", flush=True)
    show(release)
    ends = time.monotonic() + args.wait * 3600
    if release["state"] == "waiting":
        print("Someone has to approve it in Statsforge.", flush=True)
    while release["state"] == "waiting" and args.wait:
        if time.monotonic() > ends:
            print(f"statsforge: nobody approved it within {args.wait:g} hours", file=sys.stderr)
            return TOO_LONG
        time.sleep(there.every)
        release = there.ask("GET", f"/releases/{release['id']}")
    if release["state"] in ("live", "waiting"):
        print("It is in use." if release["state"] == "live" else "It waits.")
        return SUCCEEDED
    print(f"statsforge: it isn't in use. It is {release['state']}.", file=sys.stderr)
    return FAILED
