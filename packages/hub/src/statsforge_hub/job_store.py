"""Scheduled jobs and their runs, in the hub's own schema. JupyterHub doesn't know these tables."""

import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    delete,
    false,
    func,
    insert,
    inspect,
    select,
    text,
    true,
    update,
)
from sqlalchemy.schema import CreateColumn

PREFIX = "statsforge_job"  # the names of these tables start with this, so the hub's copy leaves them alone
WAITING, STARTING, RUNNING = "waiting", "starting", "running"
SUCCEEDED, FAILED, STOPPED, SKIPPED = "succeeded", "failed", "stopped", "skipped"
ACTIVE = (WAITING, STARTING, RUNNING)
# An app runs like a job, but for as long as people use it. A form is a report that readers run with their own choices.
JOB, APP, FORM = "job", "app", "form"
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
    Column("retries", Integer, nullable=False, server_default="0"),
    Column("retry_minutes", Integer, nullable=False, server_default="5"),
    Column("late_after", Integer, nullable=False, server_default="0"),  # minutes after it was due; 0 is never
    Column("notify", Text, nullable=False, server_default="[]"),
    # When people last heard that it failed or was late. Empty again once it works, or ends in time.
    Column("told_failed", DateTime),
    Column("told_late", DateTime),
    Column("follows", Text, nullable=False, server_default="[]"),  # names of the jobs that it starts after
    Column("followed_at", DateTime),  # runs of those that ended up to here have been acted on
    Column("release_id", String(16), nullable=False, server_default=""),  # empty for a job that someone made by hand
    Column("release_name", String(40), nullable=False, server_default=""),
    Column("release", String(100), nullable=False, server_default=""),  # for people, such as "reports 3 (a1b2c3d)"
    Column("project", String(200), nullable=False, server_default=""),  # a folder in the release with its own packages
    Column("lock_hash", String(64), nullable=False, server_default=""),  # of the lock file there
    Column("kind", String(8), nullable=False, server_default=JOB),
    # Only for apps and forms
    Column("title", String(200), nullable=False, server_default=""),
    Column("shared", Boolean, nullable=False, server_default=false()),
    Column("always_on", Boolean, nullable=False, server_default=false()),
    Column("ask", Text, nullable=False, server_default="[]"),  # what a form asks its readers, in order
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
    Column("attempt", Integer, nullable=False, server_default="1"),
    Column("retry_of", String(16), nullable=False, server_default="", index=True),
    Column("not_before", DateTime),  # for a retry, which waits a while
    Column("late_at", DateTime),  # when to tell people that it isn't done, and empty once they know
    Column("final", Boolean, nullable=False, server_default=true()),  # whether trying again is pointless
    Column("tell", Boolean, nullable=False, server_default=false()),  # whether people should hear how it ended
    Column("handled", Boolean, nullable=False, server_default=true()),  # whether its end has been acted on
    Column("counts", Boolean, nullable=False, server_default=true()),  # whether other jobs follow it
    Column("ask_key", String(64), nullable=False, server_default=""),  # what a caller calls it, so it can ask twice
    Column(
        "repeat_of", String(16), nullable=False, server_default="", index=True
    ),  # does an earlier run again, only to compare
    Column("inputs", String(8), nullable=False, server_default=""),  # for that: the data as of now, or then
    Column("image", String(500), nullable=False, server_default=""),  # for that: the image of the earlier run
    Column("project", String(200), nullable=False, server_default=""),
    Column("lock_hash", String(64), nullable=False, server_default=""),
    Column("release_id", String(16), nullable=False, server_default=""),
    Column("release", String(100), nullable=False, server_default=""),
    Column("kind", String(8), nullable=False, server_default=JOB),
    Column("serving", Boolean, nullable=False, server_default=false()),  # whether an app answers its readers
)
RELEASES = Table(
    "statsforge_job_releases",
    metadata,
    Column("id", String(16), primary_key=True),
    Column("team", String(100), nullable=False),
    Column("name", String(40), nullable=False),
    Column("number", Integer, nullable=False),
    Column("commit", String(64), nullable=False),
    Column("version", String(100), nullable=False),
    Column("source", String(500), nullable=False),
    Column("author", String(255), nullable=False),
    Column("sent_by", String(255), nullable=False),
    Column("created", DateTime, nullable=False),
    Column("state", String(12), nullable=False),
    Column("about", Text, nullable=False),  # which jobs it added, changed and removed
    Column("covers", Text, nullable=False),  # the data claims of whoever sent it
    Column("approved_by", String(255), nullable=False),
    Column("approved_for", Text, nullable=False),
    Column("decided", DateTime),
    Column("bundle", LargeBinary, nullable=False),
    UniqueConstraint("team", "name", "number"),
)
ALERTS = Table(
    "statsforge_job_alerts",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("team", String(100), nullable=False),
    Column("job_name", String(40), nullable=False),
    Column("run_id", String(16), nullable=False),
    Column("kind", String(10), nullable=False),
    Column("channel", String(40), nullable=False),  # each way of telling people gets a row, so one can't hold up others
    Column("recipients", Text, nullable=False),
    Column("about", Text, nullable=False),
    Column("created", DateTime, nullable=False),
    Column("done", DateTime),
    Column("problem", Text, nullable=False),
)
_JSON = ("about", "ask", "parameters")
_LISTS = ("about", "ask", "covers", "approved_for", "claims", "follows", "notify", "parameters")
ENDED = (SUCCEEDED, FAILED, STOPPED, SKIPPED)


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
            found[name] = value if name in _JSON else frozenset(value)
    return found


EMPTY = {"approved_by": "", "approved_for": []}
KEEP_RELEASES = 20  # of each name, for going back
HANDLED = {"handled": True, "code": None}


def _unhandled(run_id: str) -> tuple:
    return RUNS.c.id == run_id, RUNS.c.handled.is_(false())


def _tell(connection, run: dict, job: dict | None, changes: dict | None, alerts: list[dict]):
    if job and changes:
        connection.execute(update(JOBS).where(JOBS.c.id == job["id"]).values(**changes))
    for alert in alerts:
        about = {"id": uuid.uuid4().hex, "job_name": run["job_name"], "run_id": run["id"]}
        connection.execute(insert(ALERTS).values(**about, created=now(), problem="", **alert))


def add_columns(engine, metadata):
    """For tables that an earlier version made. New columns have defaults, so that version could still use them."""
    with engine.begin() as connection:
        for table in metadata.sorted_tables:
            there = {column["name"] for column in inspect(connection).get_columns(table.name)}
            for column in [column for column in table.columns if column.name not in there]:
                wanted = CreateColumn(column).compile(dialect=connection.dialect)
                connection.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {wanted}"))


class JobStore:
    def __init__(self, url: str):
        options = {} if url.startswith("sqlite") else {"pool_size": 2, "max_overflow": 2}
        self.engine = create_engine(url, pool_pre_ping=True, **options)
        metadata.create_all(self.engine)
        add_columns(self.engine, metadata)

    def _all(self, query) -> list[dict]:
        with self.engine.connect() as connection:
            return [_from_row(row) for row in connection.execute(query)]

    def _change(self, statement) -> int:
        with self.engine.begin() as connection:
            return connection.execute(statement).rowcount

    # --- Jobs ---------------------------------------------------------------------

    def jobs(self, team: str, kind: str = JOB) -> list[dict]:
        return self._all(select(JOBS).where(JOBS.c.team == team, JOBS.c.kind == kind).order_by(JOBS.c.name))

    def apps(self, teams=None, kind: str = APP) -> list[dict]:
        """Of these teams, or of all. Without their code."""
        query = select(*(column for column in JOBS.c if column.name != "code")).where(JOBS.c.kind == kind)
        if teams is not None:
            query = query.where(JOBS.c.team.in_(list(teams)))
        return self._all(query.order_by(JOBS.c.team, JOBS.c.title))

    def job(self, team: str, name: str) -> dict | None:
        return next(iter(self._all(select(JOBS).where(JOBS.c.team == team, JOBS.c.name == name))), None)

    def add_job(self, **values) -> dict:
        self._change(insert(JOBS).values(id=uuid.uuid4().hex, **_to_row(values)))
        return self.job(values["team"], values["name"])

    def change_job(self, job_id: str, **values) -> bool:
        return bool(self._change(update(JOBS).where(JOBS.c.id == job_id).values(**_to_row(values))))

    def delete_job(self, job_id: str):
        self._change(delete(JOBS).where(JOBS.c.id == job_id))

    def followers(self) -> list[dict]:
        """Jobs that follow others, in every team."""
        return self._all(select(JOBS).where(JOBS.c.enabled, JOBS.c.follows != "[]").order_by(JOBS.c.team, JOBS.c.name))

    def due(self, moment: datetime) -> list[dict]:
        wanted = JOBS.c.enabled, JOBS.c.next_at.is_not(None), JOBS.c.next_at <= moment
        return self._all(select(JOBS).where(*wanted).order_by(JOBS.c.next_at))

    # --- Runs ---------------------------------------------------------------------

    def add_run(self, job: dict, due: datetime, **about) -> dict:
        run = self._new_run(job, due, **about)
        self._change(insert(RUNS).values(**_to_row(run)))
        return self.run(run["id"])

    def add_repeat(self, values: dict) -> dict:
        """Beside its job, which may have changed or be gone. Nothing follows it, and nobody hears about it."""
        job = values | {"id": uuid.uuid4().hex, "name": values["job_name"], "late_after": 0, "kind": JOB}
        run = self._new_run(job, values["due"], values["asked_by"], counts=False)
        run |= {name: values[name] for name in ("repeat_of", "inputs", "image")} | {"final": True}
        self._change(insert(RUNS).values(**_to_row(run)))
        return self.run(run["id"])

    def follow(self, job: dict, due: datetime, time_zone: str, seen: datetime):
        """Start a job because of the ones before it. Both or neither, so a crash can't lose it or start it twice."""
        run = self._new_run(job | {"time_zone": job["time_zone"] or time_zone}, due)
        with self.engine.begin() as connection:
            connection.execute(update(JOBS).where(JOBS.c.id == job["id"]).values(followed_at=seen))
            connection.execute(insert(RUNS).values(**_to_row(run)))

    def _new_run(self, job, due, asked_by="", state=WAITING, reason="", counts=True, ask_key="") -> dict:
        late = job["late_after"] and not asked_by  # someone who asked for a run is watching it
        kept = ("team", "file", "code_hash", "pack", "time_zone", "parameters", "author", "release_id", "release")
        kept += ("project", "lock_hash", "kind")
        return {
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
            "late_at": due + timedelta(minutes=job["late_after"]) if late and state in ACTIVE else None,
            "final": False,
            "handled": state not in ACTIVE,
            "counts": counts,
            "ask_key": ask_key,
        } | {name: job[name] for name in kept}

    def run(self, run_id: str) -> dict | None:
        return next(iter(self._all(select(RUNS).where(RUNS.c.id == run_id))), None)

    def asked(self, team: str, by: str, key: str) -> dict | None:
        """The run that a caller already asked for under this key."""
        wanted = RUNS.c.team == team, RUNS.c.asked_by == by, RUNS.c.ask_key == key
        return next(iter(self._all(select(RUNS).where(*wanted))), None)

    def active(self) -> list[dict]:
        """Every run that hasn't ended, oldest first, without its code."""
        shown = [column for column in RUNS.c if column.name not in ("code", "output", "log")]
        return self._all(select(*shown).where(RUNS.c.state.in_(ACTIVE)).order_by(RUNS.c.created, RUNS.c.id))

    def renew(self, run_id: str, job: dict):
        """A release came while this waited, so it runs what the job is now."""
        kept = ("file", "code", "code_hash", "pack", "parameters", "author", "release_id", "release")
        kept += ("project", "lock_hash")
        self.change_run(run_id, (WAITING,), created=now(), **{name: job[name] for name in kept})
        return self.run(run_id)

    # --- Releases -----------------------------------------------------------------

    def add_release(self, team: str, name: str, **values) -> dict:
        last = select(func.max(RELEASES.c.number)).where(RELEASES.c.team == team, RELEASES.c.name == name)
        release = {"id": uuid.uuid4().hex[:16], "team": team, "name": name, "created": now(), "state": "waiting"}
        with self.engine.begin() as connection:
            release["number"] = (connection.execute(last).scalar() or 0) + 1
            waiting = RELEASES.c.team == team, RELEASES.c.name == name, RELEASES.c.state == "waiting"
            connection.execute(update(RELEASES).where(*waiting).values(state="outdated"))
            connection.execute(insert(RELEASES).values(**_to_row(release | EMPTY | values)))
        return self.release(release["id"])

    def release(self, release_id: str) -> dict | None:
        return next(iter(self._all(select(RELEASES).where(RELEASES.c.id == release_id))), None)

    def releases(self, team: str, name: str | None = None) -> list[dict]:
        """Without their files, the newest first."""
        query = select(*(column for column in RELEASES.c if column.name != "bundle")).where(RELEASES.c.team == team)
        if name:
            query = query.where(RELEASES.c.name == name)
        return self._all(query.order_by(RELEASES.c.created.desc()).limit(200))

    def change_release(self, release_id: str, **values):
        self._change(update(RELEASES).where(RELEASES.c.id == release_id).values(**_to_row(values)))

    def use_release(self, release: dict, jobs: dict[str, dict], removed: list[str]):
        """All of it or nothing, so a chain is never half old and half new."""
        team = release["team"]
        with self.engine.begin() as connection:
            there = connection.execute(select(JOBS.c.name, JOBS.c.id).where(JOBS.c.team == team)).all()
            ids = {name: job_id for name, job_id in there}
            for name, values in jobs.items():
                if name in ids:
                    connection.execute(update(JOBS).where(JOBS.c.id == ids[name]).values(**_to_row(values)))
                else:
                    new = {"id": uuid.uuid4().hex, "team": team, "name": name}
                    connection.execute(insert(JOBS).values(**new, **_to_row(values)))
            connection.execute(delete(JOBS).where(JOBS.c.team == team, JOBS.c.name.in_(removed)))
            ours = RELEASES.c.team == team, RELEASES.c.name == release["name"], RELEASES.c.state == "live"
            connection.execute(update(RELEASES).where(*ours).values(state="replaced"))
            connection.execute(update(RELEASES).where(RELEASES.c.id == release["id"]).values(state="live"))

    def latest(self, team: str) -> dict[str, dict]:
        """The last run of each job that others go by. Some runs are only somebody trying something."""
        number = func.row_number().over(partition_by=RUNS.c.job_id, order_by=RUNS.c.created.desc()).label("number")
        shown = [RUNS.c[name] for name in ("id", "job_id", "job_name", "state", "due", "ended", "time_zone")]
        wanted = RUNS.c.team == team, RUNS.c.counts, RUNS.c.state != SKIPPED
        ranked = select(*shown, number).where(*wanted).subquery()
        there = ranked.c.job_id.in_(select(JOBS.c.id))  # a new job can have the name of a deleted one
        return {run["job_name"]: run for run in self._all(select(ranked).where(ranked.c.number == 1, there))}

    def runs(self, team: str, name: str | None = None, limit: int = 50, kind: str = JOB) -> list[dict]:
        shown = [column for column in RUNS.c if column.name not in ("code", "output", "log")]
        query = select(*shown, (RUNS.c.output.is_not(None)).label("has_output"))
        query = query.where(RUNS.c.team == team, RUNS.c.kind == kind)
        if name:
            query = query.where(RUNS.c.job_name == name)
        return self._all(query.order_by(RUNS.c.created.desc(), RUNS.c.id).limit(limit))

    def change_run(self, run_id: str, expected: tuple[str, ...] = ACTIVE, **values) -> bool:
        """Change a run, unless it has moved on meanwhile. A run that has ended never changes again."""
        if values.get("state") in ENDED:
            values |= {"ended": now()}
        wanted = RUNS.c.id == run_id, RUNS.c.state.in_(expected)
        return bool(self._change(update(RUNS).where(*wanted).values(**_to_row(values))))

    def retry(self, run: dict, wait: timedelta):
        """The same again: the same code, for the same time. The first run stays in the history."""
        again = run | {
            "id": uuid.uuid4().hex[:16],
            "state": WAITING,
            "created": now(),
            "started": None,
            "ended": None,
            "claims": [],
            "log": "",
            "output": None,
            "attempt": run["attempt"] + 1,
            "ask_key": "",
            "retry_of": run["id"],
            "not_before": now() + wait,
            "final": False,
            "tell": False,
            "handled": False,
            "reason": f"It failed, and will be tried again. {run['reason']}",
        }
        with self.engine.begin() as connection:  # both or neither, so a crash can't lose a retry or make two
            if connection.execute(update(RUNS).where(*_unhandled(run["id"])).values(**HANDLED)).rowcount:
                connection.execute(insert(RUNS).values(**_to_row(again)))

    def later_attempt(self, run_id: str) -> str:
        """The run that tried again after this one, if there is one."""
        with self.engine.connect() as connection:
            return connection.execute(select(RUNS.c.id).where(RUNS.c.retry_of == run_id)).scalar() or ""

    def unhandled(self) -> list[dict]:
        """Runs that have ended, and that nobody has acted on."""
        shown = [column for column in RUNS.c if column.name not in ("log", "output")]
        wanted = RUNS.c.state.in_(ENDED), RUNS.c.handled.is_(false())
        return self._all(select(*shown).where(*wanted).order_by(RUNS.c.ended))

    def handle(self, run: dict, job: dict | None = None, changes: dict | None = None, alerts: list[dict] = ()):
        """Done with a run that has ended. Remembers what people were told, together with the email itself."""
        with self.engine.begin() as connection:
            if connection.execute(update(RUNS).where(*_unhandled(run["id"])).values(**HANDLED)).rowcount:
                _tell(connection, run, job, changes, alerts)

    def late(self, moment: datetime) -> list[dict]:
        return [run for run in self.active() if run["late_at"] and run["late_at"] <= moment]

    def told_late(self, run: dict, job: dict | None = None, changes: dict | None = None, alerts: list[dict] = ()):
        with self.engine.begin() as connection:
            connection.execute(update(RUNS).where(RUNS.c.id == run["id"]).values(late_at=None))
            _tell(connection, run, job, changes, alerts)

    # --- Alerts -------------------------------------------------------------------

    def alerts(self, channel: str) -> list[dict]:
        """The ones that nobody has been sent yet."""
        with self.engine.connect() as connection:
            wanted = ALERTS.c.done.is_(None), ALERTS.c.channel == channel
            waiting = select(ALERTS).where(*wanted).order_by(ALERTS.c.created)
            return [dict(row._mapping) for row in connection.execute(waiting)]

    def add_test(self, alerts: list[dict]):
        with self.engine.begin() as connection:
            _tell(connection, {"job_name": "", "id": ""}, None, None, alerts)

    def alert_done(self, alert_id: str, problem: str = ""):
        self._change(update(ALERTS).where(ALERTS.c.id == alert_id).values(done=now(), problem=problem))

    def tidy(self, keep: dict[str, int]):
        """Forget old runs: the oldest of each job beyond its team's limit, and those of jobs deleted long ago."""
        number = func.row_number().over(partition_by=RUNS.c.job_id, order_by=RUNS.c.created.desc()).label("number")
        ranked = select(RUNS.c.id, RUNS.c.team, number).where(RUNS.c.handled).subquery()
        for team, most in keep.items():
            old = select(ranked.c.id).where(ranked.c.team == team, ranked.c.number > most)
            self._change(delete(RUNS).where(RUNS.c.id.in_(old)))
        gone = RUNS.c.job_id.not_in(select(JOBS.c.id)), RUNS.c.created < now() - FORGET_AFTER
        self._change(delete(RUNS).where(*gone, RUNS.c.handled))
        number = func.row_number().over(
            partition_by=(RELEASES.c.team, RELEASES.c.name), order_by=RELEASES.c.number.desc()
        )
        old = select(RELEASES.c.id, number.label("number")).subquery()
        in_use = select(RUNS.c.release_id).where(RUNS.c.state.in_(ACTIVE))
        wanted = RELEASES.c.id.in_(select(old.c.id).where(old.c.number > KEEP_RELEASES)), RELEASES.c.state != "live"
        self._change(delete(RELEASES).where(*wanted, RELEASES.c.id.not_in(in_use)))
        self._change(delete(ALERTS).where(ALERTS.c.created < now() - FORGET_AFTER))
