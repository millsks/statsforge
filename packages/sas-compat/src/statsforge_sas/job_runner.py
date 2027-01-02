"""Runs a scheduled job, a live app or a form inside its own session, and tells the hub how it went.

The session's server starts this in a thread. The code runs in a process of its own, with the
pack's Python, or with exactly the packages that its release locks.
"""

import base64
import json
import math
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from importlib import metadata
from pathlib import Path

import requests

from .installed import installed
from .jobs import ask_hub
from .projects import ATTEMPTS, broke_off
from .releases import unpack

EVERY = 15  # seconds between reports of the log
MOST_LOG, MOST_OUTPUT = 1 << 20, 20 << 20
KERNEL = "statsforge-job"
FROM_PIXI = ("PIXI_PROJECT", "PIXI_ENVIRONMENT", "PIXI_IN_SHELL", "CONDA_")


class Gone(Exception):
    """The hub no longer knows this run, so nobody wants it to go on."""


def start(server, door=None):
    """``door`` lets readers in, if this is a live app."""
    threading.Thread(target=_run_and_say, args=(server.log, door), daemon=True).start()


def _run_and_say(log, door):
    try:
        run(_ask, Path.home(), door=door)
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


def run(ask, home: Path, every: float = EVERY, door=None):
    """``ask`` talks to the hub."""
    job = ask("GET")
    folder = home / "job"
    folder.mkdir(parents=True, exist_ok=True)
    file, result, log = folder / job["file"], home / "job-output.ipynb", home / "job.log"
    if job.get("bundle"):  # everything that the release holds, so its programs can use each other
        unpack(base64.b64decode(job["bundle"]), folder)
    else:
        file.write_bytes(base64.b64decode(job["code"]))
    if job.get("say_packages"):
        ask("PUT", {"packages": base64.b64encode(installed()).decode()})
    notebook = file.suffix == ".ipynb"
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
    if job.get("form"):
        environment["STATSFORGE_FORM"] = json.dumps(job["form"])
    if job.get("repeat"):
        environment["STATSFORGE_REPEAT"] = "1"
    if notebook:
        environment.pop("MPLBACKEND")  # the kernel shows charts in the notebook
    ends = time.monotonic() + (job["seconds"] or math.inf)  # an app goes on until nobody uses it
    log.write_bytes(b"")

    def follow(command, environment):
        return _follow(command, folder, environment, log, ends, every, ask)

    python = [sys.executable]
    if job.get("project"):  # the release says exactly which packages, so the pack's are not used
        project = folder / job["project"]
        # Whatever Pixi environment started this process must not be mistaken for the job's.
        environment = {name: value for name, value in environment.items() if not name.startswith(FROM_PIXI)}
        environment["PIXI_HOME"] = str(_mirrors(home / ".pixi", job.get("mirrors", {})))
        _say(log, f"Installing the packages in {job['project']}/pixi.lock")
        for _ in range(ATTEMPTS):
            code, late = follow(["pixi", "install", "--locked", "--manifest-path", str(project)], environment)
            if not code or late or not broke_off(_tail(log)):
                break
            _say(log, "A download broke off.")
        if code or late:
            _say(log, "The packages couldn't be installed, so the job didn't start.")
            ask("PUT", _outcome(code or 1, late, _tail(log), None))
            return
        _compare_versions(project, log)
        python = ["pixi", "run", "--locked", "--manifest-path", str(project), "--executable", "python"]
    if door:
        environment.pop("MPLBACKEND", None)
        port, every = _free_port(), min(every, 3)  # someone who fixes an app waits for its log
        door.origin = job["origin"]
        threading.Thread(target=_say_when_it_answers, args=(port, door, ask), daemon=True).start()
        # Only the door can reach it, because it listens to this computer alone.
        place = ["--address", "127.0.0.1", "--port", str(port), "--allow-websocket-origin", "*"]
        code, late = follow([*python, "-m", "panel", "serve", str(file), *place], environment)
        ask("PUT", _outcome(code or 1, late, _tail(log), None))  # one that ends by itself has failed
        return
    command = [*python, "-u", str(file)]
    if notebook:
        if job.get("project"):
            environment["JUPYTER_PATH"] = str(_kernel(home / "kernels", python))
        command = [sys.executable, "-m", "statsforge_sas.job_runner", str(file), str(result)]
        command += [KERNEL] if job.get("project") else []
    code, late = follow(command, environment)
    ask("PUT", _outcome(code, late, _tail(log), result if notebook else None))


def _free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


def _say_when_it_answers(port: int, door, ask):
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), 2).close()
            break
        except OSError:
            time.sleep(0.5)
    door.port = port
    try:
        ask("PUT", {"serving": True})
    except Gone:
        pass  # the runner notices too


def _follow(command, folder: Path, environment: dict, log: Path, ends: float, every: float, ask) -> tuple[int, bool]:
    """Run something, and pass its log on until it ends. Returns its exit code, and whether it had to be stopped."""
    sent = None
    with log.open("ab") as stream:
        process = subprocess.Popen(  # noqa: S603
            command,
            cwd=folder,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        while True:
            try:
                return process.wait(max(0.1, min(every, ends - time.monotonic()))), False
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() >= ends:
                _end(process)
                return process.returncode, True
            if (tail := _tail(log)) != sent:
                sent = tail
                ask("PUT", {"log": tail})
    finally:
        _end(process)  # and whatever it left running


def _say(log: Path, text: str):
    with log.open("a", encoding="utf-8") as stream:
        stream.write(f"[{text}]\n")


def _mirrors(folder: Path, mirrors: dict[str, str]) -> Path:
    """Send Pixi to the package gateway, also for a lock file that was made somewhere else."""
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"{json.dumps(theirs)} = [{json.dumps(ours)}]" for theirs, ours in mirrors.items()]
    (folder / "config.toml").write_text("\n".join(["[mirrors]", *lines, ""]))
    return folder


def _compare_versions(project: Path, log: Path):
    """The data gateway belongs to the platform, so an older copy of our own library may not fit it."""
    ours = metadata.version("statsforge-sas")
    pattern = ".pixi/envs/default/lib/python3*/site-packages/statsforge_sas-*.dist-info"
    for found in project.glob(pattern):
        theirs = found.name.removeprefix("statsforge_sas-").removesuffix(".dist-info")
        if theirs != ours:
            _say(log, f"The packages have statsforge-sas {theirs}, and the platform has {ours}. Update the lock file.")


def _kernel(folder: Path, python: list[str]) -> Path:
    """Lets the pack's Jupyter run a notebook with the job's own Python."""
    place = folder / "kernels" / KERNEL
    place.mkdir(parents=True, exist_ok=True)
    command = [*python, "-m", "ipykernel_launcher", "-f", "{connection_file}"]
    about = {"argv": command, "display_name": "The job's own packages", "language": "python"}
    (place / "kernel.json").write_text(json.dumps(about))
    return folder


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


def run_notebook(source: Path, result: Path, kernel: str = "python3") -> int:
    """Run every cell, and keep what was shown so far even when one of them fails."""
    import nbformat
    from nbclient import NotebookClient
    from nbclient.exceptions import CellExecutionError, DeadKernelError

    notebook = nbformat.read(source, as_version=4)

    def show(cell, cell_index, **_):
        print(f"Cell {cell_index + 1} finished", flush=True)

    # The pack's own Python or the release's, whatever kernel the notebook names. That one isn't there.
    client = NotebookClient(notebook, timeout=None, kernel_name=kernel, on_cell_executed=show)
    try:
        client.execute(cwd=str(source.parent))
    except (CellExecutionError, DeadKernelError) as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        nbformat.write(notebook, result)
    return 0


if __name__ == "__main__":
    sys.exit(run_notebook(Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:]))
