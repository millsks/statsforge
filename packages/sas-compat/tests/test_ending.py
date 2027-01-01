"""A session that stops has to end, whatever its threads are doing."""

import subprocess
import sys
import time

import pytest

START = "import threading, time\nfrom statsforge_sas.ending import make_sure\nmake_sure({grace})\n"


def run(code, grace=1, seconds=60):
    began = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-c", START.format(grace=grace) + code], capture_output=True, text=True, timeout=seconds
    )
    return done, time.monotonic() - began


def test_a_thread_that_waits_forever_doesnt_keep_it():
    done, _ = run("threading.Thread(target=threading.Event().wait).start()\nprint('stopped')")
    assert (done.returncode, done.stdout.strip()) == (0, "stopped"), done.stderr


def test_a_thread_gets_time_to_finish():
    done, _ = run("threading.Thread(target=lambda: (time.sleep(1), print('saved'))).start()", grace=20)
    assert (done.returncode, done.stdout.strip()) == (0, "saved"), done.stderr


def test_it_waits_while_the_session_is_used():
    done, took = run("time.sleep(2.5)\nprint('still here')", grace=0)
    assert done.stdout.strip() == "still here" and took > 2.5


def test_a_server_that_stops_while_it_reads_files(tmp_path):
    """What happened: JupyterLab asks for a list of files just when the session stops."""
    pytest.importorskip("jupyter_server", reason="sessions don't run here")
    code = (
        "import sys\n"
        "from jupyter_server.serverapp import ServerApp\n"
        "from anyio import to_thread\n"
        "from statsforge_sas.server import _load_jupyter_server_extension as load\n"
        "server = ServerApp()\n"
        f"options = ['--port=0', '--no-browser', '--allow-root', '--ServerApp.root_dir={tmp_path.as_posix()}']\n"
        "server.initialize(options)\n"
        "load(server)\n"
        "async def read():\n"
        "    server.stop()\n"
        "    await to_thread.run_sync(time.sleep, 2)\n"
        "server.io_loop.add_callback(read)\n"
        "server.start()\n"
    )
    done, _ = run(code, grace=60)
    assert done.returncode == 0, done.stderr[-2000:]
