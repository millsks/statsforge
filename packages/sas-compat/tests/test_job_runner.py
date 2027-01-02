"""What runs inside a job's session. The hub's part is played by a function."""

import base64
import io
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from statsforge_sas import database, job_runner, jobs

if sys.platform == "win32":
    pytest.skip("sessions don't run on Windows", allow_module_level=True)


def run(tmp_path, code, file="job.py", seconds=60, **parameters):
    told = []
    job = {
        "job": "daily", "run": "1", "file": file, "code": base64.b64encode(code.encode()).decode(),
        "parameters": parameters, "due": "2026-12-30T23:00:00Z", "time_zone": "America/Chicago", "seconds": seconds,
    }  # fmt: skip

    def ask(method, body=None):
        if method == "GET":
            return job
        told.append(body)
        return {}

    job_runner.run(ask, tmp_path, every=0.3)
    return told


def test_a_program_gets_its_parameters_and_its_time(tmp_path):
    code = """
from statsforge_sas import jobs
print(jobs.parameters({"region": "EAST", "top": 5}), jobs.scheduled_time())
"""
    (outcome,) = run(tmp_path, code, region="WEST")[-1:]
    assert outcome["state"] == "succeeded" and "output" not in outcome
    assert "{'region': 'WEST', 'top': 5} 2026-12-30 17:00:00-06:00" in outcome["log"]
    assert jobs.parameters({"a": 1}) == {"a": 1} and jobs.scheduled_time() is None  # outside a job


def test_a_program_that_fails_says_so(tmp_path):
    outcome = run(tmp_path, "print('so far', flush=True)\n1 / 0")[-1]
    assert (outcome["state"], outcome["code"]) == ("failed", 1)
    assert "so far" in outcome["log"] and "ZeroDivisionError" in outcome["log"]
    killed = run(tmp_path, "import os; os.kill(os.getpid(), 9)")[-1]
    assert (killed["state"], killed["code"]) == ("failed", -9)


def test_the_log_arrives_while_it_runs(tmp_path):
    told = run(tmp_path, "import time\nprint('first', flush=True)\ntime.sleep(1.5)\nprint('last')")
    assert told[0] == {"log": "first\n"} or told[1] == {"log": "first\n"}
    assert told[-1]["log"] == "first\nlast\n"


def test_it_stops_at_its_limit_with_everything_it_started(tmp_path):
    code = "import subprocess, sys\nsubprocess.run([sys.executable, '-c', 'import time; time.sleep(60)'])"
    outcome = run(tmp_path, code, seconds=1)[-1]
    assert outcome["state"] == "stopped"


def test_it_stops_when_the_hub_no_longer_wants_it(tmp_path):
    def ask(method, body=None):
        if method == "PUT":
            raise job_runner.Gone
        code = f"import time\nprint('x', flush=True)\ntime.sleep(5)\nopen({str(tmp_path / 'late')!r}, 'w')"
        code = base64.b64encode(code.encode()).decode()
        about = {"job": "a", "file": "a.py", "code": code, "parameters": {}, "due": "", "time_zone": "", "seconds": 60}
        return about

    with pytest.raises(job_runner.Gone):
        job_runner.run(ask, tmp_path, every=0.2)
    assert not (tmp_path / "late").exists()


def notebook(*cells):
    source = [
        {"cell_type": "code", "id": f"c{n}", "source": cell, "metadata": {}, "outputs": [], "execution_count": None}
        for n, cell in enumerate(cells)
    ]
    other = {"name": "pixi-kernel-python3", "display_name": "A project", "language": "python"}
    return json.dumps({"cells": source, "metadata": {"kernelspec": other}, "nbformat": 4, "nbformat_minor": 5})


def test_a_notebook_comes_back_with_its_results_even_when_it_fails(tmp_path):
    pytest.importorskip("nbclient")
    outcome = run(tmp_path, notebook("print(6 * 7)", "raise ValueError('no data')", "print('never')"), "a.ipynb")[-1]
    assert outcome["state"] == "failed" and "no data" in outcome["log"] and "Cell 1 finished" in outcome["log"]
    cells = json.loads(base64.b64decode(outcome["output"]))["cells"]
    assert cells[0]["outputs"][0]["text"] == ["42\n"] and cells[1]["outputs"][0]["ename"] == "ValueError"
    assert run(tmp_path, notebook("print(1)"), "a.ipynb")[-1]["state"] == "succeeded"


def test_an_output_that_is_too_large_is_left_out(tmp_path, monkeypatch):
    pytest.importorskip("nbclient")
    monkeypatch.setattr(job_runner, "MOST_OUTPUT", 10)
    outcome = run(tmp_path, notebook("print(1)"), "a.ipynb")[-1]
    assert outcome["state"] == "succeeded" and "output" not in outcome and "weren't kept" in outcome["log"]


def test_a_job_says_what_it_is():
    about = {
        "file": "a.py", "author": "ana", "pack": "data-science", "schedule": "0 17 * * *",
        "time_zone": "America/Chicago", "enabled": False, "parameters": {"n": 1}, "needs_approval_for": ["pii"],
        "retries": 2, "retry_minutes": 10, "late_after": 60, "notify": ["ops@example.com"],
    }  # fmt: skip
    text = repr(jobs.Job("daily", "print(1)", about))
    assert "up to 2 times, 10 minutes apart" in text and "60 minutes after" in text and "ops@example.com" in text
    assert "0 17 * * *, America/Chicago (paused)" in text and "can see: pii" in text and text.endswith("print(1)")
    assert jobs._cells(notebook("a = 1", "b = 2")) == "# %%\na = 1\n\n# %%\nb = 2"
    assert jobs._local("2026-12-30T23:00:00Z", "America/Chicago") == "2026-12-30 17:00"
    with pytest.raises(jobs.JobError, match="Look at it first"):
        jobs.approve("daily")
    with pytest.raises(jobs.JobError, match="only works in a Statsforge session"):
        jobs.runs()


class Gateway:
    """Hangs up, or says that the hub is away, before it works."""

    def __init__(self, *answers):
        self.answers, self.saved, gateway = list(answers), [], self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                answer = gateway.answers.pop(0) if gateway.answers else "works"
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if answer == "hangs up":
                    return self.connection.close()
                gateway.saved.append((answer, body))
                message = {"works": {"tables": ["a"], "rows": 1}, "away": {"message": database.HUB_AWAY + "."}}
                self.send_response({"works": 200, "away": 503}.get(answer, 400))
                self.end_headers()
                self.wfile.write(json.dumps(message.get(answer, {"message": answer})).encode())

            do_PUT = do_GET

            def log_message(self, *arguments):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def test_a_job_waits_for_its_data_while_statsforge_restarts(monkeypatch):
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")

    def ask(*answers, method="GET", job=True):
        gateway = Gateway(*answers)
        monkeypatch.setenv("STATSFORGE_DATA_URL", f"http://127.0.0.1:{gateway.server.server_port}")
        monkeypatch.setenv("STATSFORGE_JOB", "1") if job else monkeypatch.delenv("STATSFORGE_JOB", raising=False)
        try:
            options = {"data": io.BytesIO(b"rows")} if method == "PUT" else {}
            return database.DatabaseLibrary("warehouse")._call(method, "a", **options).json()["rows"], gateway
        finally:
            gateway.server.shutdown()
            gateway.server.server_close()

    assert ask("hangs up", "away", "hangs up")[0] == 1
    # A save starts from the beginning again, but not if it may have worked already.
    assert ask("away", method="PUT")[1].saved == [("away", b"rows"), ("works", b"rows")]
    with pytest.raises(database.DataError, match="gateway isn't answering"):
        ask("hangs up", method="PUT")
    # Other refusals are final, and people hear about it right away.
    with pytest.raises(database.DataError, match="no such column"):
        ask("no such column")
    with pytest.raises(database.DataError, match="hub isn't answering"):
        ask("away", job=False)


def test_a_save_that_never_arrived_is_tried_again(monkeypatch):
    waits = []
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("STATSFORGE_DATA_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("STATSFORGE_JOB", "1")
    monkeypatch.setattr(database, "JOBS_WAIT", 0.2)
    monkeypatch.setattr(database.time, "sleep", lambda seconds, sleep=time.sleep: (waits.append(1), sleep(0.05)))
    with pytest.raises(database.DataError, match="gateway isn't answering"):
        database.DatabaseLibrary("warehouse")._call("PUT", "a", data=io.BytesIO(b"rows"))
    assert waits


def test_waiting_for_a_file(tmp_path):
    late = tmp_path / "sales_2.csv"
    (tmp_path / "sales_1.csv").write_text("old")
    os.utime(tmp_path / "sales_1.csv", (1, 1))
    assert jobs.wait_for_file(tmp_path / "sales_*.csv", settled=0, every=0.01).name == "sales_1.csv"
    with pytest.raises(TimeoutError, match="sales_2.csv didn't arrive within 0"):
        jobs.wait_for_file(late, hours=0, settled=0)

    def copy_slowly():
        with late.open("w") as stream:
            for _ in range(8):
                stream.write("x")
                stream.flush()
                time.sleep(0.05)

    threading.Thread(target=copy_slowly).start()
    assert jobs.wait_for_file(late, settled=0.2, every=0.01).read_text() == "x" * 8


def test_waiting_for_a_table(monkeypatch):
    answers = [KeyError("alerts"), [], [1]]

    class Table:
        def read(self, where, limit):
            assert (where, limit) == ([("day", "=", "x")], 1)
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    monkeypatch.setattr("statsforge_sas.library.lib", lambda name: {"alerts": Table()})
    jobs.wait_for_table("warehouse", "alerts", [("day", "=", "x")], every=0.01)
    assert answers == []


def test_packages_are_fetched_again_if_a_download_breaks_off(tmp_path, monkeypatch):
    fake, calls = tmp_path / "bin" / "pixi", tmp_path / "calls"
    fake.parent.mkdir()
    # It fails the first time it installs. What it runs later is only named.
    fake.write_text(
        f'#!/bin/sh\necho "$1" >> "{calls}"\n[ "$1" = install ] || exit 0\n'
        f'[ "$(wc -l < "{calls}")" -ge 2 ] || {{ echo "error decoding response body"; exit 1; }}\n'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:/usr/bin:/bin")
    (tmp_path / "job" / "app").mkdir(parents=True)
    told = []
    job = {"job": "a", "file": "a.py", "code": "", "parameters": {}, "due": "", "time_zone": "", "seconds": 60}
    job_runner.run(
        lambda method, body=None: job | {"project": "app"} if method == "GET" else told.append(body), tmp_path
    )
    assert calls.read_text().split() == ["install", "install", "run"]
    assert told[-1]["state"] == "succeeded" and "A download broke off." in told[-1]["log"]
