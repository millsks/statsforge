"""Packages that teams publish for themselves: a conda channel for each team, kept in a folder.

A version can be published once and never changes, so earlier results can be repeated. Each version has two files:
the package, and an entry that describes it. The entry is written last, and only one can ever have its name, so
several gateways can share a folder and nobody sees half a package.
"""

import hashlib
import io
import json
import os
import re
import tarfile
import uuid
import zipfile
import zlib
from compression import zstd
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

MOST_BYTES = 100 << 20
MOST_DETAILS = 20 << 20  # of the part that describes a package, after unpacking
NAME = re.compile(r"[a-z0-9_][a-z0-9_.-]{0,63}")
VERSION = re.compile(r"[0-9][A-Za-z0-9._+!]{0,63}")
BUILD = re.compile(r"[A-Za-z0-9_.]{1,64}")
FIELDS = ("name", "version", "build", "build_number", "depends", "constrains", "license", "noarch", "timestamp")


class PackageError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def describe(file: Path) -> dict:
    """What a .conda file says about itself. It comes from a session, so nothing in it is trusted."""
    damaged = PackageError(400, "That isn't a conda package, or it's damaged.")
    try:
        with zipfile.ZipFile(file) as package:
            names = [name for name in package.namelist() if re.fullmatch(r"info-[^/]+\.tar\.zst", name)]
            if len(names) != 1:
                raise damaged
            with package.open(names[0]) as packed, zstd.open(packed) as unpacked:
                details = unpacked.read(MOST_DETAILS + 1)
        if len(details) > MOST_DETAILS:
            raise PackageError(413, "The package's description is too large.")
        index = _index(details)
    except (
        zipfile.BadZipFile,
        zlib.error,
        RuntimeError,
        zstd.ZstdError,
        tarfile.TarError,
        EOFError,
        KeyError,
        ValueError,
        OSError,
    ):
        raise damaged from None
    if not isinstance(index, dict):
        raise damaged
    for field, pattern in (("name", NAME), ("version", VERSION), ("build", BUILD)):
        if not isinstance(index.get(field), str) or not pattern.fullmatch(index[field]):
            raise PackageError(400, f"The package's {field} can't be used here: {str(index.get(field))[:80]!r}.")
    if index.get("subdir") != "noarch":
        raise PackageError(400, "Only packages without compiled code can be published for now.")
    for field in ("depends", "constrains"):
        listed = index.get(field) or []
        if not isinstance(listed, list) or not all(isinstance(one, str) for one in listed):
            raise damaged
    return {field: index[field] for field in FIELDS if index.get(field) is not None} | {"subdir": "noarch"}


def _index(details: bytes):
    with tarfile.open(fileobj=io.BytesIO(details), mode="r:") as files:
        found = files.extractfile("info/index.json")
        if found is None:
            raise KeyError
        return json.loads(found.read())


class TeamPackages:
    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self._known: dict[Path, dict] = {}  # entries never change

    def _team(self, team: str) -> Path:
        return self.folder.joinpath(*team.split("/"))

    def entries(self, team: str) -> list[dict]:
        """Everything that a team has published, oldest first."""
        try:
            files = sorted((self._team(team) / "versions").glob("[!.]*.json"))
        except OSError:
            files = []
        for file in files:
            if file not in self._known:
                self._known[file] = json.loads(file.read_text(encoding="utf-8"))
        return sorted((self._known[file] for file in files), key=lambda one: one["published"])

    def publish(self, team: str, name: str, received: Path, username: str) -> dict:
        """Take a package from ``received``, which has to be in the same folder tree."""
        about = describe(received)
        file = f"{about['name']}-{about['version']}-{about['build']}.conda"
        if name != file:
            raise PackageError(400, f"The file should be called {file}.")
        data = received.read_bytes()
        about |= {"sha256": hashlib.sha256(data).hexdigest(), "md5": hashlib.md5(data).hexdigest(), "size": len(data)}  # noqa: S324
        entry = {
            "file": file,
            "about": about,
            "published": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "published_by": username,
        }
        place = self._team(team)
        versions, packages = place / "versions", place / "noarch"
        for folder in (versions, packages):
            folder.mkdir(parents=True, exist_ok=True)
        taken = PackageError(
            409,
            f"{about['name']} {about['version']} is already published, and versions never change. Use a new version.",
        )
        final = versions / f"{about['name']}-{about['version']}.json"
        if final.exists():
            raise taken
        new = versions / f".{uuid.uuid4().hex}.tmp"
        try:
            with new.open("w", encoding="utf-8") as stream:
                json.dump(entry, stream)
                stream.flush()
                os.fsync(stream.fileno())
            stored = packages / f"{about['sha256']}.conda"  # so two people publishing at once can't mix files
            os.replace(received, stored)
            try:
                os.link(new, final)  # unlike a rename, this fails if someone was first
            except FileExistsError:
                raise taken from None
            except OSError:  # some network storage has no links
                with final.open("x", encoding="utf-8") as stream:
                    json.dump(entry, stream)
        finally:
            with suppress(OSError):
                new.unlink()
        return entry

    def file(self, team: str, name: str) -> tuple[Path, dict]:
        for entry in self.entries(team):
            if entry["file"] == name:
                return self._team(team) / "noarch" / f"{entry['about']['sha256']}.conda", entry
        raise PackageError(404, "There is no such package.")

    def receiving(self) -> Path:
        """A new file for a package that is arriving."""
        folder = self.folder / ".receiving"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / uuid.uuid4().hex


def repodata(entries: list[dict], subdir: str) -> dict:
    """The index that Pixi and conda read."""
    listed = {one["file"]: one["about"] for one in entries} if subdir == "noarch" else {}
    return {"info": {"subdir": subdir}, "packages": {}, "packages.conda": listed, "removed": [], "repodata_version": 1}
