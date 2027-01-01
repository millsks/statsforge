"""What a SAS DATA step does, for whole pandas tables. Each function keeps SAS's rules where pandas has others.

>>> from statsforge_sas import datastep as ds
>>> both = ds.merge(customers, transactions, by="customer_id", flags=["in_customers", "in_transactions"])
>>> edge = ds.first_last(both, by="customer_id")
>>> both["balance"] = ds.running(both["amount"], "sum", reset=edge["first.customer_id"])

Missing numbers and blank text sort first, count as less than any value, and are equal to each other, as in SAS.
Trailing spaces don't count when text is compared. Column names ignore case.
"""

import re
import warnings

import numpy as np
import pandas as pd
import pyarrow as pa

from .compare import _plain_values
from .large import DiskTable

BIG = 2**53  # floating point can't hold every whole number beyond this, and neither can SAS
EPOCH = np.datetime64("1960-01-01", "us")
MONTHS = {"month": 1, "qtr": 3, "quarter": 3, "semiyear": 6, "year": 12}


class SasNote(UserWarning):
    """Something SAS allows, or only mentions in its log, that is often a mistake."""


# --- Order and groups --------------------------------------------------------


def sort(table: pd.DataFrame, by, descending=(), nodupkey: bool = False) -> pd.DataFrame:
    """PROC SORT. Rows that tie keep their order.

    descending: the ``by`` columns to sort from high to low.
    nodupkey: keep only the first row for each set of ``by`` values.

    A table that is on disk comes back as a new one on disk, and never has to fit in memory.
    """
    names = _find(table, by)
    down = set(_find(table, descending)) if len(descending) else set()
    if extra := down - set(names):
        raise ValueError(f"descending names columns that aren't in by: {', '.join(map(str, extra))}")
    if isinstance(table, DiskTable):
        return _sort_on_disk(table, names, down, nodupkey)
    ranks = [_ranks([table[name]])[0] for name in names]
    ranks = [-rank if name in down else rank for name, rank in zip(names, ranks, strict=True)]
    order = np.lexsort(ranks[::-1])
    result = table.iloc[order].reset_index(drop=True)
    if nodupkey and len(result):
        ranks = [rank[order] for rank in ranks]
        result = result[_starts(ranks)].reset_index(drop=True)
    return result


def _sort_on_disk(table: DiskTable, names, down, nodupkey: bool) -> DiskTable:
    """The same order, worked out by DuckDB. It compares text byte by byte, which for UTF-8 is by character."""
    keys = []
    for name in names:
        kind, column = table.schema.field(name).type, '"' + name.replace('"', '""') + '"'
        if pa.types.is_timestamp(kind) and kind.tz:
            raise TypeError(f"{name!r} in the given table has a time zone. Remove it first, because SAS has none.")
        if pa.types.is_floating(kind):  # DuckDB has NaN after every number
            column = f"CASE WHEN NOT isnan({column}) THEN {column} END"
        elif pa.types.is_string(kind) or pa.types.is_large_string(kind):
            column = f"nullif(rtrim({column}, ' '), '')"
        keys.append((column, "DESC NULLS LAST" if name in down else "ASC NULLS FIRST"))
    place = "file_row_number"  # rows that tie keep their order
    while place in map(str.lower, table.columns):
        raise ValueError(f"Rename the column {place} first.")
    order = ", ".join([*(f"{key} {way}" for key, way in keys), place])
    given = f"read_parquet('{str(table.path).replace(chr(39), chr(39) * 2)}', file_row_number = true)"
    only = ""
    if nodupkey:
        only = f"QUALIFY row_number() OVER (PARTITION BY {', '.join(key for key, _ in keys)} ORDER BY {place}) = 1"
    from . import large

    found = large.sql(f"SELECT * EXCLUDE ({place}) FROM {given} {only} ORDER BY {order}")  # noqa: S608
    found.name, found.labels, found.formats = table.name, table.labels, table.formats
    return found


def first_last(table: pd.DataFrame, by, notsorted: bool = False) -> pd.DataFrame:
    """FIRST. and LAST. for each ``by`` column, as True or False.

    A column also starts a new group whenever a column before it in ``by`` does. The rows have to be sorted by these
    columns. Use ``notsorted=True`` if equal rows are only next to each other, like the NOTSORTED option.
    """
    names = _find(table, by)
    ranks = [_ranks([table[name]])[0] for name in names]
    if not notsorted and len(table) > 1 and (np.diff(_combine([[rank] for rank in ranks])[0]) < 0).any():
        raise ValueError(f"The rows aren't sorted by {', '.join(map(str, names))}. Use sort() first.")
    result = {}
    for count, name in enumerate(names, start=1):
        starts = _starts(ranks[:count])
        result[f"first.{name}"] = starts
        result[f"last.{name}"] = np.append(starts[1:], True) if len(starts) else starts
    return pd.DataFrame(result, index=table.index)


def merge(*tables: pd.DataFrame, by, flags=None) -> pd.DataFrame:
    """MERGE with BY. Sorts the tables itself, and returns the rows in ``by`` order.

    Inside each group, rows are put side by side in order, and the last row of a shorter table is repeated. When
    tables share another column, each row gets the value that was read last, so a table's row counts only on the row
    where it is read. That differs from a join.

    flags: a name for each table, such as ``["in_a", "in_b"]``, for columns that say whether it had the group. These
        are the IN= variables. Use None for tables that don't need one.
    """
    if len(tables) < 2:
        raise ValueError("Give at least two tables.")
    if any(isinstance(table, DiskTable) for table in tables):
        raise TypeError(
            "merge works in memory. Use large.sql with a JOIN for tables on disk. It gives the same rows unless more "
            "than one table repeats a value of by."
        )
    flags = list(flags) if flags is not None else [None] * len(tables)
    if len(flags) != len(tables):
        raise ValueError("Give one flag for each table, or None.")
    keys = [_find(table, by) for table in tables]
    ranks = [
        _ranks([table[key[place]] for table, key in zip(tables, keys, strict=True)]) for place in range(len(keys[0]))
    ]
    groups = _combine(ranks)
    total = max((int(group.max()) + 1 for group in groups if len(group)), default=0)
    orders = [np.argsort(group, kind="stable") for group in groups]
    counts = np.array([np.bincount(group, minlength=total) for group in groups])
    if (repeated := int(((counts > 1).sum(axis=0) > 1).sum())) > 0:
        warnings.warn(
            f"More than one table repeats the same {_list(keys[0])}, in {repeated:,} groups. SAS pairs such rows by "
            "their order, not every row with every other.",
            SasNote,
            stacklevel=2,
        )
    sizes = counts.max(axis=0) if total else np.zeros(0, int)
    group = np.repeat(np.arange(total), sizes)
    row = np.arange(len(group)) - np.repeat(np.cumsum(sizes) - sizes, sizes)
    starts = np.cumsum(counts, axis=1) - counts

    # For each table: which of its rows is held on each row of the result, and when it was read. -1 is never.
    read = [np.minimum(row, counts[place][group] - 1) for place in range(len(tables))]
    held = []
    for place in range(len(tables)):
        found = np.full(len(group), -1)
        there = read[place] >= 0
        found[there] = orders[place][starts[place][group[there]] + read[place][there]]
        held.append(found)

    owners: dict[str, list] = {}
    for place, table in enumerate(tables):
        for name in table.columns:
            owners.setdefault(str(name).lower(), []).append((place, name))
    by_names = {str(name).lower() for name in keys[0]}
    result, shared = {}, []
    for lower, places in owners.items():
        if len(places) > 1 and lower not in by_names:
            shared.append(str(places[0][1]))
        result[places[0][1]] = _latest(tables, places, read, held)
    if shared:
        warnings.warn(
            f"More than one table has {_list(shared)}. Each row gets the value that was read last, as in SAS. Rename "
            "or drop columns if you want to keep both.",
            SasNote,
            stacklevel=2,
        )
    for place, name in enumerate(flags):
        if name is None:
            continue
        if str(name).lower() in owners or list(flags).count(name) > 1:
            raise ValueError(f"The flag {name!r} is already the name of a column.")
        result[name] = held[place] >= 0
    return pd.DataFrame(result)


def _latest(tables, places, read, held) -> pd.Series:
    """The value that is in place after everything on this row was read."""
    pieces = [tables[place][name].reset_index(drop=True) for place, name in places]
    if len(pieces) == 1:
        return _take(pieces[0], held[places[0][0]])
    kinds = {kind for piece in pieces if (kind := _plain_values(piece, "merged")[0]) != "empty"}
    if len(kinds) > 1:
        raise TypeError(f"{places[0][1]!r} holds {' in one table and '.join(sorted(kinds))} in another.")
    chosen, latest, offset = np.full(len(read[0]), -1), np.full(len(read[0]), -1), 0
    for (place, _), piece in zip(places, pieces, strict=True):
        newer = (read[place] >= latest) & (read[place] >= 0)
        chosen[newer], latest[newer] = held[place][newer] + offset, read[place][newer]
        offset += len(piece)
    return _take(_stack(pieces), chosen)


def _stack(pieces) -> pd.Series:
    """One long column. Tables where it is empty don't change its type."""
    pieces = [piece for piece in pieces if len(piece)] or pieces[:1]
    kinds = [piece.dtype for piece in pieces if piece.notna().any()]
    if kinds and all(kind == kinds[0] for kind in kinds):
        return pd.concat(
            [piece if piece.notna().any() else _blank(len(piece), kinds[0]) for piece in pieces], ignore_index=True
        )
    if any(isinstance(piece.dtype, pd.CategoricalDtype) for piece in pieces):
        pieces = [piece.astype(object) for piece in pieces]
    return pd.concat(pieces, ignore_index=True)


def _blank(length, kind) -> pd.Series:
    if pd.api.types.is_integer_dtype(kind) or pd.api.types.is_bool_dtype(kind):
        return pd.Series([np.nan] * length, dtype=float)
    return pd.Series([None] * length, dtype=kind)


def _take(values: pd.Series, places) -> pd.Series:
    """Rows by position, where -1 is missing. Long whole numbers stay exact."""
    if (places < 0).any() and pd.api.types.is_integer_dtype(values.dtype) and len(values):
        if values.dropna().abs().max() > BIG:
            values = values.astype("Int64")
    plain = isinstance(values.dtype, np.dtype) and values.dtype.kind not in "mM"
    held = values.to_numpy() if plain else values.array
    return pd.Series(pd.api.extensions.take(held, places, allow_fill=True))


# --- Values from earlier rows ------------------------------------------------


def running(values, how: str = "sum", reset=None) -> pd.Series:
    """A retained variable that is updated on every row. Missing values change nothing.

    how: ``sum`` for a sum statement such as ``total + amount``, which starts at 0. ``count`` for ``n + 1`` on rows
        that aren't missing. ``min`` and ``max`` for the lowest and highest so far. ``first`` and ``last`` for the
        first and latest value that isn't missing.
    reset: True on rows that start again, such as ``first.region``.
    """
    values = _series(values)
    groups = np.cumsum(_mask(reset, len(values), "reset")) if reset is not None else np.zeros(len(values), int)
    plain = values.reset_index(drop=True)
    if how in ("sum", "count"):
        if how == "count":
            found = _present(plain).astype(int).groupby(groups).cumsum()
        else:
            found = _numbers(plain).fillna(0).groupby(groups).cumsum()
    elif how in ("min", "max"):
        kind, numbers = _plain_values(plain, "running")
        if kind == "text":
            raise TypeError("min and max need numbers or dates.")
        numbers = pd.Series(numbers.astype(float))
        best = getattr(numbers.groupby(groups), f"cum{how}")()
        # Point at the row that holds each best value, so dates stay dates and whole numbers stay whole.
        improved = numbers == best  # never true for a missing value
        found = _take(plain, _carry(improved, groups))
    elif how in ("first", "last"):
        there = _present(plain)
        if how == "first":
            there &= there.astype(int).groupby(groups).cumsum() == 1
        found = _take(plain, _carry(there, groups))
    else:
        raise ValueError("how is sum, count, min, max, first or last.")
    return pd.Series(found.array, index=values.index, name=values.name)


def _carry(changed, groups) -> np.ndarray:
    """The position of the latest changed row in each group, or -1."""
    places = pd.Series(np.where(changed, np.arange(len(changed)), np.nan))
    return places.groupby(groups).ffill().fillna(-1).to_numpy(int)


def lag(values, n: int = 1, when=None) -> pd.Series:
    """LAG. It gives the value from the last time LAG ran, which isn't always the row before.

    when: True on the rows where the SAS program runs LAG, if it is inside an IF. Other rows get a missing value, and
        their own values are never remembered. LAG doesn't start again for a new group, so clear that yourself:
        ``lag(x).mask(edge["first.id"])``.
    """
    values = _series(values)
    if not isinstance(n, int) or n < 1:
        raise ValueError("n has to be 1 or more.")
    runs = np.flatnonzero(_mask(when, len(values), "when")) if when is not None else np.arange(len(values))
    places = np.full(len(values), -1)
    places[runs[n:]] = runs[:-n] if n < len(runs) else runs[:0]
    found = _take(values.reset_index(drop=True), places)
    return pd.Series(found.array, index=values.index, name=values.name)


def dif(values, n: int = 1, when=None) -> pd.Series:
    """DIF: the value minus its ``lag``. Missing if either is."""
    values = _series(values)
    earlier = lag(values, n, when)
    if _plain_values(values, "dif")[0] == "date":
        return (pd.to_datetime(values) - pd.to_datetime(earlier)).rename(values.name)
    return (_numbers(values) - _numbers(earlier)).rename(values.name)


# --- Several columns at once -------------------------------------------------


def columns(table: pd.DataFrame, *lists: str) -> list:
    """Column names from SAS variable lists, to use in place of an array.

    ``q1-q4`` is q1, q2, q3 and q4. ``first--last`` is everything between two columns in the table's order.
    ``q:`` is every name that starts with q. ``_numeric_``, ``_character_`` and ``_all_`` work too.
    """
    names = {str(name).lower(): name for name in table.columns}
    order, found = list(table.columns), []
    for item in " ".join(lists).split():
        lower = item.lower()
        if "--" in lower:
            one, two = (_find(table, part)[0] for part in item.split("--", 1))
            if order.index(one) > order.index(two):
                raise KeyError(f"{one!r} comes after {two!r} in the table.")
            found += order[order.index(one) : order.index(two) + 1]
        elif numbered := re.fullmatch(r"(.*?)(\d+)-(.*?)(\d+)", lower):
            stem, low, other, high = numbered.groups()
            if stem != other or int(low) > int(high):
                raise KeyError(f"{item!r} isn't a list of numbered columns, such as q1-q4.")
            width = len(low) if low.startswith("0") else 1
            found += _find(table, [f"{stem}{number:0{width}d}" for number in range(int(low), int(high) + 1)])
        elif lower.endswith(":"):
            matches = [name for key, name in names.items() if key.startswith(lower[:-1])]
            if not matches:
                raise KeyError(f"No column starts with {item[:-1]!r}.")
            found += matches
        elif lower == "_all_":
            found += order
        elif lower in ("_numeric_", "_character_"):
            for name in order:
                kind = _plain_values(table[name], "table")[0]
                if kind == "empty":
                    kind = "number" if pd.api.types.is_numeric_dtype(table[name].dtype) else "text"
                if (kind == "text") == (lower == "_character_"):
                    found.append(name)
        else:
            found += _find(table, item)
    return list(dict.fromkeys(found))


def row_sum(*values) -> pd.Series:
    """SUM(OF ...): adds up what isn't missing. Missing only if everything is, where pandas gives 0."""
    return _across(values).sum(axis=1, min_count=1)


def row_mean(*values) -> pd.Series:
    """MEAN(OF ...) of what isn't missing."""
    return _across(values).mean(axis=1)


def row_min(*values) -> pd.Series:
    """MIN(OF ...) of what isn't missing. SAS's ``<`` operator is different: see ``holds``."""
    return _across(values).min(axis=1)


def row_max(*values) -> pd.Series:
    """MAX(OF ...) of what isn't missing."""
    return _across(values).max(axis=1)


def row_n(*values) -> pd.Series:
    """N(OF ...): how many aren't missing."""
    return _across(values).notna().sum(axis=1)


def row_nmiss(*values) -> pd.Series:
    """NMISS(OF ...): how many are missing."""
    return _across(values).isna().sum(axis=1)


def _across(values) -> pd.DataFrame:
    parts, index = [], None
    for value in values:
        if isinstance(value, pd.DataFrame):
            parts += [_numbers(value.iloc[:, place]) for place in range(value.shape[1])]
        elif isinstance(value, pd.Series):
            parts.append(_numbers(value))
        else:
            parts.append(value)
    for part in parts:
        if isinstance(part, pd.Series):
            if index is not None and not part.index.equals(index):
                raise ValueError("The columns come from tables with different rows.")
            index = part.index
    if index is None:
        raise TypeError("Give at least one column.")
    parts = [
        part if isinstance(part, pd.Series) else pd.Series(np.nan if part is None else part, index) for part in parts
    ]
    return pd.concat([part.astype(float) for part in parts], axis=1, keys=range(len(parts)))


# --- Conditions ---------------------------------------------------------------


def holds(left, operator: str, right) -> pd.Series:
    """Compare as SAS does. A missing value is less than any number, and equal to another missing value.

    ``holds(score, "<", 600)`` is True for a missing score. In pandas, ``score < 600`` is False.
    """
    if not isinstance(left, pd.Series) and not isinstance(right, pd.Series):
        raise TypeError("At least one side has to be a column.")
    index = left.index if isinstance(left, pd.Series) else right.index
    sides = []
    for side in (left, right):
        if isinstance(side, pd.Series) and not side.index.equals(index):
            raise ValueError("The columns come from tables with different rows.")
        sides.append(side if isinstance(side, pd.Series) else pd.Series([side] * len(index), index))
    one, two = _ranks(sides)
    tests = {
        **dict.fromkeys(("<", "lt"), one < two),
        **dict.fromkeys(("<=", "le"), one <= two),
        **dict.fromkeys((">", "gt"), one > two),
        **dict.fromkeys((">=", "ge"), one >= two),
        **dict.fromkeys(("=", "==", "eq"), one == two),
        **dict.fromkeys(("!=", "^=", "~=", "ne"), one != two),
    }
    if operator.lower() not in tests:
        raise ValueError("The operator is <, <=, >, >=, = or !=.")
    return pd.Series(tests[operator.lower()], index=index)


def round_to(values, unit: float = 1) -> pd.Series:
    """ROUND: the nearest multiple of ``unit``, with halves away from zero, so 2.5 becomes 3 and -2.5 becomes -3.

    Python and pandas give 2 and -2. As in SAS, a number that is a half apart from how computers store it, such as
    1.005, counts as a half.
    """
    if not unit > 0:
        raise ValueError("The unit is a number above zero, such as 0.01.")
    values = _numbers(_series(values)).astype("float64")
    units = values.abs() / unit
    whole = np.floor(units + 0.5 + units.clip(lower=1) * 1e-13)
    # Dividing by 100 is exact to the last digit, and multiplying by 0.01 isn't.
    each = round(1 / unit)
    result = whole / each if unit < 1 and abs(each * unit - 1) < 1e-12 else whole * unit
    return np.sign(values) * result


# --- Dates and times ----------------------------------------------------------


def from_sas_date(values) -> pd.Series:
    """Days since January 1, 1960, as SAS stores dates, to dates."""
    values = _series(values)
    return _moments(np.floor(_numbers(values)) * 86400, values)


def from_sas_datetime(values) -> pd.Series:
    """Seconds since the start of 1960 to dates with times."""
    values = _series(values)
    return _moments(_numbers(values), values)


def from_sas_time(values) -> pd.Series:
    """Seconds to lengths of time. SAS times can be negative or longer than a day."""
    values = _series(values)
    return pd.Series(_span(_numbers(values)), index=values.index, name=values.name)


def to_sas_date(values) -> pd.Series:
    """Dates to the numbers SAS stores. A time of day is dropped."""
    values = _series(values)
    return np.floor(_since_1960(values) / 86400).rename(values.name)


def to_sas_datetime(values) -> pd.Series:
    """Dates with times to the numbers SAS stores."""
    values = _series(values)
    return _since_1960(values).rename(values.name)


def to_sas_time(values) -> pd.Series:
    """Times of day or lengths of time to seconds."""
    values = _series(values)
    kind, seconds = _plain_values(values, "given")
    if kind not in ("time", "empty"):
        raise TypeError("Give times of day or lengths of time.")
    return pd.Series(np.asarray(seconds, float), index=values.index, name=values.name)


def intck(interval: str, start, end) -> pd.Series:
    """INTCK: how many times an interval begins between two dates. January 31 to February 1 is one month.

    interval: day, week (from Sunday), month, qtr, semiyear or year.
    """
    start, end, index = _pair(start, end)
    return pd.Series(_interval(interval, end) - _interval(interval, start), index=index).astype("Int64")


def intnx(interval: str, start, n, alignment: str = "beginning") -> pd.Series:
    """INTNX: move dates by a number of intervals. The result has no time of day.

    alignment: ``beginning`` (the default, as in SAS) or ``end`` of the interval, or ``same`` for the same day in it.
        ``same`` uses the last day if a month is too short, so January 31 plus a month is the end of February.
    """
    places = {"b": "beginning", "beg": "beginning", "e": "end", "s": "same", "sameday": "same"}
    alignment = places.get(alignment.lower(), alignment.lower())
    if alignment not in ("beginning", "end", "same"):
        raise ValueError("alignment is beginning, end or same.")
    index = next((side.index for side in (start, n) if isinstance(side, pd.Series)), None)
    if index is None:
        raise TypeError("Give a column of dates, or a column with the numbers.")
    if isinstance(n, pd.Series) and isinstance(start, pd.Series) and not n.index.equals(start.index):
        raise ValueError("The columns come from tables with different rows.")
    days = _days(start if isinstance(start, pd.Series) else pd.Series([start] * len(index), index))
    steps = _numbers(n) if isinstance(n, pd.Series) else pd.Series(float(n), index)
    steps = np.trunc(steps.to_numpy(float))
    interval = _known(interval)
    there = ~np.isnat(days) & ~np.isnan(steps)
    result = np.full(len(days), np.datetime64("NaT", "D"), "M8[D]")
    day, step = days[there], steps[there].astype(int)
    if interval in ("day", "week"):
        length = 7 if interval == "week" else 1
        moved = day + (step * length).astype("m8[D]")
        if interval == "week" and alignment != "same":
            moved = moved + ((6 if alignment == "end" else 0) - _weekday(moved)).astype("m8[D]")
        result[there] = moved
    else:
        months = MONTHS[interval]
        month = day.astype("M8[M]")
        moved = (step * months).astype("m8[M]")
        if alignment == "same":
            target = month + moved
            result[there] = np.minimum(day - month.astype("M8[D]") + target.astype("M8[D]"), _month_end(target))
        else:
            target = month - (month.astype(int) % months).astype("m8[M]") + moved
            last = _month_end(target + np.timedelta64(months - 1, "M"))
            result[there] = last if alignment == "end" else target.astype("M8[D]")
    return pd.Series(result.astype("M8[us]"), index=index)


def _known(interval) -> str:
    interval = interval.lower()
    if interval not in ("day", "week", *MONTHS):
        raise ValueError("interval is day, week, month, qtr, semiyear or year. Others aren't supported yet.")
    return interval


def _interval(interval, days) -> pd.Series:
    """The number of the interval that each date is in."""
    interval = _known(interval)
    if interval == "day":
        found = days.astype(float)
    elif interval == "week":
        found = np.floor((days.astype(float) + 4) / 7)  # January 1, 1970 was a Thursday
    else:
        found = np.floor(days.astype("M8[M]").astype(float) / MONTHS[interval])
    return np.where(np.isnat(days), np.nan, found)


def _weekday(days) -> np.ndarray:
    return (days.astype(int) + 4) % 7  # 0 is Sunday


def _month_end(months) -> np.ndarray:
    return (months + np.timedelta64(1, "M")).astype("M8[D]") - np.timedelta64(1, "D")


def _pair(start, end):
    index = next((side.index for side in (start, end) if isinstance(side, pd.Series)), None)
    if index is None:
        raise TypeError("At least one side has to be a column.")
    if all(isinstance(side, pd.Series) for side in (start, end)) and not start.index.equals(end.index):
        raise ValueError("The columns come from tables with different rows.")
    sides = [side if isinstance(side, pd.Series) else pd.Series([side] * len(index), index) for side in (start, end)]
    return *(_days(side) for side in sides), index


def _days(values: pd.Series) -> np.ndarray:
    days = np.floor(_since_1960(values).to_numpy(float) / 86400)
    gone = np.isnan(days)
    found = EPOCH.astype("M8[D]") + np.where(gone, 0, days).astype("int64").astype("m8[D]")
    found[gone] = np.datetime64("NaT", "D")
    return found


def _since_1960(values: pd.Series) -> pd.Series:
    kind, seconds = _plain_values(values, "given")
    if kind not in ("date", "empty"):
        raise TypeError("Give dates. Use from_sas_date first if these are SAS's own numbers.")
    return pd.Series(np.asarray(seconds, float) + 3653 * 86400, index=values.index)


def _moments(seconds, values) -> pd.Series:
    return pd.Series(EPOCH + _span(seconds), index=values.index, name=values.name)


def _span(seconds) -> np.ndarray:
    seconds = np.asarray(seconds, float)
    gone = np.isnan(seconds)
    span = np.round(np.where(gone, 0, seconds) * 1e6).astype("int64").astype("m8[us]")
    span[gone] = np.timedelta64("NaT", "us")
    return span


# --- Shared -------------------------------------------------------------------


def _find(table, names) -> list:
    names = [names] if isinstance(names, str) else list(names)
    if not names:
        raise ValueError("Name at least one column.")
    known: dict[str, list] = {}
    for name in table.columns:
        known.setdefault(str(name).lower(), []).append(name)
    found = []
    for name in names:
        matches = known.get(str(name).lower(), [])
        if len(matches) > 1:
            raise ValueError(f"The table has two columns called {name!r}. Capital letters don't count.")
        if not matches:
            raise KeyError(f"No column {name!r}. Found: {', '.join(map(str, table.columns))}")
        found.append(matches[0])
    return found


def _ranks(sides: list) -> list:
    """Whole numbers in SAS's order, the same for every side. 0 is missing."""
    kinds, values = [], []
    for side in sides:
        side = side.reset_index(drop=True)
        kind, plain = _plain_values(side, "given")
        if kind == "number" and pd.api.types.is_integer_dtype(side.dtype):
            kind, plain = "whole", side.astype("Int64")
        kinds.append(kind)
        values.append(pd.Series(plain))
    used = {kind for kind in kinds if kind != "empty"}
    if used == {"whole", "number"}:
        for kind, column in zip(kinds, values, strict=True):
            if kind == "whole" and column.dropna().abs().max() > BIG:
                raise TypeError(f"{sides[0].name!r} has long whole numbers in one table and decimals in another.")
        used = {"number"}
    if len(used) > 1:
        words = sorted("number" if kind == "whole" else kind for kind in used)
        raise TypeError(f"{sides[0].name!r} can't be compared, because it holds {' and '.join(words)}.")
    kind = {"whole": "Int64", "text": object}.get(next(iter(used), "number"), float)
    values = [
        column.astype(kind) if other != "empty" else pd.Series([None] * len(column), dtype=kind)
        for other, column in zip(kinds, values, strict=True)
    ]
    found = pd.factorize(pd.concat(values, ignore_index=True), sort=True)[0] + 1
    return np.split(found, np.cumsum([len(column) for column in values])[:-1])


def _combine(ranks: list) -> list:
    """One number for each group, from the ranks of several columns. Smaller sorts first."""
    lengths = np.cumsum([len(side) for side in ranks[0]])[:-1]
    found = np.zeros(sum(len(side) for side in ranks[0]), int)
    for sides in ranks:
        rank = np.concatenate(sides)
        found = np.unique(found * (int(rank.max(initial=0)) + 1) + rank, return_inverse=True)[1]
    return np.split(found, lengths)


def _starts(ranks) -> np.ndarray:
    changed = np.zeros(len(ranks[0]), bool)
    changed[:1] = True
    for rank in ranks:
        changed[1:] |= rank[1:] != rank[:-1]
    return changed


def _series(values) -> pd.Series:
    if not isinstance(values, pd.Series):
        raise TypeError("Give one column, such as table['amount'].")
    return values


def _mask(values, length, name) -> np.ndarray:
    found = np.asarray(values)
    if found.dtype != bool or found.shape != (length,):
        raise TypeError(f"{name} has to be True or False for each row.")
    return found


def _present(values: pd.Series) -> pd.Series:
    """Blank text is missing in SAS."""
    kind, plain = _plain_values(values, "given")
    return pd.Series(~pd.isna(plain)) if kind == "text" else values.notna()


def _numbers(values: pd.Series) -> pd.Series:
    kind, plain = _plain_values(values, "given")
    if kind not in ("number", "empty"):
        raise TypeError(f"{values.name!r} has to hold numbers.")
    if pd.api.types.is_integer_dtype(values.dtype) and not values.isna().any():
        return values.astype("int64")
    return pd.Series(np.asarray(plain, float), index=values.index, name=values.name)


def _list(names) -> str:
    return ", ".join(map(str, names))
