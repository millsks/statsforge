"""Says whether an answer is right, and if not, what is different."""

import datetime as dt
import math

import numpy as np
import pandas as pd

from ..report import Report
from ..report_chart import Chart
from .progress import finished
from .reading import exercises

CLOSE = 1e-9


def _find(number):
    found = exercises().get(str(number))
    if found is None:
        raise ValueError(f"There is no exercise {number}.")
    return found


def hint(number: str):
    """Print some help with an exercise."""
    print(_find(number).hint)


def solution(number: str):
    """Print one way to do an exercise. There are often others."""
    print(_find(number).solution)


def check(number: str, answer):
    """Print whether an answer is right. If it isn't, say what is different."""
    exercise = _find(number)
    empty = isinstance(answer, Report) and not answer.parts
    untouched = isinstance(answer, list) and answer and all(one is ... for one in answer)
    if answer is ... or empty or untouched:
        print("Put your answer in place of the three dots, then run this cell again.")
        return
    right = work_out(exercise.solution)
    problem = difference(answer, right, exercise.ordered)
    if not problem:
        finished(str(number))
        print("That's right.")
        return
    for why, code in exercise.wrong:
        if not difference(answer, work_out(code), exercise.ordered):
            problem = why
            break
    print(f'Not yet. {problem}\nFor help, run hint("{number}"). To see an answer, run solution("{number}").')


def work_out(code: str):
    names: dict = {}
    exec(code, names)  # noqa: S102
    return names["answer"]


def _kind(value) -> str:
    if isinstance(value, Report):
        return "a report"
    if isinstance(value, pd.DataFrame):
        return "a table"
    if isinstance(value, pd.Series | pd.Index | np.ndarray | list | tuple):
        return "a list of values"
    if isinstance(value, bool | np.bool_):
        return "True or False"
    if isinstance(value, int | float | np.number):
        return "a number"
    if value is None:
        return "nothing. A function needs return to give something back"
    if callable(value):
        return "a function. Add () to call it"
    return "text" if isinstance(value, str) else f"a {type(value).__name__}"


def difference(answer, right, ordered: bool = False) -> str:
    """What is different, in words. Empty if nothing is."""
    if _kind(answer) != _kind(right):
        return f"The answer should be {_kind(right)}, and yours is {_kind(answer)}."
    if isinstance(right, pd.DataFrame):
        return _tables(answer, right, ordered)
    if isinstance(right, Report):
        return _reports(answer, right)
    if _kind(right) == "a list of values":
        mine, theirs = list(answer), list(right)
        if len(mine) != len(theirs):
            return f"Your answer has {_count(len(mine), 'value')}, and there should be {len(theirs):,}."
        if ordered:
            extra = [one for one, other in zip(mine, theirs, strict=True) if not _same(one, other)]
        else:
            extra = _extra(mine, theirs)
        return f"One of your values doesn't belong: {_shown(extra[0])}." if extra else ""
    return "" if _same(answer, right) else f"Your answer is {_shown(answer)}, which isn't it."


def _reports(answer: Report, right: Report) -> str:
    """Compares what is in the tables and charts. Titles, labels and formats are up to people."""
    mine, theirs = [part for _, part in answer.parts], [part for _, part in right.parts]
    if len(mine) != len(theirs):
        return f"Your report has {_count(len(mine), 'part')}, and there should be {len(theirs)}."
    for one, other in zip(mine, theirs, strict=True):
        charts = isinstance(one, Chart), isinstance(other, Chart)
        if charts[0] != charts[1]:
            return f"This should be {'a chart' if charts[1] else 'a table'}."
        if charts[0]:
            if one.kind != other.kind:
                return f"Your chart is of the kind {one.kind}, and it should be {other.kind}."
            one, other = one.table(), other.table()
        columns = [[column.values for column in table.columns] for table in (one, other)]
        if [len(columns[0]), len(columns[0][0])] != [len(columns[1]), len(columns[1][0])]:
            shape = " and ".join([_count(len(columns[1][0]), "line"), _count(len(columns[1]), "column")])
            found = f"{len(columns[0][0])} and {len(columns[0])}"
            return f"Your table should have {shape}, with any total, and it has {found}."
        for ours, expected in zip(*columns, strict=True):
            for value, wanted in zip(ours, expected, strict=True):
                if not _same(value, wanted):
                    return f"Your report shows {_shown(value)}, where {_shown(wanted)} belongs."
    return ""


def _count(number: int, word: str) -> str:
    return f"{number:,} {word}{'' if number == 1 else 's'}"


def _tables(answer: pd.DataFrame, right: pd.DataFrame, ordered: bool) -> str:
    mine, theirs = [str(name) for name in answer], [str(name) for name in right]
    if gone := [name for name in theirs if name not in mine]:
        other = next((name for name in mine if name.lower() == gone[0].lower()), None)
        more = f" You have {other}, and upper and lower case matter." if other else ""
        return f"Your table has no column called {gone[0]}.{more}"
    if extra := [name for name in mine if name not in theirs]:
        return f"Your table has a column that isn't asked for: {extra[0]}."
    if len(answer) != len(right):
        return f"Your table has {_count(len(answer), 'row')}, and there should be {len(right):,}."
    answer = answer.set_axis(mine, axis=1)[theirs].reset_index(drop=True)
    right = right.set_axis(theirs, axis=1).reset_index(drop=True)
    as_given = _differences(answer, right)
    if not as_given:
        return ""
    sorted_rows = _differences(_sorted(answer), _sorted(right))
    if not sorted_rows:
        return "You have the right rows, but not in the right order." if ordered else ""
    # Whichever way the rows line up best shows what is wrong.
    name, one, other = min(as_given, sorted_rows, key=len)[0]
    return f"The column {name} isn't right. One row has {_shown(one)}, where {_shown(other)} belongs."


def _extra(mine: list, theirs: list) -> list:
    """What is in the first list and not in the second, counting values that are there more than once."""
    left, extra = sorted(theirs, key=_place), []
    for one in sorted(mine, key=_place):
        place = next((place for place, other in enumerate(left) if _same(one, other)), None)
        extra.append(one) if place is None else left.pop(place)
    return extra


def _sorted(table):
    order = sorted(range(len(table)), key=lambda row: [_place(value) for value in table.iloc[row]])
    return table.iloc[order].reset_index(drop=True)


def _differences(answer, right) -> list[tuple]:
    return [
        (name, one, other)
        for name in right
        for one, other in zip(answer[name], right[name], strict=True)
        if not _same(one, other)
    ]


def _missing(value) -> bool:
    return (
        value is None
        or value is pd.NaT
        or value is pd.NA
        or (isinstance(value, float | np.floating) and math.isnan(value))
    )


def _plain(value):
    """Dates count as the same whether or not they have a time of midnight."""
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, dt.datetime | pd.Timestamp):
        return pd.Timestamp(value)
    return pd.Timestamp(value) if isinstance(value, dt.date) else value


def _same(one, other) -> bool:
    if _missing(one) or _missing(other):
        return _missing(one) and _missing(other)
    one, other = _plain(one), _plain(other)
    numbers = all(isinstance(value, int | float) for value in (one, other))
    try:
        return math.isclose(one, other, rel_tol=CLOSE, abs_tol=1e-6) if numbers else bool(one == other)
    except TypeError:
        return False


def _place(value) -> tuple:
    """A way to sort anything."""
    if _missing(value):
        return 0, "", 0.0
    value = _plain(value)
    return (1, "", float(value)) if isinstance(value, int | float) else (2, str(value), 0.0)


def _shown(value) -> str:
    if _missing(value):
        return "a missing value"
    value = _plain(value)
    if isinstance(value, pd.Timestamp):
        return str(value.date()) if value == value.normalize() else str(value)
    return repr(value) if isinstance(value, str) else f"{value:,.10g}" if isinstance(value, float) else str(value)
