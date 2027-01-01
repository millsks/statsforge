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
    kind: str  # column, columns, choice, choices, check, text or value
    numbers: bool = False  # only columns that hold numbers
    needed: bool = False
    options: dict | None = None
    start: object = None
    of: str = ""  # for a value: the field with the column that it's from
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


def _reg(chosen, labels, called):
    given = ["table", repr(chosen["y"]), repr(chosen["x"])]
    return _procedure(_call("proc.reg", *given, vif=chosen["vif"], clb=chosen["clb"], labels=labels))


def _logistic(chosen, labels, called):
    given = ["table", repr(chosen["y"]), repr(chosen["x"]), f"event={chosen['event']!r}"]
    options = {"class_": chosen["class_"], "param": "ref" if chosen["param"] == "ref" else ""}
    return _procedure(_call("proc.logistic", *given, **options, labels=labels))


LISTED = 200  # what a report shows in a notebook


def _rows(chosen, labels, called):
    code, by = "", chosen["by"]
    if by:
        down = f", descending=[{by!r}]" if chosen["down"] else ""
        code = f"table = sort(table, {by!r}{down})\n"
    title = chosen["title"] or "Rows"
    call = _call("report.table", f"table.head({LISTED})", repr(chosen["columns"]), labels=labels)
    first = f"from statsforge_sas.datastep import sort\n{REPORT}" if by else REPORT
    return first, f"{code}report = Report({title!r}, f'{{len(table):,}} rows')\n{call}\nreport\n"


CODES = "Numbers that stand for a group, such as a branch number. Text always does."
COMPARED = {"effect": "The average of all groups, as SAS does", "ref": "The last group"}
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
    "reg": Task(
        "Linear regression",
        "PROC REG",
        (
            Field("y", "Column to explain", "column", numbers=True, needed=True),
            Field("x", "Explained by", "columns", numbers=True, needed=True),
            Field("clb", "Show confidence limits", "check"),
            Field("vif", "Show how much the columns repeat each other (VIF)", "check"),
        ),
        _reg,
    ),
    "logistic": Task(
        "Logistic regression",
        "PROC LOGISTIC",
        (
            Field("y", "Column with the outcome", "column", needed=True, hint="It has to have two values"),
            Field("event", "Value to predict", "value", of="y", needed=True, hint="Such as 1 or Y"),
            Field("x", "Explained by", "columns", needed=True),
            Field("class_", "Codes, not amounts", "columns", numbers=True, hint=CODES),
            Field("param", "Compare each group with", "choice", options=COMPARED, start="effect"),
        ),
        _logistic,
    ),
    "rows": Task(
        "List rows",
        "PROC PRINT",
        (
            Field("columns", "Columns", "columns", needed=True, hint=f"Shows the first {LISTED} rows"),
            Field("by", "Sort by", "column"),
            Field("down", "From high to low", "check"),
            TITLE,
        ),
        _rows,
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


def columns(library: str, table: str) -> list[dict]:
    """The columns of a table that someone wants to join."""
    from . import viewer
    from .library import lib

    return viewer.columns(lib(library)[table], [])


def forms() -> list[dict]:
    """What the browser needs to draw every form."""
    return [
        {"name": name, "title": task.title, "sas": task.sas, "fields": [asdict(field) for field in task.fields]}
        for name, task in TASKS.items()
    ]


def _chosen(task: Task, given: dict, kinds: dict[str, str]) -> dict:
    """Each choice, checked against the form and the table."""
    from . import viewer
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
        if field.kind == "value" and listed:
            column = chosen[field.of]
            if kinds[column] not in ("number", "text", "yes or no"):
                raise DataError(f"{column} holds the kind “{kinds[column]}”, so it can't be used for “{field.label}”.")
            chosen[field.name] = viewer._value(column, kinds[column], listed[0].strip())
            continue
        for one in listed if field.kind != "text" else ():
            if field.kind in ("choice", "choices"):
                if one not in field.options:
                    raise DataError(f"{one!r} isn't a choice for “{field.label}”.")
            elif one not in kinds:
                raise DataError(f"There is no column {one!r}.")
            elif field.numbers and kinds[one] != "number":
                raise DataError(f"{one} doesn't hold numbers, so it can't be used for “{field.label}”.")
        chosen[field.name] = listed if several else listed[0].strip() if listed else ""
    if task.write is _logistic:  # text is always a group
        if extra := [one for one in chosen["class_"] if one not in chosen["x"]]:
            raise DataError(f"Choose {extra[0]} under “Explained by” too, or not as a code.")
        chosen["class_"] = [one for one in chosen["x"] if one in chosen["class_"] or kinds[one] != "number"]
    return chosen


MOST_JOINS = 5
KEEP = {"left": "Every row of this table", "inner": "Only rows that have a match"}


@dataclass
class Joined:
    """A table whose columns are added to the one on the screen."""

    library: str
    table: str
    about: list[dict]  # its columns, as the viewer knows them
    names: dict[str, str]  # what each is called after the join
    left: list[str]
    right: list[str]  # by their own names
    keep: str


def _together(about: list[dict], joins: list) -> tuple[list[dict], list[Joined]]:
    """Every column after the joins, and the joins.

    A column whose name is taken gets the name of its table too, such as ``REGION_customers``. The browser does the
    same in ``allColumns``.
    """
    from . import viewer
    from .database import DataError
    from .library import lib

    if not isinstance(joins, list) or len(joins) > MOST_JOINS:
        raise DataError(f"A task can add columns from up to {MOST_JOINS} tables.")
    columns, found = list(about), []
    for one in joins:
        if not isinstance(one, dict) or not all(isinstance(one.get(name), str) for name in ("library", "table")):
            raise DataError("Choose the table to add columns from.")
        pairs = one.get("on")
        if not isinstance(pairs, list) or not all(
            isinstance(pair, list) and len(pair) == 2 and all(isinstance(name, str) for name in pair) for pair in pairs
        ):
            raise DataError(f"The columns that match {one['table']} can't be read.")
        if not pairs or not all(name for pair in pairs for name in pair):
            raise DataError(f"Choose the columns that match in {one['table']}.")
        if one.get("keep") not in KEEP:
            raise DataError("Choose which rows to keep.")
        theirs = viewer.columns(lib(one["library"])[one["table"]], [])
        ours, other = {each["name"]: each["kind"] for each in columns}, {each["name"]: each["kind"] for each in theirs}
        for left, right in pairs:
            for name, kinds, place in ((left, ours, "your table"), (right, other, one["table"])):
                if name not in kinds:
                    raise DataError(f"There is no column {name!r} in {place}.")
            if ours[left] != other[right]:
                raise DataError(
                    f"{left} can't be matched with {right} in {one['table']}, because one holds the kind "
                    f"“{ours[left]}” and the other “{other[right]}”."
                )
        left, right = [list(side) for side in zip(*pairs, strict=True)]
        if len(set(left)) < len(left) or len(set(right)) < len(right):
            raise DataError(f"Each column can be matched once with {one['table']}.")
        taken, names = {name.lower() for name in ours}, {}
        for each in theirs:
            name = each["name"]
            shared = name in right and left[right.index(name)] == name
            names[name] = name if shared or name.lower() not in taken else f"{name}_{one['table']}"
        added = [each | {"name": names[each["name"]]} for each in theirs if each["name"] not in right]
        if twice := {each["name"] for each in added} & set(ours):
            raise DataError(f"{one['table']} was added before, and has the same columns: {', '.join(sorted(twice))}.")
        columns += added
        found.append(Joined(one["library"], one["table"], theirs, names, left, right, one["keep"]))
    return columns, found


def _joining(join: Joined, needed: list[str]) -> str:
    """The code that reads another table and adds its columns."""
    from . import viewer
    from .database import DatabaseLibrary
    from .library import lib

    wanted = [name for name in join.names if name in join.right or join.names[name] in needed]
    gateway = isinstance(lib(join.library), DatabaseLibrary)
    read = viewer.python(join.library, join.table, [], join.about, gateway, wanted).partition("\n\n")[2]
    code = read.replace("table = ", "other = ", 1)
    if changed := {name: join.names[name] for name in wanted if join.names[name] != name}:
        code += _call("other = other.rename", columns=changed) + "\n"
    right = [join.names[name] for name in join.right]
    sides = {"on": right} if right == join.left else {"left_on": join.left, "right_on": right}
    return code + _call("table = table.merge", "other", how=join.keep, **sides) + "\n"


def write(library: str, table: str, name: str, given: dict, where: list | None = None, joins: list | None = None):
    """The Python for a task, and the tables that it joins."""
    from . import viewer
    from .database import DatabaseLibrary, DataError
    from .library import lib

    if name not in TASKS:
        raise DataError("There is no such task.")
    task, source = TASKS[name], lib(library)
    where = [viewer._filter(one) for one in where or []]
    about = viewer.columns(source[table], where)
    columns, joined = _together(about, joins or [])
    chosen = _chosen(task, given, {one["name"]: one["kind"] for one in columns})
    used = []
    for field in task.fields:
        if field.kind in ("column", "columns"):
            value = chosen[field.name]
            used += value if isinstance(value, list) else [value] if value else []
    used = list(dict.fromkeys(used))
    known = {one["name"]: one["label"] for one in columns}
    labels = {one: known[one] for one in used if known[one]}
    first, rest = task.write(chosen, labels, lambda one: labels.get(one, one))
    needed = list(dict.fromkeys([*used, *(name for join in joined for name in join.left)]))
    own = {one["name"] for one in about}
    gateway = isinstance(source, DatabaseLibrary)
    read = viewer.python(library, table, where, about, gateway, [one for one in needed if one in own])
    start, _, body = read.partition("\n\n")
    parts = [f"{start}\n{first}\n", body, *(_joining(join, needed) for join in joined), rest]
    return "\n".join(parts), joined


def _matches(before, other, after, join: Joined) -> tuple[str, str]:
    """How many rows found a match, and a warning if some found several."""
    right = [join.names[name] for name in join.right]
    keys = other[right].drop_duplicates()
    sides = {"left_on": join.left, "right_on": right}
    matched = len(before[join.left].merge(keys, how="inner", **sides))
    said = f"{matched:,} of {len(before):,} rows have a match in {join.table}."
    if len(after) <= (len(before) if join.keep == "left" else matched):
        return said, ""
    return said, (
        f"Some rows match more than one row in {join.table}, so they appear more than once, and totals count them each "
        f"time. There are {len(after):,} rows now, from {len(before):,}."
    )


def run(
    library: str,
    table: str,
    task: str,
    choices: dict | None = None,
    where: list | None = None,
    joins: list | None = None,
) -> dict:
    """Write the code for a task, run it, and return both the code and what a notebook would show."""
    from . import viewer
    from .database import DataError
    from .room import LargeData

    code, joined = write(library, table, task, choices or {}, where, joins)
    *steps, last = ast.parse(code).body
    names: dict = {}
    nothing = f"There are no rows to work with. Remove a filter{', or check how the tables match' if joined else ''}."
    said, several, left = [], [], list(joined)
    with warnings.catch_warnings(record=True) as caught, contextlib.redirect_stdout(sys.stderr):
        warnings.simplefilter("always")
        warnings.simplefilter("error", LargeData)
        try:
            for step in steps:
                before = names.get("table")
                exec(compile(ast.Module([step], []), "<task>", "exec"), names)  # noqa: S102
                if left and ast.unparse(step).startswith("table = table.merge("):
                    words, warning = _matches(before, names["other"], names["table"], left.pop(0))
                    said.append(words)
                    several += [warning] if warning else []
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
                raise DataError(nothing) from None
            raise
    if names["table"].empty:
        raise DataError(nothing)
    notes = list(dict.fromkeys(str(one.message) for one in caught if viewer._ours(one)))
    return {"code": code, "html": shown, "notes": [*notes, *several], "said": " ".join(said)}
