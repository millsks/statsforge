"""Scheduled jobs and their runs, in the hub's own schema. JupyterHub doesn't know these tables."""

import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    delete,
    func,
    insert,
    select,
    update,
)

PREFIX = "statsforge_job"  # the names of these tables start with this, so the hub's copy leaves them alone
WAITING, STARTING, RUNNING = "waiting", "starting", "running"
SUCCEEDED, FAILED, STOPPED, SKIPPED = "succeeded", "failed", "stopped", "skipped"
ACTIVE = (WAITING, STARTING, RUNNING)
FORGET_AFTER = timedelta(days=90)  # runs of a job that was deleted

metadata = MetaData()
JOBS = Table(
    "statsforge_jobs",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("team", String(100), nullable=False),
    Column("name", String(40), nullable=False),
    Column("file", String(200), nullable=False),
    Column("code", LargeBinary, nullable=False),
    Column("code_hash", String(64), nullable=False),
    Column("pack", String(40), nullable=False),
    Column("schedule", String(100), nullable=False),  # empty for a job that only runs when asked
    Column("time_zone", String(64), nullable=False),
    Column("parameters", Text, nullable=False),
    Column("enabled", Boolean, nullable=False),
    Column("author", String(255), nullable=False),
    Column("changed", DateTime, nullable=False),
    Column("covers", Text, nullable=False),  # the data claims that the author had
    Column("approved_by", String(255), nullable=False),
    Column("approved_for", Text, nullable=False),  # the data claims that the approver saw
    Column("next_at", DateTime),
    UniqueConstraint("team", "name"),
)
RUNS = Table(
    "statsforge_job_runs",
    metadata,
    Column("id", String(16), primary_key=True),
    Column("job_id", String(32), nullable=False, index=True),
    Column("team", String(100), nullable=False),
    Column("job_name", String(40), nullable=False),
    Column("state", String(12), nullable=False, index=True),
    Column("asked_by", String(255), nullable=False),  # empty for the schedule
    Column("due", DateTime, nullable=False),
    Column("created", DateTime, nullable=False),
    Column("started", DateTime),
    Column("ended", DateTime),
    Column("reason", Text, nullable=False),
    # What it runs. A later change to the job doesn't change a run that is waiting or running.
    Column("file", String(200), nullable=False),
    Column("code", LargeBinary),  # removed when the run ends
    Column("code_hash", String(64), nullable=False),
    Column("pack", String(40), nullable=False),
    Column("time_zone", String(64), nullable=False),
    Column("parameters", Text, nullable=False),
    Column("author", String(255), nullable=False),
    Column("claims", Text, nullable=False),  # the data claims that it had, which decide who may see its output
    Column("log", Text, nullable=False),
    Column("output", LargeBinary),
)
_LISTS = ("covers", "approved_for", "claims", "parameters")


def now() -> datetime:
    """The database keeps UTC without saying so."""
    return datetime.now(UTC).replace(tzinfo=None)


def _to_row(values: dict) -> dict:
    return {
        name: json.dumps(sorted(value) if isinstance(value, set | frozenset) else value) if name in _LISTS else value
        for name, value in values.items()
    }


def _from_row(row) -> dict:
    found = dict(row._mapping)
    for name in _LISTS:
        if name in found:
            value = json.loads(found[name])
            found[name] = value if name == "parameters" else frozenset(value)
    return found


class JobStore:
    def __init__(self, url: str):
        options = {} if url.startswith("sqlite") else {"pool_size": 2, "max_overflow": 2}
        self.engine = create_engine(url, pool_pre_ping=True, **options)
        metadata.create_all(self.engine)

    def _all(self, query) -> list[dict]:
        with self.engine.connect() as connection:
            return [_from_row(row) for row in connection.execute(query)]

    def _change(self, statement) -> int:
        with self.engine.begin() as connection:
            return connection.execute(statement).rowcount

    # --- Jobs ---------------------------------------------------------------------

    def jobs(self, team: str) -> list[dict]:
        return self._all(select(JOBS).where(JOBS.c.team == team).order_by(JOBS.c.name))

    def job(self, team: str, name: str) -> dict | None:
        return next(iter(self._all(select(JOBS).where(JOBS.c.team == team, JOBS.c.name == name))), None)

    def add_job(self, **values) -> dict:
        self._change(insert(JOBS).values(id=uuid.uuid4().hex, **_to_row(values)))
        return self.job(values["team"], values["name"])

    def change_job(self, job_id: str, **values) -> bool:
        return bool(self._change(update(JOBS).where(JOBS.c.id == job_id).values(**_to_row(values))))

    def delete_job(self, job_id: str):
        self._change(delete(JOBS).where(JOBS.c.id == job_id))

    def due(self, moment: datetime) -> list[dict]:
        wanted = JOBS.c.enabled, JOBS.c.next_at.is_not(None), JOBS.c.next_at <= moment
        return self._all(select(JOBS).where(*wanted).order_by(JOBS.c.next_at))

    # --- Runs ---------------------------------------------------------------------

    def add_run(self, job: dict, due: datetime, asked_by: str = "", state: str = WAITING, reason: str = "") -> dict:
        kept = ("team", "file", "code_hash", "pack", "time_zone", "parameters", "author")
        run = {
            "id": uuid.uuid4().hex[:16],
            "job_id": job["id"],
            "job_name": job["name"],
            "state": state,
            "asked_by": asked_by,
            "due": due,
            "created": now(),
            "ended": None if state in ACTIVE else now(),
            "reason": reason,
            "code": job["code"] if state in ACTIVE else None,
            "claims": [],
            "log": "",
        } | {name: job[name] for name in kept}
        self._change(insert(RUNS).values(**_to_row(run)))
        return self.run(run["id"])

    def run(self, run_id: str) -> dict | None:
        return next(iter(self._all(select(RUNS).where(RUNS.c.id == run_id))), None)

    def active(self) -> list[dict]:
        """Every run that hasn't ended, oldest first, without its code."""
        shown = [column for column in RUNS.c if column.name not in ("code", "output", "log")]
        return self._all(select(*shown).where(RUNS.c.state.in_(ACTIVE)).order_by(RUNS.c.created, RUNS.c.id))

    def runs(self, team: str, name: str | None = None, limit: int = 50) -> list[dict]:
        shown = [column for column in RUNS.c if column.name not in ("code", "output", "log")]
        query = select(*shown, (RUNS.c.output.is_not(None)).label("has_output")).where(RUNS.c.team == team)
        if name:
            query = query.where(RUNS.c.job_name == name)
        return self._all(query.order_by(RUNS.c.created.desc(), RUNS.c.id).limit(limit))

    def change_run(self, run_id: str, expected: tuple[str, ...] = ACTIVE, **values) -> bool:
        """Change a run, unless it has moved on meanwhile. A run that has ended never changes again."""
        if values.get("state") in (SUCCEEDED, FAILED, STOPPED, SKIPPED):
            values |= {"ended": now(), "code": None}
        wanted = RUNS.c.id == run_id, RUNS.c.state.in_(expected)
        return bool(self._change(update(RUNS).where(*wanted).values(**_to_row(values))))

    def tidy(self, keep: dict[str, int]):
        """Forget old runs: the oldest of each job beyond its team's limit, and those of jobs deleted long ago."""
        number = func.row_number().over(partition_by=RUNS.c.job_id, order_by=RUNS.c.created.desc()).label("number")
        ranked = select(RUNS.c.id, RUNS.c.team, number).where(RUNS.c.state.not_in(ACTIVE)).subquery()
        for team, most in keep.items():
            old = select(ranked.c.id).where(ranked.c.team == team, ranked.c.number > most)
            self._change(delete(RUNS).where(RUNS.c.id.in_(old)))
        gone = RUNS.c.job_id.not_in(select(JOBS.c.id)), RUNS.c.created < now() - FORGET_AFTER
        self._change(delete(RUNS).where(*gone, RUNS.c.state.not_in(ACTIVE)))
