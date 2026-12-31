"""Tells the hub how much memory this session uses, and once a day how large the team's folder is."""

import asyncio
import os
import time
from pathlib import Path

import psutil
from tornado.ioloop import PeriodicCallback

from .records import tell_hub

EVERY = 15  # seconds between looks at the memory
SAY_AGAIN = 3600  # seconds, even if it hasn't grown
LONGEST = 600  # seconds for measuring the folder


def memory() -> int:
    """Of JupyterLab, the kernels, terminals and everything that they started."""
    here, total = psutil.Process(), 0
    for one in (here, *here.children(recursive=True)):
        try:
            total += one.memory_info().rss
        except psutil.Error:  # it has just ended
            continue
    return total


def folder_size(folder: str | Path, longest: float = LONGEST, clock=time.monotonic) -> int | None:
    """None if it takes too long. A number that leaves out half of the files would be worse than none."""
    until, total, left = clock() + longest, 0, [folder]
    while left:
        try:
            with os.scandir(left.pop()) as entries:
                for entry in entries:
                    if clock() > until:
                        return None
                    if entry.is_dir(follow_symlinks=False):
                        left.append(entry.path)
                    else:
                        total += entry.stat(follow_symlinks=False).st_size
        except OSError:  # it's gone, or not for this person
            continue
    return total


class Reporter:
    def __init__(self, folder: str, tell=tell_hub, used=memory, clock=time.monotonic):
        self.folder, self.tell, self.used, self.clock = folder, tell, used, clock
        self.most, self.said, self.said_at = 0, 0, -SAY_AGAIN
        self._busy = False

    async def look(self):
        self.most = max(self.most, self.used())
        # Not at each look, and still soon enough for a session that ends shortly after.
        if self._busy or (self.most < self.said * 1.1 and self.clock() - self.said_at < SAY_AGAIN):
            return
        self._busy = True
        try:
            most, before = self.most, (self.said, self.said_at)
            self.most, self.said, self.said_at = 0, most, self.clock()
            answer = await asyncio.to_thread(self.tell, "usage", {"memory": most})
            if answer is None:  # the hub is away, or this session has only just got its network. The next look tries.
                self.most, (self.said, self.said_at) = max(self.most, most), before
                return
            if answer.get("measure") and self.folder:
                size = await asyncio.to_thread(folder_size, self.folder)
                if size is not None:
                    await asyncio.to_thread(self.tell, "usage", {"memory": most, "folder": size})
        finally:
            self._busy = False


def watch():
    reporter = Reporter(os.environ.get("STATSFORGE_TEAM_FOLDER", ""))
    timer = PeriodicCallback(reporter.look, EVERY * 1000)
    timer.start()
    return timer
