"""One person's long reads don't keep everyone else waiting."""

import asyncio
import json
import threading
from types import SimpleNamespace

from statsforge_gateway.access import Caller, Turns
from statsforge_gateway.server import make_app
from tornado.httpclient import AsyncHTTPClient
from tornado.httpserver import HTTPServer
from tornado.testing import bind_unused_port

TEAM = "retail-banking/fraud-analytics"


def test_each_person_and_each_run_has_turns_of_its_own():
    turns = Turns(4)
    ana, ben = Caller("ana", TEAM, True, server=""), Caller("ben", TEAM, True, server="")
    first = turns.of(ana)
    assert first is turns.of(Caller("ana", TEAM, True, server="second")) and first is not turns.of(ben)
    runs = [Caller(f"job:{TEAM}", TEAM, True, server=f"run-{name}") for name in ("a", "b")]
    kept = [turns.of(run) for run in runs]
    assert kept[0] is not kept[1] and kept[0] is turns.of(runs[0])
    del first
    assert turns.of(ana) is not None  # one that nobody uses is forgotten, and made again


def test_someone_with_many_long_reads_only_waits_for_themselves():
    busy, most, lock, go = 0, 0, threading.Lock(), threading.Event()

    class Store:
        def tables(self, caller, place):
            nonlocal busy, most
            if caller.username == "ben":
                return ["seen"]
            with lock:
                busy += 1
                most = max(most, busy)
            assert go.wait(20)
            with lock:
                busy -= 1
            return ["slow"]

    class Hub:
        async def caller(self, token):
            return Caller(token, TEAM, True)

    team = SimpleNamespace(libraries={"data": {"kind": "postgres", "schema": "fraud"}})
    settings = SimpleNamespace(current=SimpleNamespace(team=lambda key: team))

    async def check():
        server = HTTPServer(make_app(settings, Hub(), {"postgres": Store()}, reads_per_person=2))
        socket, port = bind_unused_port()
        server.add_socket(socket)
        client = AsyncHTTPClient(force_instance=True, max_clients=50)

        async def ask(name):
            address = f"http://127.0.0.1:{port}/v1/libraries/data/tables"
            answer = await client.fetch(address, headers={"Authorization": f"token {name}"}, request_timeout=30)
            return json.loads(answer.body)["tables"]

        slow = [asyncio.create_task(ask("ana")) for _ in range(12)]
        try:
            while busy < 2:
                await asyncio.sleep(0.01)
            async with asyncio.timeout(10):
                assert await ask("ben") == ["seen"]
            assert not any(task.done() for task in slow)
        finally:
            go.set()
        assert await asyncio.gather(*slow) == [["slow"]] * 12
        assert most == 2
        server.stop()

    asyncio.run(check())
