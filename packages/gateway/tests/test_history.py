"""What the gateway tells the hub about reads and saves, also when the hub is away."""

import asyncio
import json

import pytest

pytest.importorskip("aiohttp")

from statsforge_gateway.access import Caller, decide
from statsforge_gateway.history import Fingerprint, History, asked, of_files
from tornado.httpclient import HTTPClientError

ANA = Caller("ana", "retail/fraud", True, server="risk", started="2026-12-30T12:00:00.000000Z")
PROGRAM = "ab" * 16


def of(*rows):
    found = Fingerprint()
    found.add(rows)
    return str(found)


def test_the_same_rows_have_the_same_fingerprint_in_any_order():
    first, second = (1, "EAST", 2.5, None), (2, "WEST", 0.1, None)
    assert of(first, second) == of(second, first)
    assert len({of(first), of(second), of(first, second), of(first, first), of()}) == 5
    assert of((1, "EAST", 2.5, "")) != of(first)
    assert of_files([("a", 1, 5), ("b", 2, 6)]) == of_files([("b", 2, 6), ("a", 1, 5)]) != of_files([("a", 1, 5)])


def test_values_in_filters_are_left_out():
    request = {"columns": ["id"], "where": [["account", "=", "1111222233334444"]], "limit": None}
    found = asked(request)
    assert found["asked"] == {"columns": ["id"], "filters": ["account ="]} and "1111" not in json.dumps(found)
    assert found["asked_hash"] != asked(request | {"where": [["account", "=", "2"]]})["asked_hash"]


def test_the_session_is_part_of_who_is_calling():
    identity = {"kind": "user", "name": "ana", "scopes": ["access:servers!server=ana/risk"]}
    server = {"ready": True, "started": "2026-12-30T12:00:00.000000Z", "user_options": {"team": "retail/fraud"}}
    caller = decide(identity, {"name": "ana", "groups": ["retail/fraud"], "servers": {"risk": server}})
    assert (caller.server, caller.started) == ("risk", "2026-12-30T12:00:00.000000Z")


class Hub:
    def __init__(self, *problems):
        self.problems, self.got = list(problems), []

    async def record(self, events):
        if self.problems:
            raise self.problems.pop(0)
        self.got += events


def test_records_arrive_in_order_and_a_save_waits_for_its_own(monkeypatch):
    async def check():
        hub = Hub(HTTPClientError(599), OSError())
        history = History(hub)
        history.start()
        history.add(ANA, PROGRAM, kind="read", table="a")
        await history.add_and_wait(ANA, "not a program", kind="save", table="b")
        assert [(one["kind"], one["table"], one["program"]) for one in hub.got] == [
            ("read", "a", PROGRAM),
            ("save", "b", ""),
        ]
        assert (hub.got[0]["person"], hub.got[0]["server"]) == ("ana", "risk")
        await history.stop()

    asyncio.run(check())


def test_a_refused_record_does_not_hold_up_the_rest(caplog):
    async def check():
        hub = Hub(HTTPClientError(400))
        history = History(hub)
        history.start()
        await history.add_and_wait(ANA, PROGRAM, kind="save", table="bad")
        await history.add_and_wait(ANA, PROGRAM, kind="save", table="good")
        assert [one["table"] for one in hub.got] == ["good"]
        await history.stop()

    asyncio.run(check())
    assert "refused 1 records" in caplog.text
