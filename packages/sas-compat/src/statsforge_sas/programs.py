"""Follow each SAS program of your team until it is retired.

>>> from statsforge_sas import compare, programs
>>> programs.add("scan.csv")                      # from `statsforge scan ... --report scan.csv`
>>> programs.change("monthly.sas", owner="ana", python="team/monthly.ipynb", state="side by side")
>>> programs.add_check("monthly.sas", compare(totals, "totals.sas7bdat", key="REGION"), cycle="2026-12")
>>> programs.ask("monthly.sas")
"""

import csv
import json
import os
from dataclasses import dataclass
from datetime import datetime

from .compare import Comparison
from .jobs import _ask, scheduled_time

AT_ONCE = 1_000


@dataclass(frozen=True)
class Program:
    """One SAS program, as it is now."""

    about: dict

    def __getattr__(self, name):
        try:
            return self.__dict__["about"][name]
        except KeyError:
            raise AttributeError(name) from None

    @property
    def checks(self):
        """Every comparison with SAS, as a table."""
        import pandas as pd

        columns = ["id", "cycle", "output", "matches", "compared", "different", "person", "job", "at"]
        rows = self.about.get("checks", [])
        return pd.DataFrame([{name: one[name] for name in columns} for one in rows], columns=columns)

    @property
    def log(self):
        """Who did what."""
        import pandas as pd

        rows = self.about.get("log", [])
        return pd.DataFrame([{name: one[name] for name in ("at", "person", "what")} for one in rows])

    def __repr__(self):
        lines = [f"{self.name}: {self.state}"]
        lines.append(f"Owner: {self.owner or 'nobody yet'}. Replaced by: {self.python or 'nothing yet'}")
        if self.state in ("side by side", "waiting for approval"):
            lines.append(f"Matching cycles in a row: {self.matching} of {self.needed}")
        return "\n".join([*lines, self.address])


def add(what: str | os.PathLike, *, effort: str = "") -> str:
    """Add programs to your team's list.

    what: the scanner's report, if its name ends in .csv, or the name of one program. Adding a report again brings
        the scanner's part up to date and leaves everything else as it is.
    """
    if str(what).lower().endswith(".csv"):
        with open(what, encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        if not rows or not {"program", "lines", "effort", "why", "procs"} <= set(rows[0]):
            raise ValueError(
                "That isn't a report of the scanner. Make one with: statsforge scan folder --report scan.csv"
            )
        found = [
            {
                "name": row["program"].removeprefix("'"),  # the scanner's way to keep a name from being a formula
                "lines": int(row["lines"]),
                **{name: row[name] for name in ("effort", "why", "procs")},
            }
            for row in rows
        ]
    else:
        found = [{"name": str(what), "effort": effort}]
    total = {"new": 0, "changed": 0, "same": 0}
    for start in range(0, len(found), AT_ONCE):
        answer = _ask("POST", "programs", json={"programs": found[start : start + AT_ONCE]}).json()
        total = {name: total[name] + answer[name] for name in total}
    return f"{total['new']:,} new, {total['changed']:,} changed, {total['same']:,} as before"


def all_programs(state: str = ""):
    """Your team's list, as a table. ``to_csv`` saves it."""
    import pandas as pd

    columns = ["name", "state", "owner", "effort", "lines", "matching", "needed", "python", "approved_by", "updated"]
    rows = [one for one in _ask("GET", "programs").json()["programs"] if not state or one["state"] == state]
    found = pd.DataFrame([{name: one[name] for name in columns} for one in rows], columns=columns)
    return found.assign(updated=pd.to_datetime(found["updated"]))


def look(name: str) -> Program:
    """One program, with its ``checks`` and its ``log``."""
    return Program(_ask("GET", "programs/look", params={"name": name}).json())


def change(name: str, *, owner=None, state=None, python=None, outputs=None) -> Program:
    """Say who converts a program, what replaces it, and how far it is.

    state: "not started", "converting" or "side by side". The later ones have functions of their own.
    python: the notebook or program that replaces it, such as "team/monthly.ipynb".
    outputs: the names of the tables that have to match in each cycle. New names are added by ``add_check``.
    """
    given = {"owner": owner, "state": state, "python": python, "outputs": outputs}
    return _step("change", name, **{one: value for one, value in given.items() if value is not None})


def add_check(name: str, result: Comparison, *, cycle: str = "", output: str = "") -> Program:
    """Keep a comparison as evidence. It holds no data, only names, counts and fingerprints.

    cycle: which time this is, such as "2026-12". In a job, it's the day that the run was due, and otherwise today.
        Doing one again replaces what counts for that cycle, and both stay in the list.
    output: a name for this table, if the program makes several. All of them have to match.
    """
    if not isinstance(result, Comparison):
        raise TypeError("Give the result of compare(...).")
    if os.environ.get("STATSFORGE_REPEAT"):
        return look(name)  # the first run's comparison is the one that counts
    cycle = cycle or f"{scheduled_time() or datetime.now().astimezone():%Y-%m-%d}"
    compared, different = (int(result.columns[column].sum()) for column in ("compared", "different"))
    report = json.loads(json.dumps(result._blocks(values=False), default=str))
    about = {"matches": bool(result.matches), "compared": compared, "different": different, "report": report}
    return _step("check", name, cycle=cycle, output=output, **about)


def ask(name: str, note: str = "") -> Program:
    """Ask for approval to switch to the Python version. Enough cycles in a row have to match."""
    return _step("ask", name, note=note)


def approve(name: str, note: str = "") -> Program:
    """Approve the switch. That has to be someone who hasn't worked on the program."""
    return _step("approve", name, note=note)


def refuse(name: str, why: str) -> Program:
    """Don't approve the switch. The program goes on side by side."""
    return _step("refuse", name, note=why)


def go_back(name: str, why: str) -> Program:
    """Put the SAS version in charge again. The cycles are counted from the beginning."""
    return _step("back", name, note=why)


def retire(name: str, kept: str) -> Program:
    """The SAS version is turned off. ``kept`` says where its code, logs and data files are."""
    return _step("retire", name, note=kept)


def drop(name: str, why: str) -> Program:
    """Nobody needs this program any more, so it isn't converted."""
    return _step("drop", name, note=why)


def _step(step: str, name: str, **about) -> Program:
    return Program(_ask("POST", f"programs/{step}", json={"name": name, **about}).json())
