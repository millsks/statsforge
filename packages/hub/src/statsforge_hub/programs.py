"""Follows each SAS program of a team until it is retired: who converts it, whether the results match, and who agreed.

Every step is in a log that only grows. The evidence is a comparison without any of the data in it, so everyone on the
team may see it.
"""

import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    func,
    insert,
    select,
    update,
)

from .job_store import add_columns, now

NOT_STARTED, CONVERTING, SIDE_BY_SIDE, WAITING = "not started", "converting", "side by side", "waiting for approval"
SWITCHED, RETIRED, DROPPED = "switched", "retired", "not needed"
STATES = (NOT_STARTED, CONVERTING, SIDE_BY_SIDE, WAITING, SWITCHED, RETIRED, DROPPED)
# What people can set themselves. The others need evidence, another person, or a reason.
BY_HAND = (NOT_STARTED, CONVERTING, SIDE_BY_SIDE)
EFFORTS = ("easy", "moderate", "hard", "")
MOST_PROGRAMS, MOST_CHECKS = 20_000, 2_000  # of one team, and of one program
MOST_REPORT = 1 << 20  # characters

metadata = MetaData()
PROGRAMS = Table(
    "statsforge_programs",
    metadata,
    Column("id", String(16), primary_key=True),
    Column("team", String(100), nullable=False, index=True),
    Column("name", String(300), nullable=False),  # the SAS file, as the scanner names it
    Column("lines", Integer, nullable=False),
    Column("effort", String(10), nullable=False),
    Column("why", Text, nullable=False),
    Column("procs", Text, nullable=False),
    Column("owner", String(255), nullable=False),
    Column("state", String(24), nullable=False),
    Column("python", String(300), nullable=False),  # what replaces it
    Column("outputs", Text, nullable=False),  # the tables that have to match in each cycle
    Column("since", DateTime),  # when both versions began to run side by side
    Column("asked_by", String(255), nullable=False),
    Column("approved_by", String(255), nullable=False),
    Column("approved_at", DateTime),
    Column("evidence", Text, nullable=False),  # the checks that the approval is based on
    Column("kept", Text, nullable=False),  # once retired: where its code, logs and data are
    Column("created", DateTime, nullable=False),
    Column("updated", DateTime, nullable=False),
    UniqueConstraint("team", "name"),
)
CHECKS = Table(
    "statsforge_program_checks",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("program", String(16), nullable=False, index=True),
    Column("cycle", String(40), nullable=False),  # such as 2026-12
    Column("output", String(100), nullable=False),
    Column("matches", Boolean, nullable=False),
    Column("compared", BigInteger, nullable=False),
    Column("different", BigInteger, nullable=False),
    Column("from_file", Boolean, nullable=False),  # whether the SAS side was a file, with its fingerprint
    Column("report", Text, nullable=False),
    Column("person", String(255), nullable=False),  # for a job, its author
    Column("job", String(40), nullable=False),
    Column("run", String(16), nullable=False),
    Column("at", DateTime, nullable=False),
)
LOG = Table(
    "statsforge_program_log",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("program", String(16), nullable=False, index=True),
    Column("at", DateTime, nullable=False),
    Column("person", String(255), nullable=False),
    Column("what", Text, nullable=False),
    Column("worked", Boolean, nullable=False),  # whoever did this can't approve the program
)
TITLES = {"owner": "Owner", "python": "Replaced by", "outputs": "Outputs"}
FACTS = ("lines", "effort", "why", "procs")  # what the scanner finds out


class ProgramRefused(Exception):
    """The message is safe to show to the person."""


@dataclass(frozen=True)
class Cycle:
    name: str
    matches: bool
    missing: tuple[str, ...]  # outputs that nobody compared
    checks: tuple[int, ...]  # the latest for each output
    people: frozenset[str]


def cycles(program: dict, checks: list[dict]) -> list[Cycle]:
    """The cycles since both versions run side by side, oldest first. For each output, the last check counts."""
    if program["since"] is None:
        return []
    found: dict[str, dict[str, dict]] = {}
    for check in checks:  # oldest first
        if check["at"] >= program["since"]:
            found.setdefault(check["cycle"], {})[check["output"]] = check
    made = []
    for name, outputs in found.items():
        missing = tuple(one for one in program["outputs"] if one not in outputs)
        wanted = [check for output, check in outputs.items() if output in program["outputs"]]
        good = bool(wanted) and not missing and all(check["matches"] for check in wanted)
        people = frozenset(check["person"] for check in wanted)
        made.append(Cycle(name, good, missing, tuple(check["id"] for check in wanted), people))
    return made


def in_a_row(found: list[Cycle]) -> list[Cycle]:
    """The cycles up to the last one that all match."""
    row = []
    for cycle in reversed(found):
        if not cycle.matches:
            break
        row.append(cycle)
    return row[::-1]


class ProgramStore:
    def __init__(self, url: str):
        options = {} if url.startswith("sqlite") else {"pool_size": 1, "max_overflow": 3}
        self.engine = create_engine(url, pool_pre_ping=True, **options)
        metadata.create_all(self.engine)
        add_columns(self.engine, metadata)

    # --- Looking --------------------------------------------------------------------

    def of(self, team: str) -> list[dict]:
        return self._programs(PROGRAMS.c.team == team)

    def one(self, team: str, name: str = "", program: str = "") -> dict | None:
        which = PROGRAMS.c.id == program if program else PROGRAMS.c.name == name
        found = self._programs(PROGRAMS.c.team == team, which)
        return found[0] if found else None

    def _programs(self, *wanted) -> list[dict]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(PROGRAMS).where(*wanted).order_by(PROGRAMS.c.name)).mappings()
            return [
                dict(row) | {"outputs": json.loads(row["outputs"]), "evidence": json.loads(row["evidence"])}
                for row in rows
            ]

    def counts(self, teams: Iterable[str]) -> dict[str, dict[str, int]]:
        columns = PROGRAMS.c.team, PROGRAMS.c.state
        wanted = select(*columns, func.count()).where(PROGRAMS.c.team.in_(list(teams))).group_by(*columns)
        found: dict[str, dict[str, int]] = {}
        with self.engine.connect() as connection:
            for team, state, count in connection.execute(wanted):
                found.setdefault(team, dict.fromkeys(STATES, 0))[state] = count
        return found

    def checks(self, program: dict) -> list[dict]:
        """Without the reports, which can be long."""
        return self._checks(CHECKS.c.program == program["id"])

    def _checks(self, wanted) -> list[dict]:
        columns = [column for column in CHECKS.columns if column.name != "report"]
        with self.engine.connect() as connection:
            rows = connection.execute(select(*columns).where(wanted).order_by(CHECKS.c.id)).mappings()
            return [dict(row) for row in rows]

    def matching(self, team: str, programs: list[dict]) -> dict[str, int]:
        """For a list: how many cycles in a row match, by program. One question to the database for all of them."""
        found: dict[str, list[dict]] = {}
        for check in self._checks(CHECKS.c.program.in_(select(PROGRAMS.c.id).where(PROGRAMS.c.team == team))):
            found.setdefault(check["program"], []).append(check)
        return {one["id"]: len(in_a_row(cycles(one, found.get(one["id"], [])))) for one in programs}

    def check(self, program: dict, number: int) -> dict | None:
        with self.engine.connect() as connection:
            wanted = select(CHECKS).where(CHECKS.c.program == program["id"], CHECKS.c.id == number)
            row = connection.execute(wanted).mappings().first()
            return dict(row) | {"report": json.loads(row["report"])} if row else None

    def log(self, program: dict) -> list[dict]:
        with self.engine.connect() as connection:
            wanted = select(LOG).where(LOG.c.program == program["id"]).order_by(LOG.c.id)
            return [dict(row) for row in connection.execute(wanted).mappings()]

    # --- Changing -------------------------------------------------------------------

    def add(self, team: str, person: str, found: list[dict]) -> tuple[int, int]:
        """Add programs, or bring what the scanner says about them up to date. Everything else about them stays."""
        known = {one["name"]: one for one in self.of(team)}
        new = [one for one in found if one["name"] not in known]
        if len(known) + len(new) > MOST_PROGRAMS:
            raise ProgramRefused(f"A team can follow up to {MOST_PROGRAMS:,} programs.")
        moment, changed = now(), 0
        with self.engine.begin() as connection:
            for one in found:
                facts = {name: one[name] for name in FACTS}
                if before := known.get(one["name"]):
                    if any(before[name] != value for name, value in facts.items()):
                        changed += 1
                        same = PROGRAMS.c.id == before["id"]
                        connection.execute(update(PROGRAMS).where(same).values(updated=moment, **facts))
                        self._note(connection, before["id"], person, "Scanned again, and the program has changed")
                    continue
                key = uuid.uuid4().hex[:16]
                empty = dict.fromkeys(("owner", "python", "asked_by", "approved_by", "kept"), "")
                about = {"id": key, "team": team, "name": one["name"], "state": NOT_STARTED, "outputs": '[""]'}
                about |= {"evidence": "[]", "created": moment, "updated": moment}
                connection.execute(insert(PROGRAMS).values(**about, **empty, **facts))
                self._note(connection, key, person, "Added to the list")
        return len(new), changed

    @staticmethod
    def _note(connection, program: str, person: str, what: str, worked: bool = False):
        connection.execute(insert(LOG).values(program=program, at=now(), person=person, what=what, worked=worked))

    def _change(self, program: dict, person: str, what: str, worked: bool = False, **values):
        """Only if nobody else has moved it on in the meantime."""
        same = PROGRAMS.c.id == program["id"], PROGRAMS.c.state == program["state"]
        with self.engine.begin() as connection:
            if not connection.execute(update(PROGRAMS).where(*same).values(updated=now(), **values)).rowcount:
                raise ProgramRefused("Someone else has just changed this program. Look at it again.")
            self._note(connection, program["id"], person, what, worked)

    def change(self, program: dict, person: str, **given):
        """The owner, what replaces it, the outputs that count, and the first steps."""
        values, said = {}, []
        state = given.pop("state", None)
        if program["state"] not in BY_HAND:
            if state is not None or "outputs" in given:
                raise ProgramRefused(f"This program is {program['state']}. Use go_back first, and say why.")
        if state is not None and state != program["state"]:
            if state not in BY_HAND:
                raise ProgramRefused(
                    f"Set the state to one of {', '.join(BY_HAND)}. The others have steps of their own."
                )
            values["state"], values["since"] = state, now() if state == SIDE_BY_SIDE else None
            said.append(f"Now {state}")
        for name, value in given.items():
            if value != program[name]:
                values[name] = json.dumps(value) if name == "outputs" else value
                shown = ", ".join(one or "the only output" for one in value) if name == "outputs" else value
                said.append(f"{TITLES[name]}: {shown or 'nobody' if name == 'owner' else shown or 'none'}")
        if values.get("state", program["state"]) == SIDE_BY_SIDE and not (values.get("owner") or program["owner"]):
            raise ProgramRefused("Give the program an owner before both versions run side by side.")
        if values:
            # Giving it to someone isn't work on it, but having owned it is.
            self._change(program, person, ". ".join(said), worked=set(values) != {"owner"}, **values)
            if "owner" in values and program["owner"]:
                with self.engine.begin() as connection:
                    self._note(connection, program["id"], program["owner"], "No longer the owner", worked=True)

    def add_check(self, program: dict, person: str, given: dict) -> int:
        if program["state"] in (RETIRED, DROPPED):
            raise ProgramRefused(f"This program is {program['state']}.")
        named = program["outputs"]
        with self.engine.begin() as connection:
            count = select(func.count()).select_from(CHECKS).where(CHECKS.c.program == program["id"])
            if connection.execute(count).scalar() >= MOST_CHECKS:
                raise ProgramRefused(f"A program can have up to {MOST_CHECKS:,} comparisons.")
            if given["output"] not in named:
                # The first name replaces the one without a name. After that, each new one has to match as well.
                first = named == [""] and not connection.execute(count).scalar()
                named = [given["output"]] if first else [*named, given["output"]]
                same = PROGRAMS.c.id == program["id"]
                connection.execute(update(PROGRAMS).where(same).values(outputs=json.dumps(named)))
            about = given | {"program": program["id"], "person": person, "at": now()}
            about["report"] = json.dumps(given["report"])
            return connection.execute(insert(CHECKS).values(**about)).inserted_primary_key[0]

    def progress(self, program: dict, needed: int) -> dict:
        found = cycles(program, self.checks(program))
        return {"cycles": found, "row": in_a_row(found), "needed": needed}

    def ask(self, program: dict, person: str, needed: int, note: str):
        if program["state"] != SIDE_BY_SIDE:
            raise ProgramRefused(f"This program is {program['state']}. Both versions have to run side by side first.")
        if not program["python"]:
            raise ProgramRefused("Say what replaces the program first, with change(..., python=...).")
        self._enough(program, needed)
        self._change(
            program, person, f"Asked for approval{_because(note)}", worked=True, state=WAITING, asked_by=person
        )

    def _enough(self, program: dict, needed: int) -> list[Cycle]:
        found = self.progress(program, needed)
        row = found["row"]
        if len(row) >= needed:
            return row
        why = f"{len(row)} of the last cycles in a row match, and {needed} have to."
        if found["cycles"] and (missing := found["cycles"][-1].missing):
            names = ", ".join(one or "the output without a name" for one in missing)
            why += f" The last one has no comparison for {names}."
        raise ProgramRefused(why)

    def who_worked_on_it(self, program: dict) -> frozenset[str]:
        """Its owner, and everyone who changed it, compared its results or asked. Scanning isn't work on it."""
        mine = LOG.c.program == program["id"], LOG.c.worked
        with self.engine.connect() as connection:
            people = {row[0] for row in connection.execute(select(LOG.c.person).where(*mine).distinct())}
        return frozenset({program["owner"], *people, *(one["person"] for one in self.checks(program))}) - {""}

    def approve(self, program: dict, person: str, needed: int, note: str):
        if program["state"] != WAITING:
            raise ProgramRefused("Nobody has asked for approval of this program.")
        row = self._enough(program, needed)  # one that failed may have come in since
        if person in self.who_worked_on_it(program):
            raise ProgramRefused("Someone else has to approve it, who isn't its owner and hasn't worked on it.")
        evidence = [one for cycle in row for one in cycle.checks]
        what = f"Approved the switch, based on {', '.join(cycle.name for cycle in row)}{_because(note)}"
        about = {"approved_by": person, "approved_at": now(), "evidence": json.dumps(evidence)}
        self._change(program, person, what, state=SWITCHED, **about)

    def refuse(self, program: dict, person: str, why: str):
        if program["state"] != WAITING:
            raise ProgramRefused("Nobody has asked for approval of this program.")
        self._change(program, person, f"Didn't approve the switch{_because(why)}", state=SIDE_BY_SIDE, asked_by="")

    def go_back(self, program: dict, person: str, why: str):
        """The SAS version is in charge again. Old comparisons don't count any more, because something was wrong."""
        if program["state"] in BY_HAND:
            raise ProgramRefused(f"This program is {program['state']}, so there is nothing to go back from.")
        about = {"approved_by": "", "approved_at": None, "evidence": "[]", "asked_by": "", "kept": ""}
        dropped = program["state"] == DROPPED
        to = {"state": NOT_STARTED, "since": None} if dropped else {"state": SIDE_BY_SIDE, "since": now()}
        what = f"Went back to {to['state']}, from {program['state']}{_because(why)}"
        self._change(program, person, what, **about, **to)

    def retire(self, program: dict, person: str, kept: str):
        if program["state"] != SWITCHED:
            raise ProgramRefused(f"This program is {program['state']}. Someone has to approve the switch first.")
        self._change(program, person, f"Retired the SAS version. Kept: {kept}", state=RETIRED, kept=kept)

    def drop(self, program: dict, person: str, why: str):
        if program["state"] in (SWITCHED, RETIRED, DROPPED):
            raise ProgramRefused(f"This program is {program['state']}.")
        self._change(program, person, f"Not needed any more{_because(why)}", state=DROPPED, since=None, asked_by="")


def _because(note: str) -> str:
    return f": {note}" if note else ""
