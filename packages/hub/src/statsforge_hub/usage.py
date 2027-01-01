"""How much each team uses, by day, so that administrators can set limits that fit.

The hub looks at the sessions once a minute, and counts each run when it ends. Sessions say how much memory their
programs use and how large the team's folder is, and the data gateway says how large the team's tables are.
"""

import csv
import io
import time
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import (
    BigInteger,
    Column,
    Date,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    case,
    create_engine,
    delete,
    distinct,
    func,
    insert,
    select,
    update,
)
from tornado.ioloop import PeriodicCallback

from .job_access import is_account
from .job_store import APP, FAILED, FORM, JOB, add_columns, now
from .settings import Settings, Team, amount

SESSION = "session"  # the other kinds are those of runs
EVERY = 60  # seconds between looks
MEASURE_AGAIN = timedelta(hours=20)  # a folder's size, once a day
GIVE_UP = 3600  # seconds until another session is asked for it
GB = 1024**3

metadata = MetaData()
PEOPLE = Table(
    "statsforge_usage_people",
    metadata,
    Column("day", Date, primary_key=True),
    Column("team", String(100), primary_key=True),
    Column("kind", String(8), primary_key=True),
    Column("person", String(255), primary_key=True),  # only to count them, and empty for jobs
    Column("seconds", Float, nullable=False),
    Column("reserved", Float, nullable=False),  # gigabytes of memory, times seconds
)
TEAMS = Table(
    "statsforge_usage_teams",
    metadata,
    Column("day", Date, primary_key=True),
    Column("team", String(100), primary_key=True),
    Column("sessions", Integer, nullable=False, default=0),  # the most at once
    Column("memory", BigInteger, nullable=False, default=0),  # the most that one session or run used
    Column("runs", Integer, nullable=False, default=0),
    Column("failed", Integer, nullable=False, default=0),
    Column("folder", BigInteger),  # bytes, at the last look
    Column("folder_at", String(32)),
    Column("tables", BigInteger),
)
HEAD = (
    *("day", "organization", "team", "people", "session_hours", "reserved_gb_hours", "most_sessions"),
    *("most_memory_bytes", "job_runs", "failed_runs", "job_hours", "folder_bytes", "database_bytes", "app_hours"),
    "form_hours",
)


def today() -> date:
    return datetime.now(UTC).date()


class Usage:
    def __init__(self, url: str, settings: Settings, clock=time.monotonic):
        self.settings, self.clock = settings, clock
        options = {} if url.startswith("sqlite") else {"pool_size": 1, "max_overflow": 2}
        self.engine = create_engine(url, pool_pre_ping=True, **options)
        metadata.create_all(self.engine)
        add_columns(self.engine, metadata)
        self._looked, self._asked = None, {}
        self.apps = list  # the teams of the live apps that run now, each as often as it has one

    def start(self, users):
        self._timer = PeriodicCallback(lambda: self.look(users), EVERY * 1000)
        self._timer.start()

    # --- Counting -------------------------------------------------------------------

    def look(self, users):
        """Add the time since the last look for each session that is running."""
        moment = self.clock()
        # After a pause of the whole computer, nobody knows how long they really ran.
        passed = min(moment - self._looked, 3 * EVERY) if self._looked is not None else 0
        self._looked = moment
        found = {}
        for user in list(users.values()):
            for spawner in [] if is_account(user.name) else list(user.spawners.values()):
                team = self.settings.team((spawner.user_options or {}).get("team", ""))
                if spawner.ready and team:
                    found.setdefault(team.key, (team, []))[1].append(user.name)
        running = [team for key in self.apps() if (team := self.settings.team(key)) and team.jobs]
        with self.engine.begin() as connection:
            for team in running:
                self._spend(connection, team, APP, "", passed)
            for team, people in found.values():
                self._most(connection, team, "sessions", len(people))
                for person in people:
                    self._spend(connection, team, SESSION, person, passed)

    def run_ended(self, run: dict, state: str):
        team = self.settings.team(run["team"])
        if team is None or not run["started"]:
            return
        with self.engine.begin() as connection:
            self._spend(connection, team, run["kind"], "", max(0.0, (now() - run["started"]).total_seconds()))
            if run["kind"] != JOB:
                return
            self._add(connection, TEAMS, {"team": team.key}, {"runs": 1, "failed": int(state == FAILED)})

    def reported(self, team: Team, memory: int, folder: int | None) -> bool:
        """What a session says about itself. The answer is whether it should measure the team's folder."""
        with self.engine.begin() as connection:
            self._most(connection, team, "memory", min(memory, amount(team.mem_limit)))
            if folder is not None:
                self._asked.pop(team.key, None)
                self._set(connection, team, folder=folder, folder_at=now().isoformat())
                return False
            known = select(func.max(TEAMS.c.folder_at)).where(TEAMS.c.team == team.key)
            last = connection.execute(known).scalar()
        if last and now() - datetime.fromisoformat(last) < MEASURE_AGAIN:
            return False
        if self.clock() - self._asked.get(team.key, -GIVE_UP) < GIVE_UP:
            return False
        self._asked[team.key] = self.clock()
        return True

    def tables(self, sizes: dict[str, int]):
        """From the data gateway: how large each database schema is."""
        with self.engine.begin() as connection:
            for team in self._teams():
                schemas = {one["schema"] for one in team.libraries.values() if one["kind"] == "postgres"}
                if schemas & sizes.keys():
                    self._set(connection, team, tables=sum(sizes.get(schema, 0) for schema in schemas))

    def _teams(self) -> list[Team]:
        return [team for one in self.settings.organizations.values() for team in one.teams.values()]

    def _spend(self, connection, team: Team, kind: str, person: str, seconds: float):
        about = {"team": team.key, "kind": kind, "person": person}
        memory = amount(team.mem_request)
        if kind in (APP, FORM) and team.jobs:
            memory = min(memory, amount({APP: team.jobs.apps, FORM: team.jobs.forms}[kind].mem_limit))
        reserved = seconds * memory / GB
        self._add(connection, PEOPLE, about, {"seconds": seconds, "reserved": reserved})

    def _most(self, connection, team: Team, name: str, value: int):
        column = TEAMS.c[name]
        self._write(connection, TEAMS, {"team": team.key}, {name: case((column < value, value), else_=column)}, value)

    def _set(self, connection, team: Team, **values):
        self._write(connection, TEAMS, {"team": team.key}, values)

    def _add(self, connection, table, about: dict, values: dict):
        more = {name: table.c[name] + value for name, value in values.items()}
        self._write(connection, table, about, more, values)

    @staticmethod
    def _write(connection, table, about: dict, changes: dict, first=None):
        """Change today's row, or make it. ``first`` has the values for a new one, if they aren't the changes."""
        about = {"day": today(), **about}
        same = [table.c[name] == value for name, value in about.items()]
        if connection.execute(update(table).where(*same).values(**changes)).rowcount:
            return
        given = changes if first is None else first if isinstance(first, dict) else dict.fromkeys(changes, first)
        connection.execute(insert(table).values(**about, **given))

    def forget_old(self):
        if days := self.settings.hub["usage_days"]:
            with self.engine.begin() as connection:
                for table in (PEOPLE, TEAMS):
                    connection.execute(delete(table).where(table.c.day < today() - timedelta(days=days)))

    # --- Looking --------------------------------------------------------------------

    def of(self, teams: Iterable[str], days: int) -> dict:
        """What these teams used together. Someone who works in two of them counts once."""
        teams, since = list(teams), today() - timedelta(days=days - 1)
        mine, ours = (PEOPLE.c.team.in_(teams), PEOPLE.c.day >= since), (TEAMS.c.team.in_(teams), TEAMS.c.day >= since)
        hours = dict.fromkeys(("session_hours", "job_hours", "app_hours", "form_hours"), 0.0)
        found = {"people": 0, "reserved": 0.0} | hours
        with self.engine.connect() as connection:
            columns = PEOPLE.c.kind, func.count(distinct(PEOPLE.c.person)), func.sum(PEOPLE.c.seconds)
            wanted = select(*columns, func.sum(PEOPLE.c.reserved)).where(*mine).group_by(PEOPLE.c.kind)
            for kind, people, seconds, reserved in connection.execute(wanted):
                found[f"{kind}_hours"] = seconds / 3600
                found["reserved"] += reserved / 3600
                if kind == SESSION:
                    found["people"] = people
            most = [func.max(TEAMS.c[name]) for name in ("sessions", "memory")]
            most += [func.sum(TEAMS.c[name]) for name in ("runs", "failed")]
            row = connection.execute(select(*most).where(*ours)).one()
            found |= dict(zip(("sessions", "memory", "runs", "failed"), (value or 0 for value in row), strict=True))
            for name in ("folder", "tables"):
                found[name] = self._latest(connection, teams, TEAMS.c[name])
        return found

    @staticmethod
    def _latest(connection, teams: list[str], column) -> int | None:
        """The last known size of each, added up. It may be from before the days that someone looks at."""
        known = TEAMS.c.team.in_(teams), column.is_not(None)
        last = select(TEAMS.c.team, func.max(TEAMS.c.day).label("day")).where(*known).group_by(TEAMS.c.team).subquery()
        same = (TEAMS.c.team == last.c.team) & (TEAMS.c.day == last.c.day)
        total = connection.execute(select(func.sum(column)).select_from(TEAMS.join(last, same))).scalar()
        return None if total is None else int(total)

    def as_csv(self, teams: Iterable[str], days: int) -> str:
        """One line for each team and day."""
        teams, since, rows = list(teams), today() - timedelta(days=days - 1), {}
        with self.engine.connect() as connection:
            for one in connection.execute(select(TEAMS).where(TEAMS.c.team.in_(teams), TEAMS.c.day >= since)):
                rows[one.day, one.team] = {
                    "most_sessions": one.sessions,
                    "most_memory_bytes": one.memory,
                    "job_runs": one.runs,
                    "failed_runs": one.failed,
                    "folder_bytes": one.folder,
                    "database_bytes": one.tables,
                }
            columns = PEOPLE.c.day, PEOPLE.c.team, PEOPLE.c.kind
            sums = func.count(distinct(PEOPLE.c.person)), func.sum(PEOPLE.c.seconds), func.sum(PEOPLE.c.reserved)
            wanted = select(*columns, *sums).where(PEOPLE.c.team.in_(teams), PEOPLE.c.day >= since).group_by(*columns)
            for day, team, kind, people, seconds, reserved in connection.execute(wanted):
                row = rows.setdefault((day, team), {})
                row[f"{kind}_hours"] = round(seconds / 3600, 2)
                row["reserved_gb_hours"] = round(row.get("reserved_gb_hours", 0) + reserved / 3600, 2)
                if kind == SESSION:
                    row["people"] = people
        written = io.StringIO()
        writer = csv.DictWriter(written, HEAD, restval=0, lineterminator="\n")
        writer.writeheader()
        for (day, key), row in sorted(rows.items()):
            organization, _, team = key.partition("/")
            writer.writerow({"day": day.isoformat(), "organization": organization, "team": team} | row)
        return written.getvalue()


def size(value: int | None) -> str:
    """For people, such as 3.1 GB."""
    if value is None:
        return "Not known"
    units = ["bytes", "KB", "MB", "GB", "TB"]
    while value >= 1024 and len(units) > 1:
        value /= 1024
        units.pop(0)
    return f"{value:.0f} {units[0]}" if value >= 10 or value == int(value) else f"{value:.1f} {units[0]}"
