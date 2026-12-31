"""Copies of the packages that old runs need, for when a source doesn't have them any more.

The hub says which packages those are, from the lock files. The gateway gets each one itself, checks it, and gives it
only to a repeated run, which changes nothing, and only when the source says that it is gone.
"""

import asyncio
import hashlib
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import unquote

import aiohttp
from statsforge_hub import audit

log = logging.getLogger("statsforge.packages")
LOOK_EVERY = 300  # seconds; also a moment after a run gets a package
TRY_AGAIN_AFTER = 3600  # when a source refused one, or didn't answer
AT_ONCE = 4
GONE = (404, 410)
SHA256 = re.compile(r"[0-9a-f]{64}")


def locate(settings, address: str):
    """The source of a package, and its path there, from an address in a lock file. That is the source's own or ours."""
    address = address.partition("#")[0]
    for source in settings.sources.values():
        if source.sign_in == "personal":  # nobody is there to give a token
            continue
        ours = settings.address(source)
        if source.kind == "conda":
            places = {source.url: "", ours: ""}
        else:
            places = {source.url.rpartition("/")[0]: "files/-/", ours.removesuffix("simple") + "files": "files/"}
            places |= {
                place.rstrip("/"): "files/" + place.rstrip("/").partition("://")[2] + "/" for place in source.files
            }
        for place, start in places.items():
            if address.startswith(place + "/"):
                return source, start + address.removeprefix(place + "/")
    return None


class KeptPackages:
    def __init__(self, folder: str, settings, hub, download):
        """``download(source, path)`` gives the source's answer, as an async context."""
        self.folder, self.settings, self.hub, self.download = Path(folder), settings, hub, download
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._failed: dict[Path, float] = {}
        self._used, self._runs = asyncio.Event(), set()

    def _file(self, source, path: str, sha256: str) -> Path:
        # Named after its content too, because a source can replace a file.
        return self._place(source, f"{path}.{sha256}")

    def _place(self, source, path: str) -> Path:
        return self.folder / source.name / unquote(path).replace(":", "_")  # a server's port, which Windows refuses

    def find(self, source, path: str) -> Path | None:
        """The path has been checked, so it can't leave the folder."""
        place = self._place(source, path)
        found = [file for file in place.parent.glob("*") if file.name.rpartition(".")[0] == place.name]
        return max((file for file in found if SHA256.fullmatch(file.suffix[1:])), key=_age, default=None)

    def used(self, run: str):
        """A run has begun to install, so there may be a lock file that nobody has looked at yet."""
        if run not in self._runs:
            self._runs = {run} if len(self._runs) > 1000 else self._runs | {run}
            self._used.set()

    async def look_often(self):
        while True:
            try:
                await self.look()
            except Exception as error:
                log.warning("Couldn't look which packages to keep: %s", error)
            try:
                async with asyncio.timeout(LOOK_EVERY):
                    await self._used.wait()
                await asyncio.sleep(2)
            except TimeoutError:
                pass
            self._used.clear()

    async def look(self):
        """Get what is missing, and delete what no run needs any more."""
        from .packages import SourceError, check_path

        answer = await self.hub.packages_needed()
        missing = {}
        have = await asyncio.to_thread(self._have)
        for one in answer["packages"]:
            url = one["url"]
            found = locate(self.settings, url)
            if not found:
                if one["keep"] and not self._is_a_teams(url):
                    self._say_once(Path(url), "%s isn't from a package source here, so it can't be kept", url)
                continue
            source, path = found
            try:
                check_path(path.split("/", 2)[2] if source.kind == "pypi" else path)  # after files/ and the server
            except SourceError:
                continue
            if not SHA256.fullmatch(one["sha256"]):
                if one["keep"]:
                    self._say_once(Path(url), "%s has no SHA-256 in the lock file, so it can't be kept", path)
                continue
            file = self._file(source, path, one["sha256"])
            if one["keep"] and file not in have and time.monotonic() > self._failed.get(file, 0):
                missing[file] = source, path, one["sha256"]
        some = asyncio.Semaphore(AT_ONCE)

        async def get(file, about):
            async with some:
                await self._get(file, *about)

        await asyncio.gather(*(get(file, about) for file, about in missing.items()))
        if answer["complete"]:
            # By content, so that a wrong address in the settings doesn't delete anything.
            needed = {one["sha256"] for one in answer["packages"]}
            for file in (file for file in have if file.suffix[1:] not in needed):
                await asyncio.to_thread(file.unlink, True)
                self._audit("package.copy-delete", file)
        self._failed = {file: until for file, until in self._failed.items() if until > time.monotonic()}

    def _is_a_teams(self, address: str) -> bool:
        """Packages that teams published are never deleted, so they need no copy."""
        return address.startswith(self.settings.package_gateway["url"].rstrip("/") + "/team/")

    def _have(self) -> set[Path]:
        found = set()
        for file in self.folder.rglob("*"):
            if file.is_file():
                if file.name.endswith(".part"):  # the gateway stopped while it wrote this one
                    file.unlink(missing_ok=True)
                elif SHA256.fullmatch(file.suffix[1:]):
                    found.add(file)
        return found

    async def _get(self, file: Path, source, path: str, sha256: str):
        part = file.with_name(f"{sha256}.part")
        try:
            async with self.download(source, path) as answer:
                if answer.status != 200:
                    raise OSError(f"the source answered {answer.status}")
                found = hashlib.sha256()
                await asyncio.to_thread(part.parent.mkdir, parents=True, exist_ok=True)
                with part.open("wb") as stream:
                    async for chunk in answer.content.iter_chunked(1 << 20):
                        found.update(chunk)
                        await asyncio.to_thread(stream.write, chunk)
                if found.hexdigest() != sha256:
                    raise OSError("it isn't what the lock file says")
                os.replace(part, file)
        except Exception as error:  # one that can't be kept is no reason to give up on the others
            reason = type(error).__name__ if isinstance(error, (aiohttp.ClientError, TimeoutError)) else error
            self._say_once(file, "Can't keep a copy of %s from %s: %s", path, source.name, reason)
            part.unlink(missing_ok=True)
            return
        self._audit("package.keep", file)

    def _say_once(self, key: Path, message: str, *about):
        if time.monotonic() > self._failed.get(key, 0):
            log.warning(message, *about)
            self._failed[key] = time.monotonic() + TRY_AGAIN_AFTER

    def _audit(self, event: str, file: Path):
        source, name = file.relative_to(self.folder).parts[0], file.name.rpartition(".")[0]
        audit.write(event, audit.SYSTEM, target=name, source=source)


def _age(file: Path) -> float:
    return file.stat().st_mtime
