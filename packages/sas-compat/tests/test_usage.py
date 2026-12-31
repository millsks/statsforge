"""What a session says about itself."""

import asyncio
import os
import subprocess
import sys

import pytest

pytest.importorskip("jupyter_server", reason="Only sessions report what they use")

from statsforge_sas import usage


class Hub:
    def __init__(self, folder="", measure=False):
        self.told, self.now, self.memory, self.measure = [], 0.0, 100, measure
        self.reporter = usage.Reporter(str(folder), self.tell, lambda: self.memory, lambda: self.now)

    def tell(self, what, body):
        assert what == "usage"
        self.told.append(body)
        return {"measure": self.measure and "folder" not in body}

    def look(self, memory, seconds=15):
        self.now += seconds
        self.memory = memory
        asyncio.run(self.reporter.look())


def test_it_tells_when_it_grows_and_once_an_hour():
    hub = Hub()
    for memory in (100, 105, 90, 200, 150):
        hub.look(memory)
    assert [one["memory"] for one in hub.told] == [100, 200]
    hub.look(120, 3600)
    assert hub.told[-1] == {"memory": 150}  # the most since the last time


def test_it_tries_again_if_nobody_answered():
    hub = Hub()
    tell, tried = hub.reporter.tell, []
    hub.reporter.tell = lambda what, body: tried.append(body)
    hub.look(200)
    hub.look(120)
    hub.reporter.tell = tell
    hub.look(100)
    hub.look(100)
    assert tried == [{"memory": 200}] * 2 and hub.told == [{"memory": 200}]


def test_it_measures_the_folder_when_asked(tmp_path):
    (tmp_path / "deep" / "er").mkdir(parents=True)
    (tmp_path / "one.txt").write_bytes(b"x" * 10)
    (tmp_path / "deep" / "er" / "two.txt").write_bytes(b"x" * 32)
    if os.name != "nt":
        (tmp_path / "around").symlink_to(tmp_path)  # would go on forever
    links = sum(one.lstat().st_size for one in tmp_path.iterdir() if one.is_symlink())
    hub = Hub(tmp_path, measure=True)
    hub.look(100)
    assert hub.told == [{"memory": 100}, {"memory": 100, "folder": 42 + links}]


def test_a_folder_that_takes_too_long_has_no_size(tmp_path):
    for name in range(5):
        (tmp_path / str(name)).write_bytes(b"x")
    ticks = iter(range(100))
    assert usage.folder_size(tmp_path, 3, lambda: next(ticks)) is None
    assert usage.folder_size(tmp_path / "missing") == 0


def test_memory_includes_what_it_started():
    before = usage.memory()
    code = "x = bytearray(80_000_000); print(1, flush=True); input()"
    child = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        child.stdout.readline()
        assert usage.memory() - before > 60_000_000
    finally:
        child.communicate(b"\n")
