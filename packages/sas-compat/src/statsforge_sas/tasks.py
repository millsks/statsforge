"""Tasks that people do in a form beside the data viewer: summaries, counts and charts.

A form only makes choices. This turns them into Python, runs exactly that Python, and shows both, so the code people
see is the code that made the result. To add a task, add it to ``TASKS``: the browser draws the form from there.
"""

import ast
import contextlib
import sys
import warnings
from collections.abc import Callable
from dataclasses import asdict, dataclass

WIDE = 100  # characters in a line of the code


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str  # column, columns, choice, choices, check or text
    numbers: bool = False  # only columns that hold numbers
    needed: bool = False
    options: dict | None = None
    start: object = None
    only: tuple = ()  # another field, and the values of it that this one belongs to
    hint: str = ""


@dataclass(frozen=True)
class Task:
    title: str
    sas: str  # what people call it in SAS
    fields: tuple[Field, ...]
    write: Callable  # gets what was chosen and how to label columns, and gives the code after reading


STATISTICS = {
    "n": "Count",
    "nmiss": "Missing",
    "sum": "Sum",
    "mean": "Mean",
    "std": "Standard deviation",
    "min": "Minimum",
    "q1": "Lower quartile",
    "median": "Median",
    "q3": "Upper quartile",
    "max": "Maximum",
    "clm": "95% confidence limits",
}
USUAL = ("n", "mean", "std", "min", "max")
TOTALS = {"sum": "Sum", "mean": "Mean", "median": "Median", "min": "Minimum", "max": "Maximum"}
TOTALS |= {"percent": "Share of the total"}
CHARTS = {
    "column": "Column",
    "bar": "Bar, lying on its side",
    "line": "Line",
    "pie": "Pie",
    "scatter": "Scatter",
    "histogram": "Histogram",
    "box": "Box plot",
}
GROUPED = ("kind", ("column", "bar", "line", "pie"))


def _call(start: str, *given, **options) -> str:
    """A call, on one line if it fits. Options that weren't chosen are left out."""
    parts = [*given, *(f"{name}={value!r}" for name, value in options.items() if value)]
    line = f"{start}({', '.join(parts)})"
    return line if len(line) <= WIDE else "\n".join([f"{start}(", *(f"    {part}," for part in parts), ")"])


PROCEDURES = "from statsforge_sas import procedures as proc"
REPORT = "from statsforge_sas.report import Report"


def _procedure(call: str) -> tuple[str, str]:
    return PROCEDURES, f"result = {call}\nresult\n"


def _means(chosen, labels, called):
    options = {"var": chosen["var"], "class_": chosen["class_"], "statistics": chosen["statistics"]}
    return _procedure(_call("proc.means", "table", **options, labels=labels))


def _freq(chosen, labels, called):
    names = [chosen["down"], *([chosen["across"]] if chosen["across"] else [])]
    return _procedure(_call("proc.freq", "table", repr(names), chisq=chosen["chisq"], labels=labels))


def _univariate(chosen, labels, called):
    return _procedure(_call("proc.univariate", "table", repr(chosen["var"]), normal=chosen["normal"], labels=labels))


def _totals(chosen, labels, called):
    of = called(chosen["value"]) if chosen["value"] else "Number of rows"
    title = chosen["title"] or f"{of} by {', '.join(map(called, chosen['rows']))}"
    values = {chosen["value"]: chosen["statistics"]} if chosen["value"] else {}
    count = "Rows" if chosen["count"] or not values else ""
    options = {"values": values, "columns": chosen["columns"], "count": count, "labels": labels}
    call = _call("report.summary", "table", f"rows={chosen['rows']!r}", **options)
    return REPORT, f"report = Report({title!r})\n{call}\nreport\n"


def _chart(chosen, labels, called):
    kind, x, y, by = chosen["kind"], chosen["x"], chosen["y"], chosen["by"]
    against = f"{called(y)} by {called(x)}" if y else called(x) if kind == "histogram" else f"Rows by {called(x)}"
    options = {"by": by, "statistic": chosen["statistic"] if y and chosen["statistic"] != "sum" else ""}
    given = ["table", repr(kind), repr(x), *([repr(y)] if y else [])]
    call = _call("report.chart", *given, **options, labels=labels)
    return REPORT, f"report = Report({chosen['title'] or against!r})\n{call}\nreport\n"


TITLE = Field("title", "Title", "text", hint="Leave it empty for one made from the columns")
TASKS = {
    "means": Task(
        "Summary statistics",
        "PROC MEANS",
        (
            Field("var", "Columns to summarize", "columns", numbers=True, needed=True),
            Field("class_", "For each group of", "columns"),
            Field("statistics", "Show", "choices", needed=True, options=STATISTICS, start=USUAL),
        ),
        _means,
    ),
    "freq": Task(
        "Count values",
        "PROC FREQ",
        (
            Field("down", "Column to count", "column", needed=True),
            Field("across", "Split by", "column", hint="Makes a table of two columns"),
            Field("chisq", "Add a chi-square test", "check"),
        ),
        _freq,
    ),
    "totals": Task(
        "Totals by group",
        "PROC TABULATE",
        (
            Field("rows", "Group by", "columns", needed=True, hint="Groups nest in the order that you choose them"),
            Field("columns", "Across the top", "column"),
            Field("value", "Column to add up", "column", numbers=True, hint="Leave it empty to count rows"),
            Field("statistics", "Work out", "choices", options=TOTALS, start=["sum"]),
            Field("count", "Show the number of rows too", "check"),
            TITLE,
        ),
        _totals,
    ),
    "univariate": Task(
        "Look at one column closely",
        "PROC UNIVARIATE",
        (
            Field("var", "Column", "column", numbers=True, needed=True),
            Field("normal", "Test for a normal distribution", "check"),
        ),
        _univariate,
    ),
    "chart": Task(
        "Chart",
        "PROC SGPLOT",
        (
            Field("kind", "Kind", "choice", needed=True, options=CHARTS, start="column"),
            Field("x", "Groups, or the x axis", "column", needed=True),
            Field(
                "y",
                "Numbers, or the y axis",
                "column",
                numbers=True,
                only=("kind", ("column", "bar", "line", "pie", "scatter", "box")),
                hint="Leave it empty to count rows",
            ),
            Field("statistic", "Work out", "choice", options=TOTALS, start="sum", only=GROUPED),
            Field("by", "A color for each", "column", only=("kind", ("column", "bar", "line", "scatter"))),
            TITLE,
        ),
        _chart,
    ),
}


def forms() -> list[dict]:
    """What the browser needs to draw every form."""
    return [
        {"name": name, "title": task.title, "sas": task.sas, "fields": [asdict(field) for field in task.fields]}
        for name, task in TASKS.items()
    ]


def _chosen(task: Task, given: dict, kinds: dict[str, str]) -> dict:
    """Each choice, checked against the form and the table."""
    from .database import DataError

    chosen = {}
    for field in task.fields:
        value = given.get(field.name)
        if field.only and chosen[field.only[0]] not in field.only[1]:
            value = None
        several = field.kind in ("columns", "choices")
        if field.kind == "check":
            chosen[field.name] = value is True
            continue
        listed = value if several else [value] if value else []
        if not isinstance(listed or [], list) or not all(isinstance(one, str) for one in listed or []):
            raise DataError(f"“{field.label}” can't be read.")
        listed = list(dict.fromkeys(listed or []))
        if field.needed and not listed:
            raise DataError(f"Choose something for “{field.label}”.")
        for one in listed if field.kind != "text" else ():
            if field.kind in ("choice", "choices"):
                if one not in field.options:
                    raise DataError(f"{one!r} isn't a choice for “{field.label}”.")
            elif one not in kinds:
                raise DataError(f"There is no column {one!r}.")
            elif field.numbers and kinds[one] != "number":
                raise DataError(f"{one} doesn't hold numbers, so it can't be used for “{field.label}”.")
        chosen[field.name] = listed if several else listed[0].strip() if listed else ""
    return chosen


def write(library: str, table: str, name: str, given: dict, where: list | None = None) -> str:
    """The Python for a task."""
    from . import viewer
    from .database import DatabaseLibrary, DataError
    from .library import lib

    if name not in TASKS:
        raise DataError("There is no such task.")
    task, source = TASKS[name], lib(library)
    gateway = isinstance(source, DatabaseLibrary)
    where = [viewer._filter(one) for one in where or []]
    about = viewer.columns(source[table], where)
    chosen = _chosen(task, given, {one["name"]: one["kind"] for one in about})
    used = []
    for field in task.fields:
        if field.kind in ("column", "columns"):
            value = chosen[field.name]
            used += value if isinstance(value, list) else [value] if value else []
    used = list(dict.fromkeys(used))
    known = {one["name"]: one["label"] for one in about}
    labels = {one: known[one] for one in used if known[one]}
    first, rest = task.write(chosen, labels, lambda one: labels.get(one, one))
    read = viewer.python(library, table, where, about, gateway, used)
    start, _, body = read.partition("\n\n")
    return f"{start}\n{first}\n\n{body}\n{rest}"


def run(library: str, table: str, task: str, choices: dict | None = None, where: list | None = None) -> dict:
    """Write the code for a task, run it, and return both the code and what a notebook would show."""
    from . import viewer
    from .database import DataError
    from .room import LargeData

    code = write(library, table, task, choices or {}, where)
    *steps, last = ast.parse(code).body
    names: dict = {}
    with warnings.catch_warnings(record=True) as caught, contextlib.redirect_stdout(sys.stderr):
        warnings.simplefilter("always")
        warnings.simplefilter("error", LargeData)
        try:
            exec(compile(ast.Module(steps, []), "<task>", "exec"), names)  # noqa: S102
            shown = eval(compile(ast.Expression(last.value), "<task>", "eval"), names)._repr_html_()  # noqa: S307
        except LargeData:
            raise DataError(
                "This needs more memory than your session has left. Shut down notebooks that you don't need, add a "
                "filter if it's a database table, or work with it from disk in a notebook."
            ) from None
        except TypeError as error:  # such as a chart that needs numbers
            raise DataError(str(error)) from None
        except Exception:
            if "table" in names and names["table"].empty:
                raise DataError("There are no rows to work with. Remove a filter.") from None
            raise
    if names["table"].empty:
        raise DataError("There are no rows to work with. Remove a filter.")
    notes = list(dict.fromkeys(str(one.message) for one in caught if viewer._ours(one)))
    return {"code": code, "html": shown, "notes": notes}
