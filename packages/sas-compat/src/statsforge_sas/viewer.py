"""What the data viewer in JupyterLab shows: the first rows of a table, with labels and filters. See also tasks.py.

Each request runs in a process of its own. A damaged file or a slow search then can't take JupyterLab down with it,
and closing the table stops the work. Database tables come through the data gateway, as they do in a notebook, so the
same rules and the same audit log apply.
"""

import json
import sys
import time
import warnings
from datetime import date, datetime
from datetime import time as clock

import numpy as np
import pandas as pd

from .database import DatabaseLibrary, DatabaseTable, DataError
from .library import lib

MOST_ROWS = 5_000
MOST_CELLS = 200_000  # a browser gets slow after that
MOST_TEXT = 500  # characters in a cell
SEARCH_SECONDS = 30
CHOICES = {
    "=": "is",
    "!=": "is not",
    "<": "less than",
    "<=": "at most",
    ">": "greater than",
    ">=": "at least",
    "contains": "contains",
    "missing": "is missing",
    "present": "is not missing",
}


def tables(library: str) -> list[str]:
    return list(lib(library))


def rows(library: str, table: str, where: list | None = None, limit: int = 500) -> dict:
    """The first rows that match every filter. A filter is a column, one of ``CHOICES`` and a value."""
    where = [_filter(one) for one in where or []]
    limit = max(1, min(int(limit), MOST_ROWS))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        source = lib(library)
        found = (_from_gateway if isinstance(source, DatabaseLibrary) else _from_file)(source[table], where, limit)
    columns, frame = found.pop("columns"), found.pop("frame")
    limit = max(1, min(limit, MOST_CELLS // max(1, len(columns))))
    found["more"] = found["more"] or len(frame) > limit
    frame = frame.head(limit)
    notes = list(dict.fromkeys(str(one.message) for one in caught if _ours(one)))
    return {
        **found,
        "columns": columns,
        "rows": list(map(list, zip(*(_shown(frame[name]) for name in frame.columns), strict=True))),
        "notes": notes,
        "most": min(MOST_ROWS, MOST_CELLS // max(1, len(columns))),
        "code": python(library, table, where, columns, isinstance(source, DatabaseLibrary)),
    }


def columns(table, where: list) -> list[dict]:
    """What the viewer knows about each column: its name, label, format and the kind of value it holds."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # the read that follows says the same
        if isinstance(table, DatabaseTable):
            return _database_columns(table)
        return _from_file(table, where, 500)["columns"]


def _ours(warning) -> bool:
    """Something for the person, not for whoever writes the code."""
    return issubclass(warning.category, UserWarning)


def _filter(one) -> tuple[str, str, str]:
    if not isinstance(one, list | tuple) or len(one) != 3 or one[1] not in CHOICES:
        raise DataError("Each filter is a column, a choice and a value.")
    column, choice, value = one
    if choice in ("missing", "present"):
        return str(column), choice, ""
    if value is None or not str(value).strip():
        raise DataError(f"Give a value for {column}, or choose “is missing”.")
    return str(column), choice, str(value).strip()


# --- Where the rows come from -----------------------------------------------------------------


def _database_columns(table) -> list[dict]:
    return [
        {"name": one["name"], "label": one["label"] or "", "format": "", "kind": _database_kind(one["type"])}
        for one in table.columns
    ]


def _from_gateway(table, where, limit) -> dict:
    columns = _database_columns(table)
    frame = table.read(where=_asked(where, {one["name"]: one["kind"] for one in columns}), limit=limit + 1)
    return {"frame": frame, "columns": columns, "more": len(frame) > limit, "total": None, "searched": None}


def _asked(where, kinds) -> list[tuple]:
    """The filters as the gateway takes them."""
    asked = []
    for name, choice, value in where:
        if name not in kinds:
            raise DataError(f"There is no column {name!r}.")
        if choice in ("missing", "present"):
            asked.append((name, "=" if choice == "missing" else "!=", None))
        elif choice == "contains":
            if kinds[name] != "text":
                raise DataError(f"{name} isn't text, so it can't be searched for part of a value.")
            plain = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            asked.append((name, "like", f"%{plain}%"))
        else:
            made = _value(name, kinds[name], value)
            asked.append((name, choice, made if isinstance(made, bool | int | float | str) else made.isoformat()))
    return asked


def _database_kind(kind: str) -> str:
    """The kind of value in a column, from the name of its type in the database or in a Parquet file."""
    if kind.startswith(("int", "uint", "float", "double", "halffloat", "numeric", "decimal")):
        return "number"
    if kind.startswith("bool"):
        return "yes or no"
    if kind.startswith("timestamp"):
        return "date and time"
    return "date" if kind.startswith("date") else "text"


def _from_file(table, where, limit) -> dict:
    labels, formats, total = table.labels, table.formats, table.rows
    found, count, searched, ends = [], 0, 0, time.monotonic() + SEARCH_SECONDS
    finished = True
    kinds: dict[str, str] = {}
    for piece in table.pieces(limit + 1):
        for name in piece:
            if kinds.get(name, "empty") == "empty":
                kinds[name] = _kind(piece[name], empty=True)
        searched += len(piece)
        keep = np.ones(len(piece), bool)
        for name, choice, value in where:
            if name not in piece:
                raise DataError(f"There is no column {name!r}.")
            keep &= _matches(piece[name], name, choice, value)
        piece = piece[keep]
        found.append(piece)
        count += len(piece)
        if count > limit:
            break
        if time.monotonic() > ends:
            finished = total is not None and searched >= total
            break
    frame = pd.concat(found, ignore_index=True) if len(found) > 1 else found[0]
    kinds = {name: "text" if kind == "empty" else kind for name, kind in kinds.items()}
    columns = [
        {
            "name": name,
            "label": labels.get(name) or "",
            "format": formats.get(name, ""),
            "kind": kinds[name],
        }
        for name in frame
    ]
    return {
        "frame": frame,
        "columns": columns,
        "more": count > limit or not finished,
        "total": total if not where else None,
        "searched": None if finished else searched,  # it ran out of time after this many rows
    }


# --- Values -----------------------------------------------------------------------------------


def _kind(values: pd.Series, empty: bool = False) -> str:
    kind = values.dtype
    if isinstance(kind, pd.CategoricalDtype):
        return "text"
    if pd.api.types.is_bool_dtype(kind):
        return "yes or no"
    if pd.api.types.is_numeric_dtype(kind):
        return "number"
    if pd.api.types.is_datetime64_any_dtype(kind):
        return "date and time"
    if pd.api.types.is_timedelta64_dtype(kind):
        return "length of time"
    first = next(iter(values.dropna()), None)
    if first is None:
        return "empty" if empty else "text"
    if isinstance(first, datetime):
        return "date and time"
    if isinstance(first, date):
        return "date"
    return "time" if isinstance(first, clock) else "text"


def _value(name: str, kind: str, value: str):
    """What someone typed, as the kind of value that the column holds."""
    try:
        if kind == "number":
            number = float(value.replace(",", "").lstrip("$"))
            if not np.isfinite(number):
                raise ValueError
            return int(number) if number.is_integer() and abs(number) < 2**53 else number
        if kind == "date":
            return date.fromisoformat(value)
        if kind == "date and time":
            return datetime.fromisoformat(value)
        if kind == "time":
            return clock.fromisoformat(value)
        if kind == "length of time":
            return pd.Timedelta(value).to_pytimedelta()
        if kind == "yes or no":
            return {"yes": True, "true": True, "1": True, "no": False, "false": False, "0": False}[value.lower()]
    except ValueError, KeyError:
        looks = {
            "number": "a number, such as 1000 or 0.5",
            "date": "a date, such as 2026-01-31",
            "date and time": "a date and time, such as 2026-01-31 14:30",
            "time": "a time, such as 14:30",
            "length of time": "a length of time, such as 30:15:00",
            "yes or no": "yes or no",
        }
        raise DataError(f"{name} needs {looks[kind]}, not {value!r}.") from None
    return value


def _matches(values: pd.Series, name: str, choice: str, value: str) -> np.ndarray:
    blank = values.isna().to_numpy(bool)
    kind = _kind(values)
    if kind == "text":
        blank = blank | (values.astype(object) == "").to_numpy(bool)  # SAS has no text that is empty but not missing
    if choice in ("missing", "present"):
        return blank if choice == "missing" else ~blank
    present = values[~blank]
    found = np.zeros(len(values), bool)
    if present.empty:
        return found
    if choice == "contains":
        if kind != "text":
            raise DataError(f"{name} isn't text, so it can't be searched for part of a value.")
        found[~blank] = [value in str(one) for one in present]
        return found
    wanted = _value(name, kind, value)
    if kind == "date and time" and present.dt.tz is not None and wanted.tzinfo is None:
        wanted = pd.Timestamp(wanted, tz="UTC")
    if isinstance(present.dtype, pd.CategoricalDtype):
        present = present.astype(object)
    compare = {"=": "eq", "!=": "ne", "<": "lt", "<=": "le", ">": "gt", ">=": "ge"}[choice]
    found[~blank] = getattr(present, compare)(wanted).to_numpy(bool)
    return found


def _shown(values: pd.Series) -> list[str | None]:
    blank = values.isna().to_numpy(bool)
    return [None if gone else _text(value) for value, gone in zip(values, blank, strict=True)]


def _text(value) -> str:
    if isinstance(value, bool | np.bool_):
        return "yes" if value else "no"
    if isinstance(value, float | np.floating):
        value = float(value)
        return str(int(value)) if value.is_integer() and abs(value) < 2**53 else f"{value:.15g}"
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="auto")
    text = str(value)
    return text if len(text) <= MOST_TEXT else f"{text[:MOST_TEXT]}…"


# --- Python -----------------------------------------------------------------------------------


def python(library: str, table: str, where, columns, gateway: bool, only: list[str] | None = None) -> str:
    """The code that gives the same rows in a notebook, all of them. ``only`` names the columns that are needed."""
    kinds = {column["name"]: column["kind"] for column in columns}
    start = f"from statsforge_sas import lib\n\ntable = lib({library!r})[{table!r}].read("
    if gateway:
        asked = _asked(where, kinds)
        parts = [f"columns={only!r}"] * bool(only) + [f"where={asked!r}"] * bool(asked)
        return f"{start}{', '.join(parts)})\n"
    if only:
        start += f"columns={list(dict.fromkeys([*only, *(name for name, _, _ in where)]))!r}"
    compared = [kinds[name] for name, choice, _ in where if choice not in ("missing", "present")]
    lines = [f"{start})"]
    for name, choice, value in where:
        column, kind = f"table[{name!r}]", kinds[name]
        if kind == "text":  # empty text is missing, as in SAS
            column = f"{column}.astype(object).fillna('')"
            test = {
                "missing": f"{column} == ''",
                "present": f"{column} != ''",
                "contains": f"{column}.str.contains({value!r}, regex=False)",
                "=": f"{column} == {value!r}",
                "!=": f"~{column}.isin(['', {value!r}])",
            }.get(choice, f"({column} {choice} {value!r}) & ({column} != '')")
        elif choice in ("missing", "present"):
            test = f"{column}.{'isna' if choice == 'missing' else 'notna'}()"
        else:
            made, choice = _value(name, kind, value), "==" if choice == "=" else choice
            if kind in ("date", "date and time"):
                test = f"pd.to_datetime({column}) {choice} {made.isoformat()!r}"
            elif kind == "time":
                test = f"{column}.astype(str) {choice} {made.isoformat()!r}"
            elif kind == "length of time":
                test = f"{column} {choice} {value!r}"
            else:
                test = f"{column} {choice} {made!r}"
            if choice == "!=" or kind == "time":  # a missing time may turn into the word None
                test = f"({test}) & {column}.notna()"
        lines.append(f"table = table[{test}]")
    if "date" in compared or "date and time" in compared:
        lines[0] = lines[0].replace("from statsforge_sas", "import pandas as pd\nfrom statsforge_sas", 1)
    return "\n".join(lines) + "\n"


def main():
    """Read one request from standard input and answer it."""
    try:
        asked = json.load(sys.stdin)
        if "task" in asked:
            from . import tasks

            answer = tasks.run(**asked)
        elif asked.pop("columns", False):
            from . import tasks

            answer = {"columns": tasks.columns(**asked)}
        elif asked.get("index"):
            from . import catalog

            answer = catalog.index()
        else:
            answer = {"tables": tables(**asked)} if "table" not in asked else rows(**asked)
    except (DataError, KeyError, ValueError, OSError, ImportError) as error:
        message = str(error.args[0]) if isinstance(error, KeyError) and error.args else str(error)
        answer = {"message": message}
    json.dump(answer, sys.stdout)


if __name__ == "__main__":
    main()
