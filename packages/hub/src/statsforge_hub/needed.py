"""What it takes to do old runs again: packages from their lock files, and images for runs without one.

The package gateway keeps its own copies of the packages, for teams that ask for it. Images stay in the company's
registry, so administrators can list which ones to leave there: ``python -m statsforge_hub.needed``.
"""

import logging
import platform
import posixpath
import sys
from datetime import timedelta

import yaml
from sqlalchemy import select

from .history import CODE, JOB, MAKERS, HistoryStore
from .job_releases import unpack
from .job_store import now
from .settings import Settings

log = logging.getLogger("statsforge.needed")
SYSTEMS = {"linux": "linux", "darwin": "osx", "win32": "win"}
MACHINES = {"x86_64": "64", "AMD64": "64", "aarch64": "aarch64", "arm64": "arm64"}


def this_platform() -> str:
    """As Pixi calls it, such as linux-64. Sessions run on the same kind of computer as the hub."""
    return f"{SYSTEMS[sys.platform]}-{MACHINES[platform.machine()]}"


def packages_in(lock: bytes, subdir: str) -> dict[str, str]:
    """What a job installs from its lock file, as addresses and SHA-256. Jobs use the default environment."""
    content = yaml.load(lock, getattr(yaml, "CSafeLoader", yaml.SafeLoader))  # noqa: S506 - both are the safe one
    ours = {subdir}  # since version 7, a platform can have a name of its own
    for one in content.get("platforms", ()):
        if isinstance(one, dict) and one.get("subdir", one["name"]) == subdir:
            ours.add(one["name"])
    wanted = {
        address
        for name, packages in content["environments"]["default"]["packages"].items()
        if name in ours
        for package in packages
        for address in package.values()
        if isinstance(address, str) and address.startswith(("https://", "http://"))
    }
    return {
        address: str(package.get("sha256") or "")
        for package in content["packages"]
        for address in (package.get("conda"), package.get("pypi"))
        if address in wanted
    }


class Needed:
    def __init__(self, settings: Settings, history: HistoryStore):
        self.settings, self.history = settings, history
        self._read: dict[str, dict[str, str]] = {}  # lock files never change, and reading one takes a moment

    def _runs(self, *wanted) -> list[dict]:
        """Runs that have to stay repeatable (``keep``), and those that nobody can say it of, whose copies just stay."""
        columns = [MAKERS.c[name] for name in ("team", "image", "created", "project", "lock_hash", "code_ref")]
        with self.history.engine.connect() as connection:
            found = connection.execute(select(*columns).where(MAKERS.c.kind == JOB, *wanted)).mappings().all()
        runs, moment = [], now()
        for run in found:
            team = self.settings.team(run["team"])
            days = team.keep_packages_days if team else 0
            if not days or run["created"] > moment - timedelta(days=days):
                runs.append(dict(run) | {"keep": bool(days)})
        return runs

    def packages(self) -> dict:
        """``complete`` is false when a lock file couldn't be read. Then nothing may be deleted."""
        runs = self._runs(MAKERS.c.lock_hash != "")
        locks, complete, found = {}, True, {}
        for run in runs:
            lock = locks.setdefault(run["lock_hash"], run)
            lock["keep"] = lock["keep"] or run["keep"]
        for name, run in locks.items():
            if name not in self._read:
                try:
                    self._read[name] = self._packages_of(run)
                except Exception as error:
                    log.warning("Can't read the lock file of a run of %s: %r", run["team"], error)
                    complete = False
                    continue
            for address, sha256 in self._read[name].items():
                key = address, sha256
                found[key] = found.get(key, False) or run["keep"]
        self._read = {name: read for name, read in self._read.items() if name in locks}
        packages = [{"url": url, "sha256": sha256, "keep": keep} for (url, sha256), keep in sorted(found.items())]
        return {"complete": complete, "packages": packages}

    def _packages_of(self, run: dict) -> dict[str, str]:
        with self.history.engine.connect() as connection:
            code = connection.execute(select(CODE.c.content).where(CODE.c.ref == run["code_ref"])).scalar()
        if not code:
            return {}  # from before code was kept, so this run can't be repeated anyway
        lock = unpack(code)[posixpath.normpath(posixpath.join(run["project"], "pixi.lock"))]
        return packages_in(lock, this_platform())

    def images(self) -> list[dict]:
        """Runs without a lock file use the packages in their image."""
        found = {}
        for run in self._runs(MAKERS.c.lock_hash == "", MAKERS.c.image != ""):
            if run["keep"]:
                image = found.setdefault(run["image"], {"image": run["image"], "last": run["created"], "teams": set()})
                image["last"] = max(image["last"], run["created"])
                image["teams"].add(run["team"])
        return sorted(found.values(), key=lambda one: one["image"])


def main() -> int:
    """List the images that must stay in the registry. Run it where the hub's settings and secrets are."""
    import os

    from .database import hub_address
    from .secretfiles import SecretFiles
    from .settings import load_settings

    settings = load_settings(os.environ.get("STATSFORGE_SETTINGS", "statsforge.toml"))
    history = HistoryStore(hub_address(settings, SecretFiles.from_environment()), settings)
    try:
        for one in Needed(settings, history).images():
            print(one["image"], f"{one['last']:%Y-%m-%d}", ",".join(sorted(one["teams"])), sep="\t")
    finally:
        history.engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
