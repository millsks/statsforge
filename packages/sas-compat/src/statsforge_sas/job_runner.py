"""Runs a scheduled job inside its own session, and tells the hub how it went.

The session's server starts this in a thread. The code runs in a process of its own, with the pack's Python.
"""

import base64
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

from .jobs import ask_hub
from .releases import unpack

EVERY = 15  # seconds between reports of the log
MOST_LOG, MOST_OUTPUT = 1 << 20, 20 << 20


class Gone(Exception):
    """The hub no longer knows this run, so nobody wants it to go on."""


def start(server):
    threading.Thread(target=_run_and_say, args=(server.log,), daemon=True).start()


def _run_and_say(log):
    try:
        run(_ask, Path.home())
    except Gone:
        log.warning("The hub stopped this job")
    except Exception:
        log.exception("The job runner failed")
        _ask("PUT", {"state": "failed", "log": "The runner failed. The session's own log says why."})


def _ask(method: str, body: dict | None = None) -> dict:
    """Keep trying while the hub is away, because a restart of it shouldn't lose a run."""
    while True:
        try:
            answer = ask_hub(method, "own-run", **({"json": body} if body else {}))
        except requests.RequestException:
            answer = None
        if answer is not None and answer.ok:
            return answer.json()
        if answer is not None and answer.status_code in (401, 403, 404):
            raise Gone
        time.sleep(5)


def run(ask, home: Path, every: float = EVERY):
    """``ask`` talks to the hub."""
    job = ask("GET")
    folder = home / "job"
    folder.mkdir(parents=True, exist_ok=True)
    file, result, log = folder / job["file"], home / "job-output.ipynb", home / "job.log"
    if job.get("bundle"):  # everything that the release holds, so its programs can use each other
        unpack(base64.b64decode(job["bundle"]), folder)
    else:
        file.write_bytes(base64.b64decode(job["code"]))
    notebook = file.suffix == ".ipynb"
    command = [sys.executable, "-u", str(file)]
    if notebook:
        command = [sys.executable, "-m", "statsforge_sas.job_runner", str(file), str(result)]
    environment = os.environ | {
        "STATSFORGE_JOB_NAME": job["job"],
        "STATSFORGE_JOB_PARAMETERS": json.dumps(job["parameters"]),
        "STATSFORGE_JOB_DUE": job["due"],
        "STATSFORGE_JOB_TIME_ZONE": job["time_zone"],
        "MPLBACKEND": "agg",
    }
    if job.get("bundle"):
        environment["STATSFORGE_RELEASE"] = job["release"]
        environment["PYTHONPATH"] = os.pathsep.join(filter(None, (str(folder), environment.get("PYTHONPATH"))))
    if notebook:
        environment.pop("MPLBACKEND")  # the kernel shows charts in the notebook
    ends, sent = time.monotonic() + job["seconds"], None
    with log.open("wb") as stream:
        process = subprocess.Popen(  # noqa: S603
            command,
            cwd=folder,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    late = False
    try:
        while True:
            try:
                code = process.wait(max(0.1, min(every, ends - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                late = time.monotonic() >= ends
            if late:
                _end(process)
                code = process.returncode
                break
            if (tail := _tail(log)) != sent:
                sent = tail
                ask("PUT", {"log": tail})
    finally:
        _end(process)  # and whatever it left running
    ask("PUT", _outcome(code, late, _tail(log), result if notebook else None))


def _outcome(code: int, late: bool, log: str, result: Path | None) -> dict:
    outcome = {"state": "stopped" if late else "failed" if code else "succeeded", "code": code, "log": log}
    if result and result.exists():
        if result.stat().st_size > MOST_OUTPUT:
            outcome["log"] += f"\n[The notebook's results are over {MOST_OUTPUT >> 20} MB, so they weren't kept.]\n"
        else:
            outcome["output"] = base64.b64encode(result.read_bytes()).decode()
    return outcome


def _tail(log: Path) -> str:
    with log.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - MOST_LOG))
        return stream.read().decode("utf-8", "replace")


def _end(process):
    """Everything in its process group, asking first."""
    for how, patience in ((signal.SIGTERM, 10), (signal.SIGKILL, 10)):
        try:
            os.killpg(process.pid, how)
        except ProcessLookupError, PermissionError:
            return
        if process.poll() is not None and how == signal.SIGTERM:
            time.sleep(0.2)
            continue
        try:
            process.wait(patience)
        except subprocess.TimeoutExpired:
            continue


def run_notebook(source: Path, result: Path) -> int:
    """Run every cell, and keep what was shown so far even when one of them fails."""
    import nbformat
    from nbclient import NotebookClient
    from nbclient.exceptions import CellExecutionError, DeadKernelError

    notebook = nbformat.read(source, as_version=4)

    def show(cell, cell_index, **_):
        print(f"Cell {cell_index + 1} finished", flush=True)

    # The pack's own Python, whatever kernel the notebook names. A project's kernel isn't there.
    client = NotebookClient(notebook, timeout=None, kernel_name="python3", on_cell_executed=show)
    try:
        client.execute(cwd=str(source.parent))
    except (CellExecutionError, DeadKernelError) as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        nbformat.write(notebook, result)
    return 0


if __name__ == "__main__":
    sys.exit(run_notebook(Path(sys.argv[1]), Path(sys.argv[2])))
