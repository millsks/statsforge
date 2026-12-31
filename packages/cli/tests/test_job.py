"""`statsforge job run`, against a stand-in for the hub."""

import base64
import json
import os
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from statsforge import job
from statsforge.main import main

ENDED = {"done": True, "state": "succeeded", "reason": "", "log": "42 rows\n", "hidden": ""}
GOING = ENDED | {"done": False, "state": "running"}


class Hub:
    def __init__(self, *answers):
        self.answers, self.got, hub = list(answers), [], self

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                hub.got.append((self.command, self.path, self.headers.get("Authorization"), body))
                status, content = hub.answers.pop(0) if len(hub.answers) > 1 else hub.answers[0]
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(content).encode())

            do_GET = do_POST = do_DELETE = answer

            def log_message(self, *arguments):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(job.time, "sleep", lambda seconds: None)
    (tmp_path / "secret").write_text("s3cret\n")

    def start(hub, *more):
        signed = ("--client-id", "autosys", "--secret-file", str(tmp_path / "secret"))
        return main(["job", "run", "retail/fraud", "daily", "--url", hub.url, *signed, *more])

    return start


@pytest.mark.parametrize(
    ("end", "code", "said"),
    [
        (ENDED, 0, "42 rows"),
        (ENDED | {"state": "failed", "reason": "The program ended with code 3."}, 1, "[failed] The program ended"),
        (ENDED | {"state": "stopped", "reason": "Stopped by ana."}, 1, "Stopped by ana."),
        (ENDED | {"log": "", "hidden": "Its log is hidden."}, 0, "Its log is hidden."),
    ],
)
def test_the_exit_code_says_how_it_went(run, capsys, end, code, said):
    hub = Hub((201, {"id": "ab1"}), (200, GOING), (200, end))
    assert run(hub, "--due", "2026-12-30T17:00:00-06:00") == code
    assert said in capsys.readouterr().out
    method, path, authorization, body = hub.got[0]
    assert (method, path) == ("POST", "/hub/api/statsforge/teams/retail/fraud/jobs/daily/run")
    assert base64.b64decode(authorization.removeprefix("Basic ")) == b"autosys:s3cret"
    assert json.loads(body)["due"].startswith("2026") and json.loads(body)["followers"] is False
    assert hub.got[-1][1] == "/hub/api/statsforge/teams/retail/fraud/runs/ab1"


def test_a_restart_in_between_starts_nothing_twice(run):
    hub = Hub((503, {}), (502, {}), (201, {"id": "ab1"}), (503, {}), (200, ENDED))
    assert run(hub) == 0
    keys = {json.loads(body)["key"] for method, _, _, body in hub.got if method == "POST"}
    assert len(keys) == 1 and len(hub.got) == 5


def test_when_statsforge_says_no_or_nothing(run, capsys, monkeypatch):
    assert run(Hub((404, {"message": "No job called 'daily'."}))) == job.REFUSED
    assert "No job called 'daily'." in capsys.readouterr().err
    monkeypatch.setattr(job, "PATIENCE", 0)
    assert run(Hub((503, {}))) == job.AWAY


def test_it_can_leave_or_stop_the_run(run, capsys, monkeypatch):
    hub = Hub((201, {"id": "ab1"}))
    assert run(hub, "--no-wait") == 0 and capsys.readouterr().out == "ab1\n" and len(hub.got) == 1
    hub = Hub((201, {"id": "ab1"}), (200, GOING))
    assert run(hub, "--hours", "0.000001") == job.TOO_LONG and hub.got[-1][0] == "DELETE"


def test_it_can_get_a_token_so_statsforge_never_sees_the_secret(run):
    provider = Hub((200, {"access_token": "a.b.c", "expires_in": 300}))
    hub = Hub((201, {"id": "ab1"}), (200, GOING), (200, ENDED))
    assert run(hub, "--token-url", provider.url) == 0
    assert "client_secret=s3cret" in provider.got[0][3] and len(provider.got) == 1
    assert {authorization for _, _, authorization, _ in hub.got} == {"Bearer a.b.c"}


def test_a_secret_never_goes_out_unencrypted(run, capsys):
    hub = Hub((200, {}))
    hub.url = "http://statsforge.example.com"
    assert run(hub) == job.REFUSED and "https://" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "win32", reason="it stops programs in another way")
def test_stopping_the_command_stops_the_run():
    hub = Hub((201, {"id": "ab1"}), (200, GOING))
    code = "from statsforge.main import main; raise SystemExit(main())"
    environment = os.environ | {"NO_PROXY": "127.0.0.1", "STATSFORGE_URL": hub.url, "STATSFORGE_CLIENT_ID": "a"}
    process = subprocess.Popen(
        [sys.executable, "-c", code, "job", "run", "retail/fraud", "daily"],
        env=environment | {"STATSFORGE_CLIENT_SECRET": "x"},
        stdout=subprocess.PIPE,
        text=True,
    )
    assert "ab1" in process.stdout.readline()
    process.send_signal(signal.SIGTERM)
    assert process.wait(20) == 143 and hub.got[-1][0] == "DELETE"
