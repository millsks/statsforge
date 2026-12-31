"""Tells the hub what was read and saved, so that people can see later how a table was made.

The hub keeps the records. They go there in the order in which things happened, because a table was made from what was
read before it. Nothing here comes from the session, apart from which of its programs is asking.
"""

import asyncio
import logging
import re
from datetime import UTC, datetime
from hashlib import blake2b, sha256

from tornado.httpclient import HTTPClientError

log = logging.getLogger("statsforge.history")
MOST_WAITING = 100_000  # records, while the hub is away
PATIENCE = 15  # seconds that a save waits for its record
ACCOUNT = "job:"  # scheduled jobs run as names that start like this
PROGRAM = re.compile(r"[0-9a-f]{32}")  # what a session's library calls the program that asks


class Fingerprint:
    """The same for the same rows, in any order. It says whether data changed, and nothing about what is in it."""

    def __init__(self):
        self._sum = 0

    def add(self, rows):
        for row in rows:
            self._sum += int.from_bytes(blake2b(repr(row).encode(errors="replace"), digest_size=16).digest())

    def __str__(self):
        return f"rows:{self._sum % (1 << 128):032x}"


def of_files(files) -> str:
    """For object storage: which files there were, how large, and when each changed."""
    listed = sorted((path, size, str(changed)) for path, size, changed in files)
    return f"files:{sha256(repr(listed).encode()).hexdigest()[:32]}"


def of_bytes(stream, whole: bool = False) -> str:
    """``whole`` is for a name that has to stand for exactly this content."""
    stream.seek(0)
    found = sha256()
    while chunk := stream.read(1 << 20):
        found.update(chunk)
    return found.hexdigest() if whole else f"bytes:{found.hexdigest()[:32]}"


def asked(request: dict) -> dict:
    """What a read asked for, without the values in its filters, because those can be someone's account number."""
    kept = {name: request[name] for name in ("columns", "by", "stats", "limit") if request.get(name)}
    filters = [f"{column} {operator}" for column, operator, _ in request.get("where") or []]
    same = blake2b(repr(sorted(request.items(), key=str)).encode(errors="replace"), digest_size=16).hexdigest()
    return {"asked": kept | ({"filters": filters} if filters else {}), "asked_hash": same}


def moment() -> str:
    return datetime.now(UTC).isoformat()


class History:
    def __init__(self, hub):
        self.hub = hub
        self._waiting: asyncio.Queue = asyncio.Queue(MOST_WAITING)
        self._sending = None

    def start(self):
        self._sending = asyncio.ensure_future(self._send_all())

    async def stop(self):
        try:
            await asyncio.wait_for(self._waiting.join(), 10)
        except TimeoutError:
            log.error("%d records of what was read and saved are lost", self._waiting.qsize())
        self._sending.cancel()

    def add(self, caller, program: str, **event) -> asyncio.Future:
        """The future is done once the hub has it. A read doesn't wait for that."""
        done = asyncio.get_running_loop().create_future()
        about = {"person": caller.username, "team": caller.team, "server": caller.server, "started": caller.started}
        about["program"] = program if PROGRAM.fullmatch(program) else ""
        try:
            self._waiting.put_nowait((about | event, done))
        except asyncio.QueueFull:
            log.error("The hub has been away too long, so a record is lost")
            done.cancel()
        return done

    async def add_and_wait(self, caller, program: str, **event):
        """For a save. If the hub is away for longer, the record still goes there later."""
        await asyncio.wait([self.add(caller, program, **event)], timeout=PATIENCE)

    async def _send_all(self):
        while True:
            batch = [await self._waiting.get()]
            while len(batch) < 200 and not self._waiting.empty():
                batch.append(self._waiting.get_nowait())
            await self._send([event for event, _ in batch])
            for _, done in batch:
                if not done.done():
                    done.set_result(None)
                self._waiting.task_done()

    async def _send(self, events: list[dict]):
        pause = 1
        while True:
            try:
                return await self.hub.record(events)
            except HTTPClientError as error:
                if error.code == 400:  # it will never be accepted, and the ones behind it have to go on
                    log.error("The hub refused %d records", len(events))
                    return None
            except OSError:
                pass
            await asyncio.sleep(pause)
            pause = min(pause * 2, 30)
