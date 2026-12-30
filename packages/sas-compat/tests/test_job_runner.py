"""What runs inside a job's session. The hub's part is played by a function."""

import base64
import json
import sys

import pytest
from statsforge_sas import job_runner, jobs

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
    assert (outcome["state"], outcome["reason"]) == ("failed", "The program ended with code 1. The log says more.")
    assert "so far" in outcome["log"] and "ZeroDivisionError" in outcome["log"]
    killed = run(tmp_path, "import os; os.kill(os.getpid(), 9)")[-1]
    assert killed["reason"] == "The program was ended by SIGKILL. The log says more."


def test_the_log_arrives_while_it_runs(tmp_path):
    told = run(tmp_path, "import time\nprint('first', flush=True)\ntime.sleep(1.5)\nprint('last')")
    assert told[0] == {"log": "first\n"} or told[1] == {"log": "first\n"}
    assert told[-1]["log"] == "first\nlast\n"


def test_it_stops_at_its_limit_with_everything_it_started(tmp_path):
    code = "import subprocess, sys\nsubprocess.run([sys.executable, '-c', 'import time; time.sleep(60)'])"
    outcome = run(tmp_path, code, seconds=1)[-1]
    assert outcome["state"] == "stopped" and "longest time allowed" in outcome["reason"]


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
    }  # fmt: skip
    text = repr(jobs.Job("daily", "print(1)", about))
    assert "0 17 * * *, America/Chicago (paused)" in text and "can see: pii" in text and text.endswith("print(1)")
    assert jobs._cells(notebook("a = 1", "b = 2")) == "# %%\na = 1\n\n# %%\nb = 2"
    assert jobs._local("2026-12-30T23:00:00Z", "America/Chicago") == "2026-12-30 17:00"
    with pytest.raises(jobs.JobError, match="Look at it first"):
        jobs.approve("daily")
    with pytest.raises(jobs.JobError, match="only work in a Statsforge session"):
        jobs.runs()
