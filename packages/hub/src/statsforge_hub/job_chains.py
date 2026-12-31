"""Which jobs follow others, and whether one can start.

A job that follows one other starts each time that one succeeds. With several, it starts once all of them have succeeded
since it last started, and nothing before it is still going or has failed. So it never mixes today's data with
yesterday's when one part of a chain is late.
"""

from collections.abc import Mapping

from .job_store import SUCCEEDED

MOST = 20  # jobs that one can follow


class ChainError(ValueError):
    """The message is safe to show."""


def before(name: str, jobs: Mapping[str, dict]) -> set[str]:
    """Every job that comes before this one, however far back."""
    return _reach(name, lambda one: jobs[one]["follows"] if one in jobs else ())


def after(name: str, jobs: Mapping[str, dict]) -> set[str]:
    """Every job that comes after this one."""
    return _reach(name, lambda one: [other for other, job in jobs.items() if one in job["follows"]])


def _reach(name: str, step) -> set[str]:
    found, left = set(), list(step(name))
    while left:
        if (one := left.pop()) not in found:
            found.add(one)
            left += step(one)
    return found


def check(name: str, follows, jobs: Mapping[str, dict], schedule: str) -> list[str]:
    """Refuse a chain that could never start, or that would never end."""
    if not isinstance(follows, list) or not all(isinstance(one, str) for one in follows) or len(follows) > MOST:
        raise ChainError(f"after is a list of up to {MOST} jobs.")
    if follows and schedule:
        raise ChainError("A job has a schedule or follows others, but not both.")
    for one in follows:
        if one == name:
            raise ChainError("A job can't follow itself.")
        if one not in jobs:
            raise ChainError(f"There is no job called {one!r} to follow. Create that one first.")
        if name in before(one, jobs):
            raise ChainError(f"{one!r} already comes after {name!r}, so they would start each other forever.")
    return sorted(set(follows))


def waits_for(job: dict, jobs: Mapping[str, dict], latest: Mapping[str, dict]) -> list[str]:
    """The jobs that keep this one from starting now. ``latest`` has the last run of each, by the job's name."""

    def succeeded(name):
        return name in latest and latest[name]["state"] == SUCCEEDED

    waiting = {
        name
        for name in job["follows"]
        if not succeeded(name) or latest[name]["ended"] <= (job["followed_at"] or job["changed"])
    }
    if len(job["follows"]) > 1:
        waiting |= {name for name in before(job["name"], jobs) if name in latest and not succeeded(name)}
    return sorted(waiting)


def ready(jobs: Mapping[str, dict], latest: Mapping[str, dict]) -> list[dict]:
    """The jobs to start now. One that follows several lets anything earlier in its chain go first."""
    can = {
        name: job
        for name, job in jobs.items()
        if job["enabled"] and job["follows"] and not waits_for(job, jobs, latest)
    }
    return [job for name, job in can.items() if len(job["follows"]) == 1 or not before(name, jobs) & set(can)]
