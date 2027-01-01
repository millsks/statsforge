"""Forms: reports that people run with their own choices, without seeing any code.

Each run is one of the team's job account, like a scheduled job, and it can only read. What it gives back is for the
person who asked and nobody else. They can open it again for some days, for as long as they may open the form.
"""

import json
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import (
    Column,
    DateTime,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    func,
    insert,
    select,
    update,
)

from .apps import check_served
from .job_store import FORM, JOBS, add_columns, now
from .jobs import JobError, check_schedule, waits_for_approval
from .pages import LONGEST_TITLE, PageRefused, claims_needed, unpacked
from .questions import DATE, BadQuestion, check_questions
from .settings import Settings, Team

MOST_FILES, MOST_BYTES = 10, 50 << 20  # that one result has for people to download
MOST_KEPT = 20  # results of one form for one person
FILE = re.compile(r"[\w(][\w ().,+-]{0,98}\.[A-Za-z0-9]{1,10}")

metadata = MetaData()
RESULTS = Table(
    "statsforge_form_results",
    metadata,
    Column("run", String(16), primary_key=True),
    Column("form", String(32), nullable=False, index=True),
    Column("team", String(100), nullable=False),
    Column("person", String(255), nullable=False),
    Column("title", String(LONGEST_TITLE), nullable=False),
    Column("choices", Text, nullable=False),
    Column("claims", Text, nullable=False),  # what someone needs to open it, besides the form
    Column("created", DateTime, nullable=False),
    Column("page", LargeBinary, nullable=False),  # HTML, compressed with gzip
)
FILES = Table(
    "statsforge_form_files",
    metadata,
    Column("run", String(16), primary_key=True),
    Column("name", String(120), primary_key=True),
    Column("size", Integer, nullable=False),
    Column("content", LargeBinary, nullable=False),
)
ABOUT = [column for column in RESULTS.columns if column.name != "page"]


def check_form(name: str, asked: dict, team: Team, settings: Settings) -> dict:
    """The values to store for a form. Raises JobError."""
    if not team.jobs.forms.max_running:
        raise JobError("This team can't have forms. An administrator can allow them.")
    found = check_served(name, asked, team, settings, "form")
    zone = asked.get("time_zone") or "UTC"
    check_schedule("0 0 * * *", zone if isinstance(zone, str) else str(zone))  # says if that isn't a time zone
    try:
        questions = check_questions(asked.get("ask") or {}, found["parameters"])
    except BadQuestion as error:
        raise JobError(str(error)) from None
    return found | {"kind": FORM, "ask": questions, "time_zone": zone, "always_on": False}


def today(form: dict) -> date:
    return datetime.now(ZoneInfo(form["time_zone"] or "UTC")).date()


class Results:
    def __init__(self, url: str):
        options = {} if url.startswith("sqlite") else {"pool_size": 1, "max_overflow": 3}
        self.engine = create_engine(url, pool_pre_ping=True, **options)
        metadata.create_all(self.engine)
        add_columns(self.engine, metadata)

    def answer(self, run: dict, claims, title: str, content: bytes):
        """What people see. A program that answers twice replaces what it said first."""
        unpacked(content)
        values = {"title": title, "page": content, "claims": json.dumps(sorted(claims))}
        with self.engine.begin() as connection:
            same = RESULTS.c.run == run["id"]
            if connection.execute(update(RESULTS).where(same).values(**values)).rowcount:
                return
            about = {"run": run["id"], "form": run["job_id"], "team": run["team"], "person": run["asked_by"]}
            about |= {"choices": json.dumps(run["parameters"]), "created": now()}
            connection.execute(insert(RESULTS).values(**about, **values))

    def add_file(self, run: dict, name: str, content: bytes):
        if not FILE.fullmatch(name):
            raise PageRefused(f"{name!r} can't be downloaded. Use a short name with an ending, such as sales.xlsx.")
        with self.engine.begin() as connection:
            if not connection.execute(select(RESULTS.c.run).where(RESULTS.c.run == run["id"])).first():
                raise PageRefused("There is nothing to show yet. The page comes first, and then its files.")
            connection.execute(delete(FILES).where(FILES.c.run == run["id"], FILES.c.name == name))
            there = select(func.count(), func.coalesce(func.sum(FILES.c.size), 0)).where(FILES.c.run == run["id"])
            count, size = connection.execute(there).one()
            if count >= MOST_FILES or size + len(content) > MOST_BYTES:
                raise PageRefused(f"A result has {MOST_FILES} files at most, with {MOST_BYTES >> 20} MB together.")
            connection.execute(insert(FILES).values(run=run["id"], name=name, size=len(content), content=content))

    def about(self, run_id: str) -> dict | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(*ABOUT).where(RESULTS.c.run == run_id)).mappings().first()
            if row is None:
                return None
            files = select(FILES.c.name, FILES.c.size).where(FILES.c.run == run_id).order_by(FILES.c.name)
            return self._shown(row) | {"files": [dict(one) for one in connection.execute(files).mappings()]}

    @staticmethod
    def _shown(row) -> dict:
        kept = {"choices": json.loads(row["choices"]), "claims": frozenset(json.loads(row["claims"]))}
        return dict(row) | kept

    def of(self, form: dict, person: str) -> list[dict]:
        """What someone still has of a form, the newest first."""
        wanted = select(*ABOUT).where(RESULTS.c.form == form["id"], RESULTS.c.person == person)
        with self.engine.connect() as connection:
            rows = connection.execute(wanted.order_by(RESULTS.c.created.desc()).limit(MOST_KEPT)).mappings()
            return [self._shown(row) for row in rows]

    def page(self, run_id: str) -> bytes | None:
        with self.engine.connect() as connection:
            return connection.execute(select(RESULTS.c.page).where(RESULTS.c.run == run_id)).scalar()

    def file(self, run_id: str, name: str) -> bytes | None:
        with self.engine.connect() as connection:
            wanted = select(FILES.c.content).where(FILES.c.run == run_id, FILES.c.name == name)
            return connection.execute(wanted).scalar()

    def forget_old(self, days: dict[str, float]):
        """After their team's time, beyond what one person keeps, and once the form is gone."""
        order = {"partition_by": (RESULTS.c.form, RESULTS.c.person), "order_by": RESULTS.c.created.desc()}
        ranked = select(RESULTS.c.run, func.row_number().over(**order).label("number")).subquery()
        old = [RESULTS.c.run.in_(select(ranked.c.run).where(ranked.c.number > MOST_KEPT))]
        old += [(RESULTS.c.team == team) & (RESULTS.c.created < now() - timedelta(days=n)) for team, n in days.items()]
        old += [RESULTS.c.team.not_in(list(days))]
        old += [RESULTS.c.form.not_in(select(JOBS.c.id))]
        with self.engine.begin() as connection:
            for one in old:
                connection.execute(delete(RESULTS).where(one))
            connection.execute(delete(FILES).where(FILES.c.run.not_in(select(RESULTS.c.run))))


class Forms:
    def __init__(self, scheduler, results: Results):
        self.scheduler, self.store, self.results = scheduler, scheduler.store, results

    # --- Who may use one ------------------------------------------------------------------

    async def needs(self, form: dict, team: Team) -> frozenset[str]:
        """The claims that a reader has to have. Raises JobAccessRefused if nobody can say."""
        return claims_needed(self.scheduler.settings, team, await self.scheduler.apps.account_claims(team))

    async def may_open(self, form: dict, reader) -> bool:
        team = self.scheduler.teams().get(form["team"])
        if not form["enabled"] or not team or not team.jobs or not team.jobs.forms.max_running:
            return False
        if not reader.may_open(form | {"claims": frozenset()}):  # before asking anyone about the account
            return False
        return reader.may_open(form | {"claims": await self.needs(form, team)})

    def claims_of(self, run: dict) -> frozenset[str]:
        team = self.scheduler.teams()[run["team"]]
        return claims_needed(self.scheduler.settings, team, run["claims"])

    # --- Running one ----------------------------------------------------------------------

    async def run(self, form: dict, person: str, values: dict) -> dict:
        """Ask for the report with these choices. Raises JobError, with a message for the reader."""
        team = self.scheduler.teams()[form["team"]]
        if waits_for_approval(form, await self.scheduler.apps.account_claims(team)):
            raise JobError("The team still has to approve this report before anyone can run it.")
        going = [run for run in self.store.active() if run["kind"] == FORM and run["team"] == form["team"]]
        if any(run["asked_by"] == person for run in going):
            raise JobError(f"You already have a report of {team.title} running. Wait for it, or stop it first.")
        job = self.store.job(form["team"], form["name"])
        job |= {"parameters": job["parameters"] | values}
        run = self.store.add_run(job, now(), asked_by=person, counts=False)
        self.scheduler.look_now()
        return run

    def waits_behind(self, run: dict) -> int:
        """How many come before one that waits."""
        ours = [one for one in self.store.active() if one["kind"] == FORM and one["team"] == run["team"]]
        waiting = [one["id"] for one in ours if one["state"] == "waiting"]
        return waiting.index(run["id"]) if run["id"] in waiting else 0

    def for_run(self, run: dict) -> dict:
        """What the program hears about its reader, and which of their choices are dates."""
        form = self.store.job(run["team"], run["job_name"])
        asked = form["ask"] if form and form["id"] == run["job_id"] else []
        return {"reader": run["asked_by"], "dates": [one["name"] for one in asked if one["type"] == DATE]}

    def teams_keep(self) -> dict[str, float]:
        return {key: team.jobs.forms.keep_days for key, team in self.scheduler.teams().items() if team.jobs}

    def forget_old(self):
        self.results.forget_old(self.teams_keep())
