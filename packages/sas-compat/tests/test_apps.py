"""The door of a live app, and the functions that publish one."""

import asyncio
import base64
import json
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("jupyter_server", reason="sessions have it")

import requests
from statsforge_sas import app_front, apps, job_runner
from tornado import httpserver, netutil, testing, web, websocket
from tornado.httpclient import AsyncHTTPClient, HTTPClientError, HTTPRequest

TICKET = "7.1000.0123456789abcdef.0123456789"


class Echo(web.RequestHandler):
    """An app that says what reached it."""

    def get(self, path):
        if path == "away":
            self.redirect("/explore?x=1")
            return
        self.set_header("Set-Cookie", "app=1")
        self.set_header("Content-Security-Policy", "default-src *")
        self.set_header("X-Frame-Options", "DENY")
        request = self.request
        self.finish({"path": request.uri, "headers": dict(request.headers), "body": request.body.decode()})

    post = get


class EchoLive(websocket.WebSocketHandler):
    def select_subprotocol(self, offered):
        self.offered = offered
        return offered[0] if offered else None

    def open(self):
        self.write_message(json.dumps(self.offered))

    def on_message(self, message):
        if message == "bye":
            self.close()
        else:
            self.write_message(message, isinstance(message, bytes))


class Hub:
    answer = True

    def __init__(self):
        self.asked = []

    def __call__(self, method, path, json):
        self.asked.append((method, path, json["ticket"]))
        if isinstance(self.answer, Exception):
            raise self.answer
        status = 200 if isinstance(self.answer, bool) else self.answer
        return SimpleNamespace(ok=status == 200, status_code=status, json=lambda: {"welcome": self.answer})


class TheDoor(testing.AsyncHTTPTestCase):
    def get_app(self):
        sockets = netutil.bind_sockets(0, "127.0.0.1")
        httpserver.HTTPServer(web.Application([("/live/ws", EchoLive), ("/(.*)", Echo)])).add_sockets(sockets)
        self.hub, self.time = Hub(), 1000.0
        found = {}

        class Application(web.Application):
            def add_handlers(self, host, rules):
                found["rules"] = rules
                super().add_handlers(host, rules)

        app = Application([], base_url="/user/job%3Aa/app-1/")
        self.door = app_front.add_door(SimpleNamespace(web_app=app))
        self.door._ask, self.door.clock = self.hub, lambda: self.time
        self.door.port, self.door.origin = sockets[0].getsockname()[1], "https://hub.example.com"
        return app

    def address(self, path, ticket=TICKET):
        return f"/user/job%3Aa/app-1/statsforge/app/{ticket}/{path}"

    def test_what_the_app_gets_and_what_the_browser_gets(self):
        headers = {"Cookie": "hub=secret", "Authorization": "token t", "X-Forwarded-For": "10.0.0.1", "Accept": "a/b"}
        answer = self.fetch(self.address("a%2Fb?x=1&y=%20"), headers=headers)
        said = json.loads(answer.body)
        assert said["path"] == "/a%2Fb?x=1&y=%20"
        assert "secret" not in answer.body.decode() and "token t" not in answer.body.decode()
        assert "X-Forwarded-For" not in said["headers"] and said["headers"]["Accept"] == "a/b"
        policy = answer.headers["Content-Security-Policy"]
        here = f"hub.example.com/user/job%3Aa/app-1/statsforge/app/{TICKET}/"
        assert policy.startswith("sandbox allow-scripts allow-downloads; default-src 'none'")
        assert f"connect-src https://{here} wss://{here} data: blob:" in policy and "default-src *" not in policy
        assert "Set-Cookie" not in answer.headers and "X-Frame-Options" not in answer.headers
        assert answer.headers["Referrer-Policy"] == "no-referrer"

    def test_the_rest_of_http(self):
        assert json.loads(self.fetch(self.address("x"), method="POST", body="hello").body)["body"] == "hello"
        assert self.fetch(self.address("x"), method="DELETE").code == 405
        away = self.fetch(self.address("away"), follow_redirects=False)
        assert away.code == 302 and away.headers["Location"] == self.address("explore?x=1")

    def test_without_a_good_ticket_nobody_comes_in(self):
        self.hub.answer = False
        assert self.fetch(self.address("x")).code == 404
        for status in (403, 500):
            self.hub.answer = status
            assert self.fetch(self.address("x")).code == 404
        assert self.fetch(self.address("x", ticket="short")).code == 404
        self.hub.answer, self.door.port = True, 0  # the app hasn't started
        assert self.fetch(self.address("x")).code == 404

    def test_the_hub_is_asked_again_but_can_be_away_for_a_while(self):
        for _ in range(3):
            assert self.fetch(self.address("x")).code == 200
        assert self.hub.asked == [("POST", "own-app/admit", TICKET)]
        self.time += app_front.AGAIN + 1
        self.hub.answer = requests.ConnectionError()
        assert self.fetch(self.address("x")).code == 200
        assert self.fetch(self.address("x", ticket=TICKET + "1")).code == 404  # someone new has to wait
        self.time += app_front.AWAY
        assert self.fetch(self.address("x")).code == 404

    def live(self):
        address = f"ws://127.0.0.1:{self.get_http_port()}{self.address('live/ws')}"
        return websocket.websocket_connect(HTTPRequest(address), subprotocols=["bokeh", "a.b.c"])

    @testing.gen_test
    async def test_messages_go_both_ways(self):
        there = await self.live()
        assert json.loads(await there.read_message()) == ["bokeh", "a.b.c"] and there.selected_subprotocol == "bokeh"
        await there.write_message("hello")
        assert await there.read_message() == "hello"
        await there.write_message(b"\x00\xff", binary=True)
        assert await there.read_message() == b"\x00\xff"
        await there.write_message("bye")
        assert await there.read_message() is None
        await asyncio.sleep(0.05)
        assert not self.door.inside

    @testing.gen_test
    async def test_whoever_may_not_stay_is_shown_out(self):
        there = await self.live()
        await there.read_message()
        self.hub.answer = False
        await self.door.look()  # the hub said yes a moment ago
        assert self.door.inside
        self.time += app_front.AGAIN + 1
        await self.door.look()
        assert await there.read_message() is None and there.close_code == 1008
        with pytest.raises(HTTPClientError, match="404"):
            await self.live()

    @testing.gen_test
    async def test_an_app_that_is_gone(self):
        self.door.port = testing.bind_unused_port()[1]
        address = f"http://127.0.0.1:{self.get_http_port()}{self.address('x')}"
        answer = await AsyncHTTPClient().fetch(address, raise_error=False)
        assert answer.code in (502, 504)


APP = """
import http.server, os, sys
port = int(sys.argv[sys.argv.index("--port") + 1])
assert sys.argv[sys.argv.index("--address") + 1] == "127.0.0.1", sys.argv
print("serves", sys.argv[1:3], os.environ["STATSFORGE_JOB_PARAMETERS"], flush=True)
server = http.server.HTTPServer(("127.0.0.1", port), http.server.SimpleHTTPRequestHandler)
server.timeout = 20
server.handle_request()  # somebody looked whether it's there
server.handle_request()
raise SystemExit("broken")
"""


@pytest.mark.skipif(sys.platform == "win32", reason="sessions don't run on Windows")
def test_the_runner_says_when_an_app_answers_and_why_it_ended(tmp_path, monkeypatch):
    package = tmp_path / "packages" / "panel"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "__main__.py").write_text(APP)
    monkeypatch.setenv("PYTHONPATH", str(package.parent))
    door, said = SimpleNamespace(port=0, origin=""), []

    def ask(method, body=None):
        if method == "GET":
            about = {"job": "explore", "file": "explore.py", "code": base64.b64encode(b"x").decode(), "seconds": None}
            about |= {"parameters": {"n": 1}, "due": "2027-01-01T00:00:00Z", "time_zone": "", "origin": "https://hub"}
            return about
        said.append(body)
        if body.get("serving"):
            requests.get(f"http://127.0.0.1:{door.port}/", timeout=10)
        return {}

    job_runner.run(ask, tmp_path, every=0.2, door=door)
    assert {"serving": True} in said and door.origin == "https://hub"
    last = said[-1]
    assert last["state"] == "failed" and last["code"] and '"n": 1' in last["log"] and "broken" in last["log"]
    assert "serve" in last["log"]


# --- Publishing


@pytest.fixture
def hub(monkeypatch):
    asked = []
    about = {
        "name": "explore", "title": "Explore", "address": "https://hub/hub/apps/a/b/explore", "enabled": True,
        "shared": True, "needs": ["pii"], "file": "a.py", "author": "ana", "pack": "visualization", "state": "asleep",
        "release": "", "always_on": False, "needs_approval_for": [], "code_hash": "h",
        "changed": "2027-01-01T00:00:00Z",
    }  # fmt: skip

    def ask(method, path, **options):
        asked.append((method, path, options.get("json")))
        if path == "apps":
            return SimpleNamespace(json=lambda: {"apps": [about]})
        if path.endswith("/log"):
            return SimpleNamespace(json=lambda: {"log": "oops\n", "state": "failed", "reason": "It ended."})
        code = {"code": base64.b64encode(b"layout.servable()").decode()} if method == "GET" else {}
        return SimpleNamespace(json=lambda: about | code | {"release": "reports 3"})

    monkeypatch.setattr(apps, "_ask", ask)
    return asked


def test_publishing_says_who_may_open_it(hub, tmp_path):
    program = tmp_path / "a.py"
    program.write_text("layout.servable()")
    made = apps.publish("explore", program, pack="visualization", share=True)
    assert "Opens for your team, and people with its viewer claim, if they also have pii." in repr(made)
    method, path, body = hub[0]
    assert (method, path) == ("PUT", "apps/explore") and base64.b64decode(body["code"]) == b"layout.servable()"
    assert body["share"] is True and body["title"] is None


def test_mistakes_that_can_be_found_before_publishing(hub, tmp_path, monkeypatch):
    program = tmp_path / "a.py"
    program.write_text("print(1)")
    with pytest.raises(apps.AppError, match="no file"):
        apps.publish("explore", tmp_path / "gone.py", pack="visualization")
    with pytest.raises(apps.AppError, match="servable"):
        apps.publish("explore", program, pack="visualization")
    monkeypatch.setitem(sys.modules, "panel", None)
    monkeypatch.setattr(apps.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(apps.AppError, match="need Panel"):
        apps.publish("explore", program)
    assert not hub


def test_looking_approving_and_the_rest(hub, capsys):
    app = apps.look("explore")
    assert "layout.servable()" in repr(app) and app.title == "Explore"
    with pytest.raises(AttributeError):
        app.nothing  # noqa: B018
    apps.approve(app)
    assert hub[-1] == ("POST", "apps/explore/approve", {"code_hash": "h"})
    with pytest.raises(apps.AppError, match="Look at it first"):
        apps.approve("explore")
    assert apps.published()["needs"].tolist() == ["pii"]
    apps.take_down("explore")
    assert "put_back('explore')" in capsys.readouterr().out
    apps.log("explore")
    assert capsys.readouterr().out == "oops\n[failed] It ended.\n"
