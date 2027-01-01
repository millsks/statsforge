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
        raise JobError("This only works in a Statsforge session.")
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


def _wait(for_what: str, there, hours: float, every: float):
    ends = time.monotonic() + hours * 3600
    print(f"Waiting for {for_what}", flush=True)
    while not (found := there()):
        if time.monotonic() >= ends:
            raise TimeoutError(f"{for_what} didn't arrive within {hours:g} hours.")
        time.sleep(every)
    print(f"Found {for_what}", flush=True)
    return found


def wait_for_file(path: str | os.PathLike, hours: float = 1, settled: float = 30, every: float = 15) -> Path:
    """Wait until a file is there and hasn't changed for ``settled`` seconds, so a copy that is under way isn't read.

    The name can hold ``*``. Then it's the newest file that fits. Raises TimeoutError after ``hours``.
    """
    path = Path(path)

    def there():
        found = [one for one in path.parent.glob(path.name) if one.is_file()]
        newest = max(found, key=lambda one: one.stat().st_mtime, default=None)
        if newest is None:
            return None
        before = newest.stat()
        time.sleep(settled)
        now = newest.stat() if newest.exists() else None
        same = now and (now.st_size, now.st_mtime) == (before.st_size, before.st_mtime)
        return newest if same else None

    return _wait(str(path), there, hours, every)


def wait_for_table(library: str, table: str, where: list[tuple] | None = None, hours: float = 1, every: float = 60):
    """Wait until a table has a row that fits, such as ``where=[("load_date", "=", "2026-12-30")]``."""
    from .library import lib

    source = lib(library)

    def there():
        try:
            return len(source[table].read(where=where, limit=1)) > 0
        except KeyError:  # nobody has made it yet
            return False

    _wait(f"{library}.{table}" + (f" with {where}" if where else ""), there, hours, every)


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
        if about.get("release"):
            lines.append(f"From the release {about['release']}")
        if about["parameters"]:
            lines.append(f"Parameters: {json.dumps(about['parameters'])}")
        if about["retries"]:
            lines.append(
                f"If it fails: tried again up to {about['retries']} times, {about['retry_minutes']} minutes apart"
            )
        if about.get("project"):
            lines.append(f"Packages: its own, in {about['project']}/pixi.lock")
        if about["late_after"]:
            lines.append(f"Late: if it isn't done {about['late_after']} minutes after it was due")
        if about["notify"]:
            lines.append(f"Tells: {', '.join(about['notify'])}")
        if self.needs_approval_for:
            lines.append(f"Needs approval, because it can see: {', '.join(self.needs_approval_for)}")
        return "\n".join([*lines, "", self.code])


def _when(about: dict) -> str:
    paused = "" if about["enabled"] else " (paused)"
    if about.get("after"):
        return f"After {', '.join(about['after'])}{paused}"
    if not about["schedule"]:
        return "Only runs when someone asks"
    return f"Schedule: {about['schedule']}, {about['time_zone']}{paused}"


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
    after: str | list[str] = (),
) -> Job:
    """Save a job. It keeps a copy of the file, so later edits change nothing until you create it again.

    A schedule is written as for cron: minute, hour, day of the month, month, day of the week. Without one, the job
    runs only when someone asks.

    ``after`` names jobs in place of a schedule. This one starts once all of them have succeeded.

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
        "after": [after] if isinstance(after, str) else list(after),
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
            "waits for": ", ".join(job["waits_for"]),
            "last run": job["last_run"],
            "author": job["author"],
            "needs approval for": ", ".join(job.get("needs_approval_for", [])),
        }
        for job in answer["jobs"]
    ]
    return pd.DataFrame(
        rows, columns=["job", "schedule", "next run", "waits for", "last run", "author", "needs approval for"]
    )


def _local(moment: str | None, zone: str) -> str:
    return datetime.fromisoformat(moment).astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M") if moment else ""


def run(name: str, wait: bool = False, followers: bool = False) -> str:
    """Run a job now, and return the run's ID. With ``wait``, return once it has ended, and fail if it did.

    If the job tries again after a failure, this waits for that too, and returns the ID of the last run. Jobs that
    come after this one start only with ``followers=True``.
    """
    return _follow(_ask("POST", f"{_path(name)}/run", json={"followers": followers}).json()["id"], wait)


def rerun(run_id: str, wait: bool = False) -> str:
    """Do a run again that failed, for the same scheduled time, and go on with the jobs that come after it.

    It uses the job as it is now, so correct the job first if that was the problem.
    """
    return _follow(_ask("POST", f"runs/{quote(run_id, safe='')}/rerun", json={}).json()["id"], wait)


def _follow(run_id: str, wait: bool) -> str:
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
    names |= {
        "ended": "ended",
        "state": "state",
        "attempt": "attempt",
        "release": "release",
        "repeat_of": "repeats",
        "reason": "reason",
    }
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


@dataclass(frozen=True)
class Repeat:
    """How a run that was done again compares with the first one. It has changed nothing."""

    about: dict

    @property
    def same(self) -> bool:
        """Whether it came to exactly the same result."""
        saved = self.about["saved"]
        return self.about["state"] == "succeeded" and bool(saved) and all(one["result"] == "same" for one in saved)

    def __repr__(self):
        about, first, now = self.about, self.about["earlier"], self.about["now"]
        lines = [
            f"The job {now['job']}, for {_local(now['due'], now['time_zone'] or 'UTC')}, done again: {about['state']}"
        ]
        if about["state"] != "succeeded":
            lines.append(f"{about['reason']} See jobs.log({now['id']!r}).".strip())
        if first:
            lines.append("Code: the same")
            if first["lock_hash"]:
                lines.append("Packages: the same, from the lock file")
            elif first["pack"] == now["pack"] and first["image"] == now["image"]:
                lines.append(f"Packages: the same, {now['pack']}")
            else:
                lines.append(f"Packages: {first['pack']} then, and {now['pack']} now")
        for title, name in (("Read", "read"), ("Would have saved", "saved")):
            if about[name]:
                lines += [f"{title}:", *(f"  {one['name']}: {_compared(one)}" for one in about[name])]
        lines.append("No table or file was changed.")
        return "\n".join(lines)


def _compared(one: dict) -> str:
    then, now = (_rows(one[name]) for name in ("rows_then", "rows_now"))
    if one["result"] == "same":
        return "the same" + (f", {now}" if now else "")
    if one["result"] == "different":
        return "different" + (f", {then} then and {now} now" if then and now else "")
    if one["result"] == "unknown":
        return "can't be compared, because an earlier version of Statsforge read it" + (
            f", {then} then and {now} now" if then and now else ""
        )
    return "only the first time" if one["result"] == "missing" else "only this time"


def _rows(count: int | None) -> str:
    return "" if count is None else f"{count:,} row{'' if count == 1 else 's'}"


def repeat(run_id: str, inputs: str = "now") -> Repeat:
    """Do an earlier run again with the same code and packages, and see whether it comes to the same result.

    It changes nothing. What it would save is only compared. With ``inputs="then"``, it gets the copies of what the
    first run read, if your team keeps those. Otherwise it reads the data as it is now.
    """
    again = _ask("POST", f"runs/{quote(run_id, safe='')}/repeat", json={"inputs": inputs}).json()["id"]
    while (run := _ask("GET", f"runs/{again}").json())["state"] in ACTIVE:
        time.sleep(2)
    return look_at_repeat(again, run)


def look_at_repeat(run_id: str, run: dict | None = None) -> Repeat:
    """How a repeated run compared, by its own ID."""
    run = run or _ask("GET", f"runs/{quote(run_id, safe='')}").json()
    if not run["started"] and run["state"] not in ACTIVE:
        raise JobError(f"The run couldn't be repeated. {run['reason']}")
    found = _ask("GET", f"runs/{quote(run_id, safe='')}/repeat").json()
    return Repeat(found | {"state": run["state"], "reason": run["reason"]})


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


# --- Releases ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Release:
    """A version of the team's jobs that a pipeline sent, for someone who has to look at it."""

    about: dict
    bundle: bytes

    def save(self, to: str | os.PathLike) -> Path:
        """Write all of its files to a new folder, to read or compare them."""
        from .releases import unpack

        path = Path(to)
        if path.exists():
            raise JobError(f"{str(to)!r} already exists. Name a new folder.")
        unpack(self.bundle, path)
        return path

    def __repr__(self):
        about = self.about
        lines = [f"{about['release']}: {about['state']}, by {about['author'] or 'an unknown author'}"]
        lines += [f"{name}: {about[name]}" for name in ("version", "source", "commit") if about[name]]
        changes = {what: names for what, names in about["about"].items() if names and what != "warnings"}
        lines += [f"{what.capitalize()}: {', '.join(names)}" for what, names in changes.items()]
        lines += [f"Warning: {one}" for one in about["about"].get("warnings", [])]
        return "\n".join(lines)


def releases():
    """The team's releases, the newest first."""
    import pandas as pd

    found = _ask("GET", "releases").json()["releases"]
    names = {"id": "id", "release": "release", "version": "version", "state": "state", "author": "author"}
    names |= {"approved_by": "approved by", "created": "sent"}
    table = pd.DataFrame([{new: one[old] for old, new in names.items()} for one in found], columns=names.values())
    table["sent"] = pd.to_datetime(table["sent"], utc=True)
    return table


def look_at_release(release_id: str) -> Release:
    """A release with its files. Look at one before you approve it."""
    about = _ask("GET", f"releases/{quote(release_id, safe='')}").json()
    return Release(about, base64.b64decode(about.pop("bundle")))


def approve_release(release: Release) -> None:
    """Put a release that waits into use. Pass what ``look_at_release`` gave you."""
    if not isinstance(release, Release):
        raise JobError(f"Look at it first: release = jobs.look_at_release({release!r})")
    _ask("POST", f"releases/{release.about['id']}/approve", json={})


def reject_release(release_id: str) -> None:
    _ask("POST", f"releases/{quote(release_id, safe='')}/reject", json={})


def rollback(name: str, number: int | None = None) -> str:
    """Go back to the release before this one, or to the one with this number. Returns which one is in use now."""
    return _ask("POST", f"releases/{quote(name, safe='')}/rollback", json={"number": number}).json()["release"]
