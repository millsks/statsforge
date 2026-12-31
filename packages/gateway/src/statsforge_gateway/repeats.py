"""Runs that are done again only to compare, and copies of what jobs read, for teams that have to keep those.

A repeated run changes nothing. What it saves goes to a folder of its own, which disappears afterward, and the hub gets
a fingerprint to compare. It can read the data as it is now, or the copies of what the first run read.
"""

import asyncio
import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path

import pyarrow as pa
from pyarrow import fs

from .history import ACCOUNT, Fingerprint, asked, of_bytes
from .objects import ObjectStorage
from .rules import RequestError

log = logging.getLogger("statsforge.repeats")
RUN = "run-"  # what a job's session is called, followed by the run's ID
SCRATCH_FOR = 26 * 3600  # seconds; longer than a run usually takes
UNUSED_AFTER = 2 * 3600  # a copy's record can arrive a little later than the copy
CHUNK = 1 << 20
FOLDER = "saved"


def is_run(caller) -> bool:
    return caller.username.startswith(ACCOUNT) and caller.server.startswith(RUN)


class Copies:
    """Where copies are kept: a folder that only this gateway can reach, or a place in object storage."""

    def __init__(self, place: str, storage: ObjectStorage | None):
        self._bucket = place.startswith("s3://")
        self._folder, self._storage = place.removeprefix("s3://").rstrip("/"), storage
        if not self._bucket:
            Path(self._folder).mkdir(parents=True, exist_ok=True, mode=0o700)
            self._folder = Path(self._folder).as_posix()  # listings have / on Windows too

    def _files(self) -> fs.FileSystem:
        return self._storage.files() if self._bucket else fs.LocalFileSystem()

    def _path(self, team: str, name: str) -> str:
        return f"{self._folder}/{team}/{name[:2]}/{name}.arrow"

    def save(self, team: str, stream) -> str:
        """The name is what the copy holds, so the same data is kept once, and a changed copy is noticed."""
        name = of_bytes(stream, whole=True)
        path = self._path(team, name)
        try:
            files = self._files()
            found = files.get_file_info(path)
            if found.type == fs.FileType.File and not _is_old(found):
                return name  # an old one is written again, so that it isn't deleted before its new record arrives
            part = path if self._bucket else f"{path}.{uuid.uuid4().hex}.part"  # two jobs can save the same one at once
            if not self._bucket:
                files.create_dir(path.rpartition("/")[0])
            stream.seek(0)
            with files.open_output_stream(part) as target:
                while chunk := stream.read(CHUNK):
                    target.write(chunk)
            if not self._bucket:  # so that nobody ever finds half of one
                os.replace(part, path)
        except OSError as error:
            log.error("Can't keep a copy of what a job read: %s", error)
            raise RequestError(503, "The copy that this team has to keep of its data couldn't be saved.") from None
        return name

    def load(self, team: str, name: str, sink):
        try:
            with self._files().open_input_stream(self._path(team, name)) as source:
                while chunk := source.read(CHUNK):
                    sink.write(chunk)
        except OSError as error:
            log.error("Can't read a copy: %s", error)
            raise RequestError(409, "The copy of what that run read is gone.") from None
        if of_bytes(sink, whole=True) != name:
            raise RequestError(409, "The copy of what that run read has been changed, so it can't be used.")

    def old(self) -> dict[str, list[str]]:
        """Copies that are no longer new, for each team."""
        found = {}
        files = self._files()
        for item in files.get_file_info(fs.FileSelector(self._folder, recursive=True, allow_not_found=True)):
            if item.type == fs.FileType.File and _is_old(item):
                if item.path.endswith(".part"):  # the gateway stopped while it wrote this one
                    files.delete_file(item.path)
                parts = item.path.removeprefix(self._folder).strip("/").split("/")
                if len(parts) == 4 and parts[3].endswith(".arrow"):
                    found.setdefault("/".join(parts[:2]), []).append(parts[3].removesuffix(".arrow"))
        return found

    def delete(self, team: str, name: str):
        files, path = self._files(), self._path(team, name)
        if _is_old(files.get_file_info(path)):  # unless a job has just read the same data again
            files.delete_file(path)


def _is_old(item: fs.FileInfo) -> bool:
    return item.type == fs.FileType.File and time.time() - item.mtime_ns / 1e9 > UNUSED_AFTER


class _Scratch(ObjectStorage):
    """Tables that a repeated run saved, so that it can read them again itself."""

    def __init__(self, folder: Path, new_name):
        super().__init__({}, key=lambda: None, new_name=new_name)
        self._local = fs.SubTreeFileSystem(str(folder), fs.LocalFileSystem())

    def files(self):
        return self._local


class Repeat:
    """One repeated run."""

    def __init__(self, about: dict, folder: Path, new_name):
        self.inputs, self.folder = about["inputs"], folder
        self._reads = {}
        for read in about["reads"]:
            self._reads.setdefault((read["name"], read["asked_hash"]), []).append(read)
        self._scratch, self._saved, self._added = _Scratch(folder, new_name), set(), set()

    def has(self, library: str, table: str) -> bool:
        name = f"{library}.{table.lower()}"
        if name in self._added:
            raise RequestError(409, f"A repeated run can't read {name}, because it added rows to it before.")
        return name in self._saved

    def tables(self, library: str) -> set[str]:
        return {name.partition(".")[2] for name in self._saved if name.partition(".")[0] == library}

    def _place(self, library: str) -> str:
        return f"{FOLDER}/{library}"

    def read_saved(self, caller, library: str, table: str, request: dict, sink, most: int):
        if {"by", "stats"} & set(request):
            raise RequestError(409, "A repeated run can't add up a table that it saved itself.")
        return self._scratch.read(caller, self._place(library), table.lower(), request, sink, most)

    def describe_saved(self, caller, library: str, table: str):
        return self._scratch.describe(caller, self._place(library), table.lower())

    def save(self, caller, kind: str, library: str, table: str, mode: str, source) -> tuple[int, str]:
        """Works out what would have been saved. The fingerprint is made as for a real save, to compare them."""
        source.seek(0)
        rows, found = 0, Fingerprint()
        try:
            for batch in pa.ipc.open_stream(source):
                rows += batch.num_rows
                if kind == "postgres":
                    found.add(zip(*(column.to_pylist() for column in batch.columns), strict=True))
        except pa.ArrowInvalid:
            raise RequestError(400, "The data isn't an Arrow stream.") from None
        name = f"{library}.{table.lower()}"
        if mode == "append":
            self._added.add(name)
        else:
            (self.folder / FOLDER / library).mkdir(parents=True, exist_ok=True)
            source.seek(0)
            self._scratch.write(caller, self._place(library), table.lower(), mode, source)
            self._saved.add(name)
        return rows, str(found) if kind == "postgres" else of_bytes(source)

    def copy_of(self, library: str, table: str, request: dict, rules: str) -> dict:
        """The record of the copy that the first run read in the same way."""
        name = f"{library}.{table.lower()}"
        found = self._reads.get((name, asked(request)["asked_hash"]))
        if not found:
            raise RequestError(409, f"The first run didn't read {name} like this, so there is no copy.")
        read = found.pop(0) if len(found) > 1 else found[0]
        if read["rules"] != rules:
            # Someone may have lost access to part of it since then, and the copy would still show that.
            raise RequestError(409, f"The data rules for {name} have changed since then, so its copy can't be used.")
        return read


class Repeats:
    def __init__(self, hub, copies: Copies | None, new_name):
        self.hub, self.copies, self._new_name = hub, copies, new_name
        self._known: dict[str, asyncio.Task] = {}
        self._folder = Path(tempfile.mkdtemp(prefix="statsforge-repeats-"))

    async def of(self, caller) -> Repeat | None:
        """The repeated run behind a request, or None for everything else. Asked once for each run."""
        if not is_run(caller):
            return None
        if caller.server not in self._known:
            self._tidy()
            self._known[caller.server] = asyncio.ensure_future(self._ask(caller.server))
        try:
            return await asyncio.shield(self._known[caller.server])
        except Exception:
            self._known.pop(caller.server, None)
            # Going on as if it were an ordinary run could change real tables.
            raise RequestError(503, "The hub isn't answering. Try again shortly.") from None

    async def _ask(self, server: str) -> Repeat | None:
        about = await self.hub.repeat(server.removeprefix(RUN))
        if not about["repeat"]:
            return None
        folder = self._folder / server
        folder.mkdir()
        return Repeat(about, folder, self._new_name)

    def _tidy(self):
        for folder in self._folder.iterdir():
            if time.time() - folder.stat().st_mtime > SCRATCH_FOR:
                shutil.rmtree(folder, ignore_errors=True)
                self._known.pop(folder.name, None)
        while len(self._known) > 10_000:
            oldest = next(iter(self._known))
            if (self._folder / oldest).exists():
                break
            del self._known[oldest]

    async def delete_old_copies(self):
        """Once an hour. The hub says which ones no record needs any more."""
        while self.copies:
            await asyncio.sleep(3600)
            try:
                await self.look_at_copies()
            except Exception as error:
                log.warning("Old copies weren't looked at: %s", error)

    async def look_at_copies(self):
        for team, names in (await asyncio.to_thread(self.copies.old)).items():
            for start in range(0, len(names), 500):
                for name in await self.hub.not_needed(team, names[start : start + 500]):
                    await asyncio.to_thread(self.copies.delete, team, name)
                    log.info("audit %s", json.dumps({"event": "copy-deleted", "team": team, "copy": name}))

    def close(self):
        shutil.rmtree(self._folder, ignore_errors=True)


def rules_for(rules, caller, schema: str, table: str) -> str:
    """Changes when what this caller may see of a table could have changed."""
    about = [
        (repr(rule), sorted(caller.claims & rule.claims))
        for rule in rules
        if rule.schema == schema and rule.covers(table)
    ]
    return hashlib.sha256(repr(sorted(about)).encode()).hexdigest() if about else ""
