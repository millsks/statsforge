import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

pytest.importorskip("jupyter_server", reason="sessions don't run here")

from statsforge_sas.idle import TimeLeft

HOUR = 3600


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


def test_time_left():
    clock = Clock()
    limits = TimeLeft(4 * HOUR, clock=clock)
    assert (limits.left(), limits.warning) == ((4 * HOUR, "idle"), 600)
    clock.now += 3 * HOUR
    limits.use(clock.now - 2 * HOUR)  # a kernel that finished two hours ago
    assert limits.left() == (2 * HOUR, "idle")
    limits.use(clock.now - 9 * HOUR)  # older news changes nothing
    assert limits.left() == (2 * HOUR, "idle")
    limits.use()
    assert limits.left() == (4 * HOUR, "idle")


def test_the_nearest_end_counts():
    clock = Clock()
    assert TimeLeft(4 * HOUR, clock.now + HOUR, clock).left() == (HOUR, "limit")
    assert TimeLeft(4 * HOUR, clock.now + 9 * HOUR, clock).left() == (4 * HOUR, "idle")
    assert TimeLeft(0, clock=clock).left() == (None, "")


class Server:
    """A real Jupyter Server, with a limit counted in seconds."""

    def __init__(self, folder, seconds=8.0, **extra):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        environment = {**os.environ, "STATSFORGE_IDLE_HOURS": str(seconds / HOUR), **extra}
        environment |= {"JUPYTER_CONFIG_DIR": str(folder / "config"), "JUPYTER_RUNTIME_DIR": str(folder / "run")}
        self.log = open(folder / "log.txt", "w+")  # noqa: SIM115
        options = [
            f"--port={self.port}",
            "--IdentityProvider.token=t",
            "--no-browser",
            f"--ServerApp.root_dir={folder}",
        ]
        extension = "--ServerApp.jpserver_extensions={'statsforge_sas.server': True}"
        root = ["--allow-root"] if hasattr(os, "geteuid") and os.geteuid() == 0 else []
        command = [sys.executable, "-m", "jupyter_server", *options, extension, *root]
        self.process = subprocess.Popen(command, env=environment, stdout=self.log, stderr=self.log)
        for _ in range(120):
            try:
                self.ask("api/status")
                break
            except OSError:
                time.sleep(0.25)
        self.started = time.monotonic()

    def ask(self, path, method="GET", body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": "token t", "Content-Type": "application/json"}
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/{path}", data, headers, method=method)  # noqa: S310
        with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310
            return json.loads(answer.read() or "null")

    def stops_within(self, seconds):
        try:
            return self.process.wait(seconds) == 0
        except subprocess.TimeoutExpired:
            return False

    def close(self):
        self.process.kill()
        self.process.wait()
        self.log.close()


@pytest.fixture
def start(tmp_path):
    servers = []

    def make(**options):
        servers.append(Server(tmp_path, **options))
        return servers[-1]

    yield make
    for server in servers:
        server.close()


def test_an_unused_session_stops_although_a_tab_keeps_asking(start):
    server = start()
    warned = False
    for _ in range(40):
        if server.process.poll() is not None:
            break
        try:
            server.ask("api/kernels"), server.ask("api/sessions"), server.ask("api/contents")
            warned |= server.ask("statsforge/time-left")["warn"]
        except OSError:
            pass
        time.sleep(0.5)
    assert server.process.poll() == 0 and warned
    server.log.seek(0)
    assert "nobody is using this session" in server.log.read()


def test_saying_that_someone_is_there_keeps_it(start):
    server = start()
    for _ in range(12):
        time.sleep(1)
        assert server.ask("statsforge/time-left", "POST")["seconds"] > 7
    assert server.stops_within(15)


def test_saving_a_file_counts_until_the_warning(start):
    server = start()
    text = {"type": "file", "format": "text", "content": "x = 1"}
    for _ in range(3):
        time.sleep(3)
        server.ask("api/contents/a.py", "PUT", text)
    assert server.ask("statsforge/time-left")["seconds"] > 7
    while not server.ask("statsforge/time-left")["warn"]:
        time.sleep(0.2)
    server.ask("api/contents/a.py", "PUT", text)  # JupyterLab saves everything when it warns
    assert server.ask("statsforge/time-left")["warn"]


def test_running_code_keeps_it(start, tmp_path):
    server = start(seconds=20)  # a kernel can take 10 seconds to start on a busy computer
    kernel = server.ask("api/kernels", "POST", {"name": "python3"})["id"]
    from jupyter_client import BlockingKernelClient

    client = BlockingKernelClient(connection_file=str(tmp_path / "run" / f"kernel-{kernel}.json"))
    client.load_connection_file()
    client.start_channels()
    try:
        client.wait_for_ready(30)
        client.execute("import time; time.sleep(26)")
        time.sleep(23)
        assert server.process.poll() is None
        assert server.stops_within(40)  # once it has finished, and nobody came back
    finally:
        client.stop_channels()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows terminals work differently")
def test_a_program_in_a_terminal_keeps_it_but_a_shell_does_not(start, tmp_path):
    from statsforge_sas.idle import _runs_something

    waiting = subprocess.Popen(["sh", "-c", "sh; true"], stdin=subprocess.PIPE)
    working = subprocess.Popen(["sh", "-c", "sleep 30; true"])
    try:
        time.sleep(0.5)
        assert (_runs_something(waiting.pid), _runs_something(working.pid)) == (False, True)
    finally:
        waiting.stdin.close()
        subprocess.run(["pkill", "-P", str(working.pid)])
        waiting.wait(), working.wait()

    server = start()
    server.ask("api/terminals", "POST", {})
    assert server.stops_within(20)


def test_the_longest_time_stops_even_a_busy_session(start):
    server = start(STATSFORGE_STOP_AT=str(int(time.time()) + 8))
    while server.process.poll() is None and time.monotonic() - server.started < 20:
        try:
            left = server.ask("statsforge/time-left", "POST")
        except OSError:
            break
        time.sleep(0.5)
    assert left["reason"] == "limit" and server.stops_within(5)


def test_no_limit(start):
    server = start(seconds=0)
    assert server.ask("statsforge/time-left") == {"seconds": None, "reason": "", "warn": False, "again": 60}
