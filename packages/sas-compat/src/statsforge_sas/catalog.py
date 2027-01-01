"""Find tables by what is in them, and write down what they mean.

>>> from statsforge_sas import catalog
>>> catalog.search("customer region")
>>> catalog.look("warehouse.alerts")
>>> catalog.describe("warehouse.alerts", "Fraud alerts, one row each", owner="Fraud Analytics", sensitivity="Internal")
>>> catalog.describe("warehouse.alerts", columns={"amount": "In US dollars"})
"""

import csv
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

import pyarrow.parquet as pq

from .database import DatabaseLibrary, DataError
from .files import read_sas_file
from .jobs import JobError, _ask
from .library import Library, lib, libraries

SECONDS = 45  # for reading SAS files that nobody has looked at yet. The next search goes on from there.
KNOWN = Path.home() / ".cache" / "statsforge" / "catalog.json"
WRITTEN = ("description", "owner", "sensitivity")
HEAD = ("library", "table", "column", "description", "owner", "sensitivity")
RISKY = ("=", "+", "-", "@", "\t", "\r")  # a spreadsheet would take text that starts with these as a formula


# --- What there is ----------------------------------------------------------------------


def index() -> dict:
    """Every table that this session may use, with its columns and what the team wrote about them."""
    tables, notes, complete, words = [], [], True, []
    until, known = time.monotonic() + SECONDS, _Known()
    for name in libraries():
        try:
            source = lib(name)
            if isinstance(source, DatabaseLibrary):
                found = source.catalog()
                complete = complete and found["complete"]
                rows = found["tables"]
            else:
                rows, whole = _files(source, known, until)
                complete = complete and whole
            tables += [_entry(name, one) for one in rows]
        except (DataError, KeyError, OSError, ValueError, NotImplementedError) as error:
            reason = error.args[0] if isinstance(error, KeyError) and error.args else error
            notes.append(f"{name} can't be searched now: {reason}")
    known.save()
    try:
        words = _ask("GET", "catalog").json()["sensitivity"]
    except JobError:
        pass
    if not complete:
        notes.append("There are too many tables to read at once. Search again to include more.")
    return {"tables": tables, "notes": notes, "complete": complete, "sensitivity": words}


def _entry(library: str, one: dict) -> dict:
    """The same for every kind of library. What the team wrote comes before the label from SAS or the database."""
    columns = [
        {
            "name": column["name"],
            "type": column.get("type") or "",
            "description": column.get("description") or column.get("label") or "",
            "sensitivity": column.get("sensitivity") or "",
        }
        for column in one["columns"]
    ]
    about = {"library": library, "table": one["table"], "columns": columns, "limits": list(one.get("limits") or ())}
    about["description"] = one.get("description") or one.get("label") or ""
    return about | {name: one.get(name) or "" for name in ("owner", "sensitivity")}


class _Known:
    """The columns of SAS files, by size and date, because reading thousands of them takes a while."""

    def __init__(self):
        try:
            self.files = json.loads(KNOWN.read_text(encoding="utf-8"))
        except OSError, ValueError:
            self.files = {}
        self.changed = False

    def get(self, file: Path, until: float) -> dict | None:
        """None if there is no time left to read it."""
        about = file.stat()
        now = [about.st_size, about.st_mtime_ns]
        if (before := self.files.get(str(file))) and before["file"] == now:
            return before
        if time.monotonic() > until:
            return None
        self.files[str(file)] = found = {"file": now, **_describe(file)}
        self.changed = True
        return found

    def save(self):
        if self.changed:
            try:
                KNOWN.parent.mkdir(parents=True, exist_ok=True)
                new = KNOWN.with_suffix(f".{os.getpid()}")
                new.write_text(json.dumps(self.files), encoding="utf-8")
                new.replace(KNOWN)
            except OSError:  # it only makes the next search faster
                pass


def _describe(file: Path) -> dict:
    try:
        if file.suffix.lower() == ".parquet":
            return {"label": "", "columns": [{"name": one.name, "type": str(one.type)} for one in pq.read_schema(file)]}
        found = read_sas_file(file, names_only=True)
    except DataError, OSError, ValueError:
        return {"label": "", "columns": []}  # damaged, for example. Whoever opens it is told why.
    columns = [
        {"name": str(name), "type": found.formats.get(name) or "", "label": label or ""}
        for name, label in found.labels.items()
    ]
    return {"label": found.label, "columns": columns}


def _files(library: Library, known: _Known, until: float) -> tuple[list[dict], bool]:
    written = {}
    try:
        for one in _ask("GET", "catalog", params={"library": library.name}).json()["entries"]:
            written[one["table"], one["column"]] = {name: one[name] for name in WRITTEN}
    except JobError:
        pass  # the files are still there to be found
    found, whole = [], True
    for table, file in library._files().items():
        about = known.get(file, until)
        if about is None:
            whole = False
            continue
        columns = [one | written.get((table, one["name"].lower()), {}) for one in about["columns"]]
        found.append({"table": table, "label": about["label"], "columns": columns} | written.get((table, ""), {}))
    return found, whole


# --- Searching --------------------------------------------------------------------------


def find(tables: list[dict], words: str) -> list[dict]:
    """The tables where every word is somewhere, the best first. ``matches`` lists the columns that have one."""
    wanted = words.lower().split()
    found = []
    for one in tables:
        name = f"{one['library']}.{one['table']}".lower()
        about = f"{one['description']} {one['owner']} {one['sensitivity']}".lower()
        columns = [
            (column["name"], f"{column['name']} {column['description']} {column['sensitivity']}".lower())
            for column in one["columns"]
        ]
        score, matches = 0, []
        for word in wanted:
            inside = [column for column, text in columns if word in text]
            if word in name:
                score += 100 if word in (one["table"].lower(), name) else 50
            elif word in about:
                score += 20
            elif inside:
                score += 10 if word in map(str.lower, inside) else 5
            else:
                break
            matches += [column for column in inside if column not in matches]
        else:
            found.append((-score, name, one | {"matches": matches[:20]}))
    return [one for _, _, one in sorted(found, key=lambda item: item[:2])]


def search(words: str = ""):
    """Tables where every word is in a name, a description, an owner, a sensitivity or a column. As a table."""
    import pandas as pd

    known = index()
    _tell(known["notes"])
    rows = [
        {
            "table": f"{one['library']}.{one['table']}",
            "description": one["description"],
            "owner": one["owner"],
            "sensitivity": one["sensitivity"],
            "columns that match": ", ".join(one["matches"]),
        }
        for one in find(known["tables"], words)
    ]
    return pd.DataFrame(rows, columns=["table", "description", "owner", "sensitivity", "columns that match"])


def _tell(notes: list[str]):
    import warnings

    for note in notes:
        warnings.warn(note, stacklevel=3)


@dataclass(frozen=True)
class Entry:
    """One table. ``columns`` is a table of its columns."""

    table: str
    description: str
    owner: str
    sensitivity: str
    about: list
    limited: bool

    @property
    def columns(self):
        import pandas as pd

        return pd.DataFrame(self.about, columns=["name", "type", "description", "sensitivity"])

    def __repr__(self):
        lines = [f"{self.table}: {self.description or 'not described yet'}"]
        said = ("Owner", self.owner), ("Sensitivity", self.sensitivity)
        lines += [f"{title}: {text}" for title, text in said if text]
        if self.limited:
            lines.append("You see only a part of it, because of a data rule.")
        width = max((len(one["name"]) for one in self.about), default=0)
        lines += [f"  {one['name']:{width}}  {one['description'] or one['type']}".rstrip() for one in self.about[:40]]
        if len(self.about) > 40:
            lines.append(f"  and {len(self.about) - 40} more. See .columns")
        return "\n".join(lines)


def look(name: str) -> Entry:
    """What is known about one table, such as ``look("warehouse.alerts")``."""
    one = _one(name)
    about = {field: one[field] for field in WRITTEN}
    return Entry(f"{one['library']}.{one['table']}", **about, about=one["columns"], limited=bool(one["limits"]))


def _one(name: str, tables: list[dict] | None = None) -> dict:
    library, _, table = name.partition(".")
    if tables is None:
        known = index()
        tables = known["tables"]
    for one in tables:
        if (one["library"], one["table"].lower()) == (library, table.lower()):
            return one
    raise KeyError(f"There is no table called {name!r} that you can use. Write it as library.table, and see search().")


# --- Describing -------------------------------------------------------------------------


def describe(name: str, description=None, *, owner=None, sensitivity=None, columns: dict | None = None):
    """Write down what a table means, for everyone on the team. An empty text removes what was there.

    columns: a description for some columns, or a dictionary with ``description`` and ``sensitivity``.
    """
    one = _one(name)
    place = {"library": one["library"], "table": one["table"]}
    given = {"description": description, "owner": owner, "sensitivity": sensitivity}
    entries = [{**place, **{key: value for key, value in given.items() if value is not None}}]
    names = {column["name"].lower(): column["name"] for column in one["columns"]}
    for column, about in (columns or {}).items():
        if column.lower() not in names:
            raise KeyError(f"{name} has no column called {column!r}.")
        about = {"description": about} if isinstance(about, str) else about
        entries.append({**place, "column": names[column.lower()], **about})
    write([entry for entry in entries if len(entry) > 2])


def write(entries: list[dict]) -> int:
    """Send descriptions to the hub. Returns how many of them were new or different."""
    return sum(
        _ask("POST", "catalog", json={"entries": entries[start : start + 2000]}).json()["changed"]
        for start in range(0, len(entries), 2000)
    )


def save(file: str | os.PathLike, library: str = "") -> Path:
    """Save everything as a CSV file, with a line for each table and column. Fill it in, then ``load`` it."""
    known = index()
    _tell(known["notes"])
    with open(file, "w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(HEAD)
        for one in known["tables"]:
            if library and one["library"] != library:
                continue
            place = one["library"], one["table"]
            rows = [(*place, "", one["description"], one["owner"], one["sensitivity"])]
            rows += [(*place, each["name"], each["description"], "", each["sensitivity"]) for each in one["columns"]]
            writer.writerows([f"'{text}" if text.startswith(RISKY) else text for text in row] for row in rows)
    return Path(file)


def load(file: str | os.PathLike) -> str:
    """Take descriptions from a CSV file with the columns that ``save`` writes, such as one from another catalog."""
    with open(file, encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    if not rows or not {"library", "table"} <= set(rows[0]):
        raise ValueError(f"The file needs a first line with these names: {', '.join(HEAD)}")
    known = index()
    there = {}
    for one in known["tables"]:
        place = one["library"], one["table"].lower()
        there[*place, ""] = {name: one[name] for name in WRITTEN}
        for each in one["columns"]:
            there[*place, each["name"].lower()] = {name: each[name] for name in ("description", "sensitivity")}
    entries, unknown = [], []
    for row in rows:
        text = {name: _plain(row.get(name)) for name in HEAD}
        key = text["library"], text["table"].lower(), text["column"].lower()
        if key not in there:
            unknown.append(".".join(filter(None, (text["library"], text["table"], text["column"]))))
            continue
        # Only what differs, so that a label from SAS isn't kept as if someone had written it.
        new = {name: text[name] for name in there[key] if name in row and text[name] != there[key][name]}
        if new:
            entries.append({name: text[name] for name in ("library", "table", "column")} | new)
    changed = write(entries) if entries else 0
    said = f"{changed:,} changed"
    if unknown:
        said += f". {len(unknown):,} aren't in your libraries, such as {', '.join(unknown[:3])}"
    return said


def _plain(text: str | None) -> str:
    text = (text or "").strip()
    return text[1:] if text.startswith("'") and text[1:].startswith(RISKY) else text
