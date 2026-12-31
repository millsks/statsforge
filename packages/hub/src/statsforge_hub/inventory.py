"""For administrators: which packages the whole platform uses.

    python -m statsforge_hub.inventory sboms > sboms.tar.gz    an SBOM of every pack, release and job
    python -m statsforge_hub.inventory uses pillow==9.5.0      who used a package, and when
    python -m statsforge_hub.inventory check                   what is known today about all of them

Run it where the hub's settings and secrets are.
"""

import argparse
import asyncio
import io
import json
import os
import re
import subprocess
import sys
import tarfile
from datetime import timedelta

from sqlalchemy.exc import OperationalError

from .database import hub_address
from .history import HistoryStore
from .job_releases import LIVE, jobs_in, label
from .job_store import JobStore, now
from .sbom import FORMATS, Sbom, SbomError, Sboms
from .sbom_api import locks_in
from .secretfiles import SecretError, SecretFiles
from .settings import Settings, load_settings

EXPLOITED, UNKNOWN = 1, 2


class Inventory:
    def __init__(self, settings: Settings, history: HistoryStore, jobs: JobStore, days: float):
        self.settings, self.history, self.jobs = settings, history, jobs
        self.since = now() - timedelta(days=days)
        self.problems: list[str] = []

    def everything(self) -> dict[str, dict]:
        """Every different set of packages: what it is called, and who uses it."""
        found = {}
        for pack in self.settings.packs.values():
            if content := self._pack(pack):
                about = {
                    "content": content,
                    "teams": self._teams_with(pack.name),
                    "last": None,
                    "version": pack.version,
                }
                found[f"packs/{pack.name}"] = about
        for organization in self.settings.organizations.values():
            for team in organization.teams.values():
                for release in self.jobs.releases(team.key):
                    if release["state"] == LIVE:
                        found |= self._release(team.key, self.jobs.release(release["id"]))
        for used in self.history.package_sets(self.since):
            name = f"runs/{used['team']}/{used['job']}-{used['packages'][:12]}"
            content = self.history.packages_of(used["packages"])
            about = {"content": content, "teams": {used["team"]}, "last": used["last"]}
            found[name] = about | {"version": f"{used['runs']} runs until {used['last']:%Y-%m-%d}"}
        return found

    def _teams_with(self, pack: str) -> set[str]:
        return {
            team.key
            for organization in self.settings.organizations.values()
            if pack in organization.packs
            for team in organization.teams.values()
        }

    def _release(self, team: str, release: dict) -> dict:
        jobs = jobs_in(release["bundle"], self.settings.hub["environment"])
        about = {"teams": {team}, "last": None, "version": label(release)}
        return {
            f"releases/{team}/{release['name']}-{project.replace('/', '-')}": {"content": lock, **about}
            for project, lock in locks_in(release["bundle"], (job["project"] for job in jobs.values())).items()
        }

    def _pack(self, pack) -> bytes:
        """Asks the pack's own Python. With an image of its own, only its sessions can say."""
        place = self.settings.path.parent / self.settings.hub.get("environments_dir", ".pixi/envs")
        python = place / pack.environment / "bin/python"
        if pack.image or not python.exists():
            self.problems.append(
                f"The pack {pack.name} isn't in this image. Its job runs are listed. Look at its own image too."
            )
            return b""
        environment = {"PATH": f"{python.parent}:/usr/bin:/bin", "HOME": "/tmp"}  # noqa: S108
        command = [str(python), "-I", "-m", "statsforge_sas.installed"]
        done = subprocess.run(command, env=environment, capture_output=True)  # noqa: S603
        if done.returncode:
            self.problems.append(f"The pack {pack.name} couldn't say what is installed.")
        return done.stdout.strip()


async def _make_all(sboms: Sboms, found: dict[str, dict], kind: str, check: bool):
    async def one(name: str, about: dict) -> tuple[str, Sbom | SbomError]:
        try:
            return name, await sboms.make(about["content"], name, about["version"], kind, check)
        except SbomError as error:
            return name, error

    return await asyncio.gather(*(one(name, about) for name, about in found.items()))


def write_sboms(inventory: Inventory, sboms: Sboms, kind: str, sink) -> int:
    """One archive, because a container has nowhere to leave files."""
    code = 0
    ending = {"cyclonedx": "cdx.json", "spdx": "spdx.json"}[kind]
    with tarfile.open(fileobj=sink, mode="w|gz") as archive:
        for name, made in asyncio.run(_make_all(sboms, inventory.everything(), kind, False)):
            if isinstance(made, SbomError):
                inventory.problems.append(f"{name}: {made}")
                code = UNKNOWN
                continue
            content = json.dumps(made.document, indent=2).encode()
            about = tarfile.TarInfo(f"{name}.{ending}")
            about.size, about.mtime = len(content), int(now().timestamp())
            archive.addfile(about, io.BytesIO(content))
    return code


def check(inventory: Inventory, sboms: Sboms, everything: bool, out) -> int:
    """Prints a line for each vulnerable package. Ends with 1 if one is known to be exploited."""
    sets, code, rows, missed = inventory.everything(), 0, {}, 0
    for name, made in asyncio.run(_make_all(sboms, sets, "cyclonedx", True)):
        if isinstance(made, SbomError):
            inventory.problems.append(f"{name}: {made}")
            code = UNKNOWN
            continue
        missed = max(missed, made.not_covered)
        for one in made.findings:
            if everything or one["exploited"]:
                row = rows.setdefault((one["package"], one["version"], one["id"]), one | {"teams": set(), "in": []})
                row["teams"] |= sets[name]["teams"]
                row["in"].append(name)
    print("exploited", "severity", "package", "version", "id", "teams", "in", "advice", sep="\t", file=out)
    for row in sorted(rows.values(), key=lambda one: (not one["exploited"], one["package"], one["id"])):
        teams, where = ",".join(sorted(row["teams"])), ",".join(row["in"])
        about = row["severity"], row["package"], row["version"], row["id"], teams, where, row["advice"]
        print("yes" if row["exploited"] else "no", *about, sep="\t", file=out)
    if missed:
        inventory.problems.append(f"Up to {missed} packages in one list aren't in the database, such as C libraries.")
    return code or (EXPLOITED if any(row["exploited"] for row in rows.values()) else 0)


def uses(history: HistoryStore, wanted: str, out) -> int:
    found = re.fullmatch(r"([A-Za-z0-9._-]+?)(?:==?([^=\s]+))?", wanted)
    if not found:
        print("Write a package as pillow, or as pillow==9.5.0.", file=sys.stderr)
        return UNKNOWN
    print("package", "version", "kind", "team", "job", "runs", "first", "last", sep="\t", file=out)
    for row in history.who_used(found[1].lower(), found[2] or ""):
        when = f"{row['first']:%Y-%m-%d}", f"{row['last']:%Y-%m-%d}"
        print(*(row[name] for name in ("name", "version", "kind", "team", "job", "runs")), *when, sep="\t", file=out)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m statsforge_hub.inventory", description=__doc__.partition("\n")[0])
    parser.add_argument("--days", type=float, default=90, help="how far to look back at job runs (90)")
    commands = parser.add_subparsers(dest="command", required=True)
    made = commands.add_parser("sboms", help="write an archive with an SBOM of every pack, release and job")
    made.add_argument("--format", choices=FORMATS, default=FORMATS[0])
    checked = commands.add_parser("check", help="look up the vulnerabilities that are known today")
    checked.add_argument("--all", action="store_true", help="also those that aren't known to be exploited")
    used = commands.add_parser("uses", help="who used a package, such as pillow or pillow==9.5.0")
    used.add_argument("package")
    options = parser.parse_args(argv)
    if options.command == "sboms" and sys.stdout.isatty():
        parser.error("send the archive to a file, such as: ... sboms > sboms.tar.gz")
    settings = load_settings(os.environ.get("STATSFORGE_SETTINGS", "statsforge.toml"))
    try:
        address = hub_address(settings, SecretFiles.for_command(settings.path))
    except SecretError as error:
        print(error, file=sys.stderr)
        return UNKNOWN
    try:
        history, jobs = HistoryStore(address, settings), JobStore(address)
    except OperationalError as error:
        print(f"The database isn't answering, or refused the sign-in: {error.orig}", file=sys.stderr)
        print("On your own computer, start it with `pixi run dev` in another terminal.", file=sys.stderr)
        return UNKNOWN
    try:
        if options.command == "uses":
            return uses(history, options.package, sys.stdout)
        inventory, sboms = Inventory(settings, history, jobs, options.days), Sboms(settings.vulnerabilities)
        if options.command == "sboms":
            code = write_sboms(inventory, sboms, options.format, sys.stdout.buffer)
        else:
            code = check(inventory, sboms, options.all, sys.stdout)
        for problem in inventory.problems:
            print(problem, file=sys.stderr)
        return code
    finally:
        history.engine.dispose()
        jobs.engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
