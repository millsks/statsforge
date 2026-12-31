"""Finished reports: describe one once, then save it as Excel, HTML, PDF, PowerPoint or Word.

>>> from statsforge_sas.report import Report
>>> report = Report("Customer activity, 2026", footnotes=["Made-up data"])
>>> report.summary(table, rows=["region", "segment"], values={"amount": ["sum", "mean"]}, subtotals=True)
>>> report.save("activity.xlsx")

Every total is worked out from the data itself, never from other totals. So the mean on the last line is the mean of
all the rows, and not of the lines above it.
"""

import copy
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from datetime import datetime, time
from pathlib import Path

import numpy as np
import pandas as pd

from . import records
from .database import DataError
from .datastep import _find as find_columns
from .formats import ValueFormat, put

# What each statistic is called, and the format it gets when its column has none. None is the column's own.
STATISTICS = {
    "sum": ("Sum", None),
    "mean": ("Mean", None),
    "median": ("Median", None),
    "min": ("Minimum", None),
    "max": ("Maximum", None),
    "std": ("Standard deviation", None),
    "n": ("Count", "comma12."),
    "percent": ("Share of total", "percent8.1"),
}
MISSING = "Missing"
IN_NOTEBOOK = 200  # rows of each table


@dataclass(frozen=True)
class Style:
    """How a team's reports look. ``logo`` is a PNG or JPEG file."""

    color: str = "#1f3440"  # behind headings
    font: str = "Arial"
    logo: str = ""
    logo_text: str = ""  # read aloud in place of the logo
    footnotes: tuple[str, ...] = ()  # on every report, after its own
    chart_colors: tuple[str, ...] = ()  # for charts with several colors, in order
    template: str = ""  # a PowerPoint file to make slides from, with its own colors and fonts
    title_layout: str = ""  # the names of its layouts, if the ones that are picked aren't right
    content_layout: str = ""
    paper: str = "Letter"  # for PDF and Word: Letter or A4

    def __post_init__(self):
        for color in (self.color, *self.chart_colors):
            if not isinstance(color, str) or not re.fullmatch("#[0-9a-fA-F]{6}", color):
                raise ValueError(f"Write the color {color!r} as # and six hexadecimal digits, such as #1f3440.")
        if not self.font.replace(" ", "").replace("-", "").isalnum():
            raise ValueError("Give the name of one font, such as Arial.")
        if self.logo and Path(self.logo).suffix.lower() not in (".png", ".jpg", ".jpeg"):
            raise ValueError("The logo has to be a PNG or JPEG file.")
        if self.template and Path(self.template).suffix.lower() not in (".pptx", ".potx"):
            raise ValueError("The template has to be a PowerPoint file that ends in .pptx or .potx.")
        if self.paper.lower() not in ("letter", "a4"):
            raise ValueError("The paper has to be Letter or A4.")
        if self.logo and not self.logo_text:
            raise ValueError("Say what the logo shows with logo_text, for people who can't see it.")
        object.__setattr__(self, "footnotes", tuple(self.footnotes))
        object.__setattr__(self, "chart_colors", tuple(self.chart_colors))

    @property
    def on_color(self) -> str:
        return readable_on(self.color)


def readable_on(color: str) -> str:
    """Black or white, whichever is easier to read on a color such as #1f3440."""
    parts = [int(color[place : place + 2], 16) / 255 for place in (1, 3, 5)]
    red, green, blue = (part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts)
    light = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    return "#ffffff" if 1.05 / (light + 0.05) >= (light + 0.05) / 0.05 else "#000000"


def _style_folder() -> Path | None:
    team = os.environ.get("STATSFORGE_TEAM_FOLDER")
    return Path(team) / "report-style" if team else None


def save_style(style: Style):
    """Use this style for every report that the team makes from now on. The logo and the template are copied too."""
    folder = _style_folder()
    if folder is None:
        raise DataError("The style is saved in the team folder, so this only works in a Statsforge session.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if style.logo:
            kept = folder / f"logo{Path(style.logo).suffix.lower()}"
            if Path(style.logo).resolve() != kept.resolve():
                shutil.copyfile(style.logo, kept)
            style = replace(style, logo=kept.name)
        if style.template:
            kept = folder / f"template{Path(style.template).suffix.lower()}"
            if Path(style.template).resolve() != kept.resolve():
                shutil.copyfile(style.template, kept)
            style = replace(style, template=kept.name)
        with _finished(folder / "style.json") as new:
            Path(new).write_text(json.dumps(asdict(style), indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as error:
        raise DataError(f"The style can't be saved in the team folder: {error.strerror}.") from error


def team_style() -> Style:
    """The team's style, or the usual one if the team has none."""
    folder = _style_folder()
    try:
        about = json.loads((folder / "style.json").read_text(encoding="utf-8")) if folder else {}
    except FileNotFoundError:
        return Style()
    for name in ("logo", "template"):
        if about.get(name):
            about[name] = str(folder / about[name])
    return Style(**about)


class _finished:
    """A name to write to first, so that nobody ever sees part of a file."""

    def __init__(self, file: Path):
        self.file = Path(file)

    def __enter__(self):
        handle, self.new = tempfile.mkstemp(dir=self.file.parent, prefix=".", suffix=self.file.suffix)
        os.close(handle)
        return self.new

    def __exit__(self, kind, *_):
        if kind is None:
            mask = os.umask(0)
            os.umask(mask)
            os.chmod(self.new, 0o666 & ~mask)
            os.replace(self.new, self.file)
        else:
            os.unlink(self.new)


# --- What every kind of file is made from ------------------------------------------


@dataclass
class Column:
    headings: list  # one text for each line of headings. None continues the one above.
    values: list
    format: str | ValueFormat | None = None
    names_row: bool = False  # its cells are headings for their rows
    row_formats: list | None = None  # one for each row, where a column holds different kinds of numbers

    @property
    def shown(self) -> list[str]:
        """Each value as text."""
        return ["" if value is None else str(value) for value in self._formatted()]

    def _formatted(self):
        if not self.values:
            return []
        if self.row_formats:
            return [
                Column([], [value], kind).shown[0] for value, kind in zip(self.values, self.row_formats, strict=True)
            ]
        if all(value is None for value in self.values):
            return self.values
        plain = pd.Series(self.values, dtype=object).infer_objects()
        if self.format:
            return put(plain, self.format).tolist()
        if pd.api.types.is_bool_dtype(plain.dtype):
            return ["Yes" if value else "No" for value in plain]
        if pd.api.types.is_numeric_dtype(plain.dtype):
            # Whole numbers are shown with every digit, because they may be account numbers.
            best = put(plain, "best12.")
            return [_text(value) if _whole(value) else shown for value, shown in zip(self.values, best, strict=True)]
        return [_text(value) for value in self.values]

    @property
    def numeric(self) -> bool:
        return any(isinstance(value, (int, float)) and not isinstance(value, bool) for value in self.values)


@dataclass
class Table:
    columns: list[Column]
    kinds: list[str]  # of each row: data, subtotal or total
    title: str = ""
    groups: int = 0  # how many of the first columns repeat a value for a run of rows

    @property
    def depth(self) -> int:
        return len(self.columns[0].headings)

    def headings(self) -> list[list[tuple[str, int, int, int]]]:
        """For each line: the text, the column where it starts, and how many columns and lines it covers."""
        lines = []
        for line in range(self.depth):
            found, place = [], 0
            while place < len(self.columns):
                text = self.columns[place].headings[line]
                if text is None:
                    place += 1
                    continue
                above, wide = self.columns[place].headings[:line], 1
                last = line == self.depth - 1 or self.columns[place].names_row
                while (
                    not last
                    and place + wide < len(self.columns)
                    and self.columns[place + wide].headings[line] == text
                    and self.columns[place + wide].headings[:line] == above
                    and not self.columns[place + wide].names_row
                ):
                    wide += 1
                tall = 1
                while line + tall < self.depth and self.columns[place].headings[line + tall] is None:
                    tall += 1
                found.append((text, place, wide, tall))
                place += wide
            lines.append(found)
        return lines


@dataclass
class Text:
    text: str


@dataclass
class Report:
    """A report. Add tables, charts and text, look at it in a notebook, then ``save`` it."""

    title: str
    subtitle: str = ""
    footnotes: list[str] = field(default_factory=list)
    style: Style | None = None  # the team's own, unless one is given

    def __post_init__(self):
        if not self.title:
            raise ValueError("Give the report a title. It names the file for people who use a screen reader.")
        if isinstance(self.footnotes, str):
            self.footnotes = [self.footnotes]
        self.style = self.style or team_style()
        self.parts: list = []  # the name of a sheet, and what goes on it

    @property
    def all_footnotes(self) -> list[str]:
        return [*self.footnotes, *self.style.footnotes]

    def chart(
        self,
        data: pd.DataFrame,
        kind: str,
        x: str,
        y: str = "",
        *,
        by: str = "",
        statistic: str = "sum",
        stacked: bool = False,
        largest_first: bool = False,
        title: str = "",
        description: str = "",
        formats: dict | None = None,
        labels: dict | None = None,
        missing: str | None = MISSING,
        sheet: str = "",
    ):
        """Add a chart. In Excel it's one of Excel's own, so people can change it.

        kind: column, bar, line, pie, scatter, histogram or box. A bar chart lies on its side, which suits long names.
        x, y: the column to group by, and the one to work out. Without ``y``, it counts rows. A scatter chart shows
            every row, and both have to hold numbers. A histogram needs only ``x``. A box plot shows ``y`` for each
            group in ``x``. Those two are pictures, in Excel too.
        by: a column that splits the chart into several colors.
        statistic: what to work out for ``y``, as in ``summary``.
        largest_first: order the groups by size, and not by their own values.
        description: what the chart shows, for people who can't see it. One is written from the numbers otherwise.
        formats, labels, missing: as in ``summary``.
        """
        from .report_chart import make_chart

        options = {"by": by, "statistic": statistic, "stacked": stacked, "largest_first": largest_first}
        options |= {"title": title, "description": description, "missing": missing}
        chart = make_chart(data, kind, x, y, formats=_lower(formats), labels=_lower(labels), **options)
        self.parts.append((sheet or title or self._sheet, chart))
        return self

    def add(self, result, sheet: str = ""):
        """Add everything from a procedure, such as ``procedures.means``. Its tables and charts go on one sheet."""
        first, *rest = result.parts
        if isinstance(first, Table) and not first.title:
            first = replace(first, title=result.title)
        self.parts += [(sheet or result.title, part) for part in (first, *rest)]
        return self

    def text(self, text: str, sheet: str = ""):
        """Add a paragraph."""
        self.parts.append((sheet or self._sheet, Text(text)))
        return self

    @property
    def _sheet(self) -> str:
        return self.parts[-1][0] if self.parts else ""

    def table(
        self,
        data: pd.DataFrame,
        columns: list | None = None,
        *,
        title: str = "",
        formats: dict | None = None,
        labels: dict | None = None,
        totals: list | str = (),
        sheet: str = "",
    ):
        """Add the rows of a table as they are, like PROC PRINT. ``totals`` lists columns to add up on a last line."""
        names = find_columns(data, columns if columns is not None else list(data.columns))
        formats, labels = _lower(formats), _lower(labels)
        added = set(find_columns(data, totals)) if totals else set()
        made = []
        for place, name in enumerate(names):
            values = _plain(data[name])
            if added:
                if name in added:
                    _numbers(data, name)
                    values.append(_plain(pd.Series([data[name].sum(min_count=1)]))[0])
                else:
                    values.append("Total" if place == 0 and not _is_number(data[name]) else None)
            kind = formats.get(str(name).lower())
            if isinstance(kind, ValueFormat) or (added and place == 0 and name not in added and kind):
                # A format that gives words, or that can't show the word Total.
                shown = ["" if text is None else text for text in put(data[name], kind)] + ["Total"] * bool(added)
                values, kind = shown, None
            made.append(Column([labels.get(str(name).lower()) or str(name)], values, kind))
        self.parts.append(
            (sheet or title or self._sheet, Table(made, ["data"] * len(data) + ["total"] * bool(added), title))
        )
        return self

    def summary(
        self,
        data: pd.DataFrame,
        rows: list | str = (),
        values: dict | None = None,
        *,
        columns: list | str = (),
        count: str = "",
        title: str = "",
        formats: dict | None = None,
        labels: dict | None = None,
        subtotals: bool = False,
        total: bool = True,
        missing: str | None = MISSING,
        sheet: str = "",
    ):
        """Add totals for groups of rows, like PROC REPORT and PROC TABULATE.

        rows, columns: the columns to group by, down the side and across the top. Groups come in the order of their
            values. With a format, rows that look the same are one group, as in SAS.
        values: what to work out, such as ``{"amount": ["sum", "mean"], "flagged": "sum"}``. It can be sum, mean,
            median, min, max, std, n or percent. Missing values are left out, as in SAS.
        count: a heading for a column with the number of rows.
        formats, labels: by column. For one statistic, use a pair, such as ``{("amount", "mean"): "Average"}``.
        subtotals: add a line after each group of the first ``rows`` columns.
        missing: what to call the group of rows whose value is missing. None leaves those rows out, as SAS does.
        """
        table = summarize(
            data,
            rows,
            values,
            columns=columns,
            count=count,
            title=title,
            formats=formats,
            labels=labels,
            subtotals=subtotals,
            total=total,
            missing=missing,
        )
        self.parts.append((sheet or title or self._sheet, table))
        return self

    def save(self, file: str | Path) -> Path:
        """Save the report. The end of the name decides what it is: .xlsx, .html, .pdf, .pptx or .docx."""
        file = Path(file)
        if not self.parts:
            raise ValueError("The report is empty. Add a table first.")
        writers: dict[str, Callable] = {".xlsx": _to_excel, ".html": _to_html, ".pdf": _to_pdf}
        writers |= {".pptx": _to_powerpoint, ".docx": _to_word}
        if file.suffix.lower() not in writers:
            raise ValueError(f"The name has to end in one of {', '.join(writers)}.")
        if os.environ.get("STATSFORGE_REPEAT"):  # the first run's file stays, and this one goes with the run
            file = Path.home() / "repeated" / file.name
            file.parent.mkdir(parents=True, exist_ok=True)
        with _finished(file) as new:
            writers[file.suffix.lower()](_storable(self), new)
        records.report_saved(file)
        return file

    def _repr_html_(self) -> str:
        from .report_html import notebook

        return notebook(self, IN_NOTEBOOK)


def _storable(thing):
    """The same without characters that files can't hold, such as a bell. Excel would call the file damaged."""
    if isinstance(thing, str):
        return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", thing)
    if isinstance(thing, list | tuple):
        return type(thing)(map(_storable, thing))
    if is_dataclass(thing) and type(thing).__module__.startswith("statsforge_sas.report"):
        made = copy.copy(thing)
        for name, value in vars(thing).items():
            object.__setattr__(made, name, _storable(value))
        return made
    return thing


def _to_excel(report, file):
    from .report_excel import write

    write(report, file)


def _to_word(report, file):
    from .report_word import write

    write(report, file)


def _to_pdf(report, file):
    from .report_pdf import write

    write(report, file)


def _to_powerpoint(report, file):
    from .report_powerpoint import write

    write(report, file)


def _to_html(report, file):
    from .report_html import page

    Path(file).write_text(page(report), encoding="utf-8")


# --- Working out a summary -----------------------------------------------------------


def summarize(data, rows, values, *, columns, count, title, formats, labels, subtotals, total, missing) -> Table:
    """The table for ``Report.summary``."""
    rows = find_columns(data, rows) if len(rows) else []
    columns = find_columns(data, columns) if len(columns) else []
    if set(rows) & set(columns):
        raise ValueError("A column can be in rows or in columns, not both.")
    wanted = [
        (find_columns(data, name)[0], one)
        for name, found in (values or {}).items()
        for one in ([found] if isinstance(found, str) else found)
    ]
    if not wanted and not count:
        raise ValueError("Say what to work out with values, or give a heading for the number of rows with count.")
    for name, one in wanted:
        if one not in STATISTICS:
            raise ValueError(f"{one!r} isn't one of {', '.join(STATISTICS)}.")
        if one != "n":
            _numbers(data, name)
    formats, labels = _lower(formats), _lower(labels)
    keys = {name: _Group(data[name], formats.get(str(name).lower()), missing) for name in [*rows, *columns]}
    work = pd.DataFrame({f"key{place}": keys[name].codes for place, name in enumerate(keys)}, index=range(len(data)))
    for place, name in enumerate(dict.fromkeys(name for name, _ in wanted)):
        work[f"value{place}"] = data[name].to_numpy()
    kept = (work[[f"key{place}" for place in range(len(keys))]] >= 0).all(axis=1)
    work = work[kept]

    down = [f"key{place}" for place in range(len(rows))]
    across = [f"key{place + len(rows)}" for place in range(len(columns))]
    source = {name: f"value{place}" for place, name in enumerate(dict.fromkeys(name for name, _ in wanted))}
    whole = {column: work[column].sum(min_count=1) for name, column in source.items() if (name, "percent") in wanted}

    # Lines: the first ``size`` keys of the group, and what kind of line it is.
    lines = [(tuple(key), "data") for key in _distinct(work, down)] if rows else [((), "total")] if len(work) else []
    if subtotals and len(rows) > 1:
        lines = _with_subtotals(lines, len(rows))
    if total and rows and lines:
        lines.append(((), "total"))
    sides = [tuple(key) for key in _distinct(work, across)] if columns else [()]
    if columns and total:
        sides.append(())

    found: dict[tuple, pd.DataFrame] = {}
    for size in {len(key) for key, _ in lines}:
        for side in {len(key) for key in sides}:
            by = [*down[:size], *across[:side]]
            found[size, side] = _statistics(work, by, source, wanted, whole, bool(count))

    depth = len(columns) + (2 if wanted else 1)  # a statistic has its column's name above it
    made = [
        Column(
            [
                labels.get(str(name).lower()) or str(name),
                *[None] * (depth - 1),
            ],
            [
                keys[name].names[key[place]] if len(key) > place else _line_name(place, key, kind, keys, rows)
                for key, kind in lines
            ],
            names_row=True,
        )
        for place, name in enumerate(rows)
    ]
    for side in sides:
        top = [keys[name].names[side[place]] for place, name in enumerate(columns)] if side else []
        top = top or (["Total", *[None] * (len(columns) - 1)] if columns else [])
        cells = ([((None, None), count, "comma12.")] if count else []) + [
            ((name, one), *_look(name, one, formats, labels)) for name, one in wanted
        ]
        for which, heading, kind in cells:
            below = heading if isinstance(heading, list) else [heading, *([None] if wanted else [])]
            results = [found[len(key), len(side)].get(which, {}).get((*key, *side)) for key, _ in lines]
            made.append(Column([*top, *below], [None if value != value else value for value in results], kind))
    table = Table(made, [kind for _, kind in lines], title, max(0, len(rows) - 1))
    for line in reversed(range(1, table.depth)):
        if all(column.headings[line] is None for column in made):
            for column in made:
                del column.headings[line]
    return table


class _Group:
    """The groups in one column. ``codes`` are -1 for rows that are left out."""

    def __init__(self, values: pd.Series, kind, missing: str | None):
        if kind and not isinstance(values.dtype, pd.CategoricalDtype):
            shown = put(values, kind)
            blank = shown.isna() | (shown == "")
        else:
            shown, blank = values, values.isna() | (values.astype(object) == "")
        if isinstance(values.dtype, pd.CategoricalDtype):
            order = values.cat.codes
        else:
            known = sorted(set(values[~values.isna()]))
            places = {value: place for place, value in enumerate(known)}
            order = values.map(places).astype(float).fillna(-1)
        texts = shown.astype(object).map(_text).where(~blank, None)
        # Each text goes where its smallest value is, and missing goes first.
        first = pd.Series(order.to_numpy(float)).groupby(texts.to_numpy(object)).min().sort_values(kind="stable")
        self.names = ([missing] if missing is not None and blank.any() else []) + list(first.index)
        codes = {name: place for place, name in enumerate(first.index, start=len(self.names) - len(first))}
        self.codes = np.array(
            [
                codes[text] if not gone else 0 if missing is not None else -1
                for text, gone in zip(texts, blank, strict=True)
            ],
            dtype=int,
        )


def _distinct(work, by) -> list:
    return sorted(set(zip(*(work[name].tolist() for name in by), strict=True)))


def _with_subtotals(lines, size) -> list:
    """After the last line of each group, one for the group. Groups inside groups come first."""
    made = []
    for place, (key, kind) in enumerate(lines):
        made.append((key, kind))
        after = lines[place + 1][0] if place + 1 < len(lines) else ()
        made += [(key[:part], "subtotal") for part in range(size - 1, 0, -1) if after[:part] != key[:part]]
    return made


def _line_name(place, key, kind, keys, rows) -> str:
    """The name of a line for a whole group, in the first column where it has no value of its own."""
    if place != len(key):
        return ""
    return "Total" if kind == "total" else f"{keys[rows[place - 1]].names[key[-1]]} total"


def _statistics(work, by, source, wanted, whole, count) -> dict:
    """For each statistic, the result for each group."""
    if by:
        groups = work.groupby(by, sort=False)
    elif len(work):
        groups = work.groupby(np.zeros(len(work), int))
    else:
        return {}

    def results(found) -> dict:
        found = found.astype(object)
        return {(key if isinstance(key, tuple) else (key,)) if by else (): value for key, value in found.items()}

    made = {}
    if count:
        made[None, None] = results(groups.size())
    for name, one in wanted:
        column = groups[source[name]]
        if one == "sum":
            found = column.sum(min_count=1)
        elif one == "n":
            found = column.count()
        elif one == "percent":
            found = column.sum(min_count=1) / (whole[source[name]] or float("nan"))
        else:
            found = getattr(column, one)()
        made[name, one] = results(found)
    return made


def _look(name, one, formats, labels) -> tuple:
    """The headings and the format for one statistic."""
    word, usual = STATISTICS[one]
    kind = formats.get((str(name).lower(), one)) or usual or formats.get(str(name).lower())
    if not kind and one in ("mean", "median", "std"):
        kind = "comma20.2"
    if isinstance(kind, ValueFormat):
        raise ValueError(f"The format for {name} gives words, so it can't show its {word.lower()}.")
    if own := labels.get((str(name).lower(), one)):
        return [own, None], kind
    return [labels.get(str(name).lower()) or str(name), word], kind


# --- Values ---------------------------------------------------------------------------


def _lower(names: dict | None) -> dict:
    """Names ignore capital letters, as in SAS."""
    return {
        (str(name[0]).lower(), name[1]) if isinstance(name, tuple) else str(name).lower(): value
        for name, value in (names or {}).items()
    }


def _is_number(values: pd.Series) -> bool:
    return pd.api.types.is_numeric_dtype(values.dtype) and not pd.api.types.is_bool_dtype(values.dtype)


def _numbers(data, name):
    if not pd.api.types.is_numeric_dtype(data[name].dtype):
        raise TypeError(f"{name} has to hold numbers.")


def _plain(values: pd.Series) -> list:
    """Ordinary Python values, with None for everything that is missing."""
    found = values.astype(object).where(values.notna(), None).tolist()
    found = [value.item() if isinstance(value, np.generic) else value for value in found]
    return [None if isinstance(value, float) and value != value else value for value in found]


def _whole(value) -> bool:
    if isinstance(value, float):
        return value.is_integer() and abs(value) < 2**53
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value) -> str:
    """A value without a format."""
    if value is None or value is pd.NaT or (isinstance(value, float) and value != value):
        return ""
    if isinstance(value, datetime):
        return value.isoformat(" ", "seconds" if value.time() != time() else "auto").removesuffix(" 00:00:00")
    if _whole(value):
        return str(int(value))
    return str(value)
