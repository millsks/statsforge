"""Runs that are done again without changing anything, and copies of what jobs read."""

import asyncio
import io
import os
import re
import sys
import time
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pytest

pytest.importorskip("aiohttp")

from statsforge_gateway.access import Caller
from statsforge_gateway.history import Fingerprint, asked
from statsforge_gateway.repeats import Copies, Repeats, rules_for
from statsforge_gateway.rules import RequestError
from statsforge_hub.settings import DataRule

NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
JOB = Caller("job:retail:fraud", "retail/fraud", True, frozenset({"app:east"}), "run-00112233445566ff", "x")
READ = {"columns": None, "where": [], "limit": None}
MOST = 1 << 30


class Hub:
    def __init__(self, about=None, unused=()):
        self.about, self.unused, self.asked = about, unused, 0

    async def repeat(self, run):
        self.asked += 1
        if self.about is None:
            raise OSError
        return self.about

    async def not_needed(self, team, copies):
        return [one for one in copies if one in self.unused]


def body(frame):
    table, stream = pa.Table.from_pandas(frame, preserve_index=False), io.BytesIO()
    with pa.ipc.new_stream(stream, table.schema) as writer:
        writer.write_table(table)
    return stream


def frame_in(stream):
    stream.seek(0)
    return pa.ipc.open_stream(stream).read_pandas()


@pytest.fixture
def repeat():
    repeats = Repeats(Hub({"repeat": True, "inputs": "now", "reads": []}), None, NAME)
    yield asyncio.run(repeats.of(JOB))
    repeats.close()


def test_what_it_saves_can_be_read_again_and_goes_nowhere_else(repeat):
    frame = pd.DataFrame({"id": [1, 2], "region": ["EAST", "WEST"]})
    rows, found = repeat.save(JOB, "postgres", "warehouse", "Result", "create", body(frame))
    expected = Fingerprint()
    expected.add([(2, "WEST"), (1, "EAST")])
    assert (rows, found) == (2, str(expected))  # as for a real save
    assert repeat.has("warehouse", "RESULT") and not repeat.has("lake", "result")
    assert repeat.tables("warehouse") == {"result"}
    sink = io.BytesIO()
    repeat.read_saved(JOB, "warehouse", "result", READ | {"where": [["region", "=", "EAST"]]}, sink, MOST)
    assert frame_in(sink)["id"].tolist() == [1]
    with pytest.raises(RequestError, match="can't add up"):
        repeat.read_saved(JOB, "warehouse", "result", {"by": ["region"], "stats": []}, sink, MOST)
    with pytest.raises(RequestError, match="already exists"):
        repeat.save(JOB, "postgres", "warehouse", "result", "create", body(frame))
    assert repeat.save(JOB, "postgres", "warehouse", "log", "append", body(frame))[0] == 2
    with pytest.raises(RequestError, match="added rows"):
        repeat.has("warehouse", "log")


def test_only_runs_can_be_repeated_runs():
    async def check():
        hub = Hub({"repeat": False})
        repeats = Repeats(hub, None, NAME)
        assert await repeats.of(replace(JOB, username="ana")) is None and hub.asked == 0
        assert await repeats.of(JOB) is None and await repeats.of(JOB) is None and hub.asked == 1
        repeats.close()
        # Not knowing isn't the same as no. Otherwise a restart of the hub could let one change real tables.
        away = Repeats(Hub(), None, NAME)
        for _ in range(2):
            with pytest.raises(RequestError, match="isn't answering"):
                await away.of(JOB)
        assert away.hub.asked == 2
        away.close()

    asyncio.run(check())


def test_copies_are_kept_once_and_checked(tmp_path):
    copies = Copies(str(tmp_path / "copies"), None)
    assert sys.platform == "win32" or (tmp_path / "copies").stat().st_mode & 0o077 == 0
    stream = body(pd.DataFrame({"n": [1, 2, 3]}))
    name = copies.save("retail/fraud", stream)
    assert copies.save("retail/fraud", stream) == name
    (file,) = [path for path in (tmp_path / "copies").rglob("*") if path.is_file()]
    sink = io.BytesIO()
    copies.load("retail/fraud", name, sink)
    assert frame_in(sink)["n"].tolist() == [1, 2, 3]
    with pytest.raises(RequestError, match="is gone"):
        copies.load("retail/other", name, io.BytesIO())
    file.write_bytes(file.read_bytes()[:-1] + b"x")
    with pytest.raises(RequestError, match="has been changed"):
        copies.load("retail/fraud", name, io.BytesIO())


def test_a_copy_that_cannot_be_saved_stops_the_job(tmp_path):
    copies = Copies(str(tmp_path / "copies"), None)
    (tmp_path / "copies/retail").write_text("in the way")
    with pytest.raises(RequestError, match="couldn't be saved"):
        copies.save("retail/fraud", body(pd.DataFrame({"n": [1]})))


def test_copies_go_when_no_record_needs_them(tmp_path):
    copies = Copies(str(tmp_path / "copies"), None)
    names = [copies.save("retail/fraud", body(pd.DataFrame({"n": [number]}))) for number in range(3)]
    files = {path.stem: path for path in Path(tmp_path / "copies").rglob("*.arrow")}
    for name in names[:2]:  # the third is new, so its record may still be on its way
        os.utime(files[name], (time.time() - 9000,) * 2)
    repeats = Repeats(Hub(unused=(names[0], names[2])), copies, NAME)
    asyncio.run(repeats.look_at_copies())
    assert [files[name].exists() for name in names] == [False, True, True]
    # Old data that is read again counts as new, and what a stopped gateway left behind goes.
    left = files[names[1]].with_suffix(".arrow.1.part")
    left.write_text("half")
    os.utime(left, (time.time() - 9000,) * 2)
    assert copies.save("retail/fraud", body(pd.DataFrame({"n": [1]}))) == names[1]
    copies.delete("retail/fraud", names[1])
    assert copies.old() == {} and files[names[1]].exists() and not left.exists()
    repeats.close()


def test_the_copy_of_the_same_read_and_only_under_the_same_rules():
    reads = [
        {"name": "warehouse.alerts", "asked_hash": asked(READ)["asked_hash"], "copy": copy, "rules": "r", "rows": 1}
        for copy in ("first", "second")
    ]
    repeats = Repeats(Hub({"repeat": True, "inputs": "then", "reads": reads}), None, NAME)
    repeat = asyncio.run(repeats.of(JOB))
    # It read the table twice, and it had changed in between.
    assert [repeat.copy_of("warehouse", "Alerts", READ, "r")["copy"] for _ in range(3)] == ["first", "second", "second"]
    with pytest.raises(RequestError, match="didn't read warehouse.alerts like this"):
        repeat.copy_of("warehouse", "alerts", READ | {"limit": 1}, "r")
    with pytest.raises(RequestError, match="have changed since then"):
        repeat.copy_of("warehouse", "alerts", READ, "other")
    repeats.close()


def test_which_changes_make_a_copy_unusable():
    rule = DataRule("r", "fraud", ("customers",), unless=("app:all",), rows_by="region", rows={"app:east": ("EAST",)})
    now = rules_for([rule], JOB, "fraud", "Customers")
    assert now and rules_for([rule], JOB, "fraud", "alerts") == "" == rules_for([rule], JOB, "credit", "customers")
    assert rules_for([rule], replace(JOB, claims=frozenset({"app:east", "other"})), "fraud", "customers") == now
    assert rules_for([rule], replace(JOB, claims=frozenset()), "fraud", "customers") != now  # lost access
    assert rules_for([replace(rule, hide=("name",))], JOB, "fraud", "customers") != now  # a stricter rule
    assert rules_for([], JOB, "fraud", "customers") != now
