"""Run a program or a notebook on a schedule, as the team instead of as yourself.

>>> from statsforge_sas import jobs
>>> jobs.create("daily-report", "team/report.ipynb", "0 6 * * 1-5", "America/Chicago")
>>> jobs.run("daily-report", wait=True)
>>> jobs.runs("daily-report")
"""

import base64
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from .sources import authority

ACTIVE = ("waiting", "starting", "running")


class JobError(Exception):
    """The hub refused or couldn't do something. The message says why."""


def ask_hub(method: str, path: str, **options) -> requests.Response:
    """Ask the hub, with this session's own token. The hub knows from it who is asking, and for which team."""
    address, token = os.environ.get("JUPYTERHUB_API_URL"), os.environ.get("JUPYTERHUB_API_TOKEN")
    if not (address and token):
        raise JobError("Jobs only work in a Statsforge session.")
    certificate = os.environ.get("JUPYTERHUB_SSL_CERTFILE"), os.environ.get("JUPYTERHUB_SSL_KEYFILE")
    return requests.request(
        method,
        f"{address}/statsforge/{path}",
        headers={"Authorization": f"token {token}"},
        cert=certificate if all(certificate) else None,
        verify=authority(),
        timeout=(10, 120),
        **options,
    )


def _ask(method: str, path: str, **options) -> requests.Response:
    try:
        answer = ask_hub(method, path, **options)
    except requests.RequestException:
        raise JobError("The hub isn't answering. Try again in a minute.") from None
    if not answer.ok:
        try:
            message = answer.json()["message"]
        except ValueError, KeyError:
            message = f"The hub answered {answer.status_code}."
        raise JobError(message)
    return answer


# --- For the code of a job -----------------------------------------------------------------


def parameters(usual: dict | None = None) -> dict:
    """The parameters of this run, on top of the usual ones. Outside a job, only the usual ones."""
    return (usual or {}) | json.loads(os.environ.get("STATSFORGE_JOB_PARAMETERS", "{}"))


def scheduled_time() -> datetime | None:
    """When this run was due, in the job's time zone. It stays the same if the run starts late."""
    due = os.environ.get("STATSFORGE_JOB_DUE")
    if not due:
        return None
    zone = os.environ.get("STATSFORGE_JOB_TIME_ZONE") or "UTC"
    return datetime.fromisoformat(due).astimezone(ZoneInfo(zone))


# --- For people ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Job:
    """A job and the code it runs, for someone who has to look at it."""

    name: str
    code: str
    about: dict

    @property
    def needs_approval_for(self) -> list[str]:
        return self.about["needs_approval_for"]

    def __repr__(self):
        about = self.about
        lines = [f"{self.name}: {about['file']}, by {about['author']}, with the {about['pack']} pack"]
        lines.append(_when(about))
        if about["parameters"]:
            lines.append(f"Parameters: {json.dumps(about['parameters'])}")
        if about["retries"]:
            lines.append(
                f"If it fails: tried again up to {about['retries']} times, {about['retry_minutes']} minutes apart"
            )
        if about["late_after"]:
            lines.append(f"Late: if it isn't done {about['late_after']} minutes after it was due")
        if about["notify"]:
            lines.append(f"Tells: {', '.join(about['notify'])}")
        if self.needs_approval_for:
            lines.append(f"Needs approval, because it can see: {', '.join(self.needs_approval_for)}")
        return "\n".join([*lines, "", self.code])


def _when(about: dict) -> str:
    if not about["schedule"]:
        return "Only runs when someone asks"
    return f"Schedule: {about['schedule']}, {about['time_zone']}" + ("" if about["enabled"] else " (paused)")


def _path(name: str) -> str:
    return "jobs/" + quote(name, safe="")


def create(
    name: str,
    file: str | os.PathLike,
    schedule: str = "",
    time_zone: str = "",
    parameters: dict | None = None,
    pack: str = "",
    replace: bool = False,
    retries: int = 0,
    retry_minutes: int = 5,
    late_after: int = 0,
    notify: str | list[str] = (),
) -> Job:
    """Save a job. It keeps a copy of the file, so later edits change nothing until you create it again.

    A schedule is written as for cron: minute, hour, day of the month, month, day of the week. Without one, the job
    runs only when someone asks.

    ``retries`` is how often to try again after a failure, ``retry_minutes`` apart. ``notify`` lists the email
    addresses and channels to tell when it fails, or isn't done ``late_after`` minutes after it was due.
    """
    path = Path(file)
    if not path.is_file():
        raise JobError(f"There is no file {str(file)!r}.")
    body = {
        "file": path.name,
        "code": base64.b64encode(path.read_bytes()).decode(),
        "schedule": schedule,
        "time_zone": time_zone,
        "parameters": parameters or {},
        "pack": pack or os.environ.get("STATSFORGE_PACK", ""),
        "replace": replace,
        "retries": retries,
        "retry_minutes": retry_minutes,
        "late_after": late_after,
        "notify": [notify] if isinstance(notify, str) else list(notify),
    }
    _ask("PUT", _path(name), json=body)
    return look(name)


def look(name: str) -> Job:
    """A job, with its code. Look at one before you approve it."""
    about = _ask("GET", _path(name)).json()
    code = base64.b64decode(about.pop("code")).decode("utf-8", "replace")
    if about["file"].endswith(".ipynb"):
        code = _cells(code)
    return Job(name, code, about)


def _cells(notebook: str) -> str:
    try:
        cells = json.loads(notebook)["cells"]
        return "\n\n".join("# %%\n" + "".join(cell["source"]) for cell in cells if cell["cell_type"] == "code")
    except ValueError, KeyError, TypeError:
        return notebook


def all_jobs():
    """The team's jobs, as a table."""
    import pandas as pd

    answer = _ask("GET", "jobs").json()
    if answer["problem"]:
        print(f"Nothing can run at the moment. {answer['problem']}")
    rows = [
        {
            "job": job["name"],
            "schedule": _when(job),
            "next run": _local(job["next_at"], job["time_zone"]),
            "last run": job["last_run"],
            "author": job["author"],
            "needs approval for": ", ".join(job.get("needs_approval_for", [])),
        }
        for job in answer["jobs"]
    ]
    return pd.DataFrame(rows, columns=["job", "schedule", "next run", "last run", "author", "needs approval for"])


def _local(moment: str | None, zone: str) -> str:
    return datetime.fromisoformat(moment).astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M") if moment else ""


def run(name: str, wait: bool = False) -> str:
    """Run a job now, and return the run's ID. With ``wait``, return once it has ended, and fail if it did.

    If the job tries again after a failure, this waits for that too, and returns the ID of the last run.
    """
    run_id = _ask("POST", f"{_path(name)}/run", json={}).json()["id"]
    while wait:
        found = _ask("GET", f"runs/{run_id}").json()
        if found["state"] == "succeeded":
            break
        if found["tried_again"]:
            run_id = found["tried_again"]
            continue
        if found["state"] not in ACTIVE and found["settled"]:
            raise JobError(f"The run {run_id} {found['state']}. {found['reason']}")
        time.sleep(3)
    return run_id


def runs(name: str | None = None):
    """The latest runs, of one job or of them all. Times are in UTC."""
    import pandas as pd

    found = _ask("GET", "runs", params={"job": name} if name else {}).json()["runs"]
    names = {"id": "run", "job_name": "job", "asked_by": "asked by", "due": "due", "started": "started"}
    names |= {"ended": "ended", "state": "state", "attempt": "attempt", "reason": "reason"}
    table = pd.DataFrame([{new: run[old] for old, new in names.items()} for run in found], columns=names.values())
    for column in ("due", "started", "ended"):
        table[column] = pd.to_datetime(table[column], utc=True)
    table.insert(6, "time", table["ended"] - table["started"])
    return table


def log(run_id: str) -> None:
    """Print what a run wrote, and why it ended if it didn't succeed."""
    found = _ask("GET", f"runs/{quote(run_id, safe='')}").json()
    print(found["hidden"] or found["log"].rstrip("\n"))
    print(f"[{found['state']}] {found['reason']}".rstrip())


def output(run_id: str, to: str | os.PathLike = "") -> Path:
    """Save the notebook that a run produced, with its results. Open it to see what happened."""
    content = _ask("GET", f"runs/{quote(run_id, safe='')}/output").content
    path = Path(to or f"{run_id}.ipynb")
    path.write_bytes(content)
    return path


def stop(run_id: str) -> None:
    """Stop a run. Anyone in the team can."""
    _ask("DELETE", f"runs/{quote(run_id, safe='')}")


def pause(name: str) -> None:
    """Don't start this job on its schedule until someone resumes it."""
    _ask("POST", f"{_path(name)}/pause", json={})


def resume(name: str) -> None:
    _ask("POST", f"{_path(name)}/resume", json={})


def delete(name: str) -> None:
    """Remove a job, and stop it if it is running. Its earlier runs stay for 90 days."""
    _ask("DELETE", _path(name))


def try_alert(notify: str | list[str]) -> None:
    """Send a test to email addresses or channels, to see that it arrives."""
    _ask("POST", "try-alert", json={"notify": [notify] if isinstance(notify, str) else list(notify)})


def approve(job: Job) -> None:
    """Allow a job that can see more than its author. Pass what ``look`` gave you, so it's what you looked at."""
    if not isinstance(job, Job):
        raise JobError(f"Look at it first: job = jobs.look({job!r}), then jobs.approve(job).")
    _ask("POST", f"{_path(job.name)}/approve", json={"code_hash": job.about["code_hash"]})
