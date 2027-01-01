"""The settings file, read again when it changes, so that a new team or limit needs no restart.

A new file is used as a whole or not at all. If it has a mistake, or changes something that only a start can use, the
earlier settings stay and the page for administrators says why. So the hub and the gateways, which each read the file
for themselves, always come to the same answer.
"""

import asyncio
import logging
import os
import tomllib
from pathlib import Path

from . import audit
from .settings import Settings, load_settings

log = logging.getLogger("statsforge.settings")
EVERY = 5  # seconds
MOST_NAMED = 30  # changes in one audit record

# What is looked up each time it's needed. Everything else needs a restart, including settings that are added later and
# that nobody has thought about here yet.
LIVE = (
    "alert_channels",
    "catalog",
    "data.rules",
    "dev.starter_files",
    "email",
    "git_servers",
    "hub.history_days",
    "hub.idle_hours",
    "hub.keep_inputs_days",
    "hub.keep_packages_days",
    "hub.matching_cycles",
    "hub.max_hours",
    "hub.sessions_per_user",
    "hub.usage_days",
    "kubernetes.home_size",
    "kubernetes.home_storage_class",
    "kubernetes.image",
    "kubernetes.team_size",
    "kubernetes.team_storage_class",
    "oidc.entitlement_names",
    "oidc.entitlements_pattern",
    "oidc.platform_admins",
    "organizations",
    "package_sources",
    "packs",  # their own files
    "platform.packs",
    "projects",
    "team_packages.share",
    "vulnerabilities.releases",
)


def _read(path: Path) -> dict[str, bytes]:
    """The file and those of the packs, by the name that a change is reported under."""
    content = {"": path.read_bytes()}
    try:
        folder = tomllib.loads(content[""].decode()).get("hub", {}).get("packs_dir", "packs")
        found = sorted((path.parent / folder).glob("*/pack.toml"))
    except ValueError, AttributeError, TypeError:
        found = []  # loading it says what is wrong
    return content | {f"packs.{one.parent.name}": one.read_bytes() for one in found}


def _flat(value, name: str = "") -> dict:
    if not isinstance(value, dict) or not value:
        return {name: value}
    found = {}
    for key, inner in value.items():
        found |= _flat(inner, f"{name}.{key}" if name else key)
    return found


def _changes(before: dict[str, bytes], after: dict[str, bytes]) -> list[str]:
    """The names of the settings that differ. Not their values, which are for Git to show."""
    old, new = (_flat(tomllib.loads(one[""].decode())) | {**one, "": None} for one in (before, after))
    return sorted(name for name in old.keys() | new.keys() if old.get(name, _flat) != new.get(name, _flat))


def _is_live(name: str) -> bool:
    return any(name == one or name.startswith(f"{one}.") for one in LIVE)


class LiveSettings:
    """Stands in for ``Settings``. Whatever asks it gets what is in use at that moment.

    Something that takes a while, such as a request, uses ``current`` so that it doesn't change halfway.
    """

    def __init__(self, path: str | Path):
        # Not where a link leads now. Kubernetes changes a file by letting its link lead somewhere else.
        self._file = path = Path(os.path.abspath(path))
        self._used = self._seen = self._judged = _read(path)
        self.current: Settings = load_settings(path)
        self.problem = ""  # why a newer file isn't in use
        self._followers, self._watching = [], None

    def __getattr__(self, name):
        if name == "current" or name.startswith("__"):
            raise AttributeError(name)
        return getattr(self.current, name)

    def __deepcopy__(self, memo):
        return self  # JupyterHub copies its configuration, and a copy would never change

    def follow(self, function):
        """Call this after each change, with the settings before it and those after."""
        self._followers.append(function)

    def watch(self):
        """In the event loop, from now on."""
        self._watching = asyncio.ensure_future(self._watch())

    async def _watch(self):
        while True:
            await asyncio.sleep(EVERY)
            try:
                await self.look()
            except Exception:
                log.exception("The settings file couldn't be looked at, and the earlier settings stay in use")

    async def look(self):
        try:
            found = await asyncio.to_thread(_read, self._file)
        except OSError as error:  # perhaps it's being replaced right now
            if not self.problem:
                self._refuse(f"The file can't be read: {error.strerror}")
            self._judged = None
            return
        # Only once it's the same twice, because someone may be in the middle of saving it.
        settled, self._seen = found == self._seen, found
        if not settled or found == self._judged:
            return
        self._judged = found
        if found == self._used:
            if self.problem:
                log.info("The settings file is again the one in use")
            self.problem = ""
            return
        try:
            new = await asyncio.to_thread(load_settings, self._file)
            changes = _changes(self._used, found)
        except Exception as error:  # a mistake in the file never stops what is running
            self._refuse(str(error) or type(error).__name__)
            return
        if await asyncio.to_thread(_read, self._file) != found:
            self._judged = None  # changed again meanwhile
            return
        if waiting := [name for name in changes if not _is_live(name)]:
            self._refuse(f"These changes need a restart: {_listed(waiting)}")
            return
        self._use(new, found, changes)

    def _use(self, new: Settings, found: dict, changes: list[str]):
        old, self.current, self._used, self.problem = self.current, new, found, ""
        log.info("New settings are in use. Changed: %s", _listed(changes) or "only comments")
        about = {"settings": new.fingerprint, "changes": changes[:MOST_NAMED], "changed": len(changes)}
        audit.write("settings.change", audit.SYSTEM, target=self.path.name, **about)
        for function in self._followers:
            try:
                function(old, new)
            except Exception:
                log.exception("A part of Statsforge couldn't take over the new settings. Restart it.")

    def _refuse(self, why: str):
        self.problem = why
        log.error("The changed settings file isn't in use, and the earlier settings stay: %s", why)
        audit.write("settings.refuse", audit.SYSTEM, target=self.path.name, result=audit.FAILED, reason=why)


def _listed(names: list[str]) -> str:
    more = len(names) - MOST_NAMED
    return ", ".join(names[:MOST_NAMED]) + (f" and {more} more" if more > 0 else "")
