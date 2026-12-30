"""Charts in reports: what one holds, and a picture of it. Excel draws its own from the same numbers."""

import io
import logging
import math
from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd

from .datastep import _find as find_columns
from .formats import ValueFormat, _parse, put
from .report import STATISTICS, Column, Table, _Group, _numbers, _plain, summarize

KINDS = ("column", "bar", "line", "pie", "scatter")
DRAWN = ("histogram", "box")  # pictures in every format
# Neighbors in this order look different to people with any common kind of color blindness. For scatter charts, where
# any two can meet, that holds for the first three.
COLORS = ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647")
MOST_GROUPS = {"column": 40, "bar": 60, "line": 5000, "pie": 8}
MOST_LISTED = 200  # points of a scatter chart that are also listed below it
INK, SOFT, GRID = "#1c2830", "#48545b", "#d5d8d6"


@dataclass
class Series:
    name: str
    values: list
    places: list = field(default_factory=list)  # along the bottom, for a scatter chart


@dataclass
class Chart:
    kind: str
    title: str
    x_name: str
    y_name: str
    groups: list  # text, or dates for a line over time
    series: list[Series]
    x_format: str | None = None
    y_format: str | None = None
    stacked: bool = False
    description: str = ""
    note: str = ""

    @property
    def over_time(self) -> bool:
        return bool(self.groups) and isinstance(self.groups[0], date)

    def colors(self, style) -> list[str]:
        """One color is the team's own. Several come from a set that people can tell apart."""
        several = len(self.groups) if self.kind == "pie" else len(self.series)
        if several == 1:
            return [style.color]
        # A team that chose too few gets the usual ones, or some parts of the chart would be missing.
        return list(style.chart_colors if len(style.chart_colors) >= several else COLORS)[:several]

    def shown(self, values) -> list[str]:
        return Column([], list(values), self.y_format).shown

    def table(self) -> Table:
        """The numbers behind it."""
        if self.kind != "scatter":
            columns = [
                Column([self.x_name], list(self.groups), self.x_format if self.over_time else None, names_row=True)
            ]
            columns += [Column([one.name], list(one.values), self.y_format) for one in self.series]
            return Table(columns, ["data"] * len(self.groups), self.title)
        columns = [
            Column([self.x_name], [place for one in self.series for place in one.places], self.x_format),
            Column([self.y_name], [value for one in self.series for value in one.values], self.y_format),
        ]
        if len(self.series) > 1:
            columns.insert(0, Column(["Group"], [one.name for one in self.series for _ in one.values], names_row=True))
        return Table(columns, ["data"] * len(columns[-1].values), self.title)


def make_chart(
    data, kind, x, y, *, by, statistic, stacked, largest_first, title, description, formats, labels, missing
):
    if kind in DRAWN:
        return _drawn(
            data, kind, x, y, by, statistic, stacked, largest_first, title, description, formats, labels, missing
        )
    if kind not in KINDS:
        raise ValueError(f"The kind of chart is {', '.join([*KINDS, *DRAWN[:-1]])} or {DRAWN[-1]}.")
    if stacked and kind not in ("column", "bar"):
        raise ValueError("Only column and bar charts can be stacked.")
    x = find_columns(data, x)[0]
    y = find_columns(data, y)[0] if y else ""
    by = find_columns(data, by)[0] if by else ""

    def named(name) -> str:
        return labels.get(str(name).lower()) or str(name)

    def format_of(name):
        return formats.get(str(name).lower())

    if kind == "scatter":
        chart = _scatter(data, x, y, by, named, format_of, missing)
    else:
        chart = _groups(data, kind, x, y, by, statistic, formats, labels, missing, named)
    chart.title, chart.stacked = title, stacked
    if largest_first:
        if kind == "scatter" or chart.over_time:
            raise ValueError("Only groups can be ordered by size.")
        sizes = [sum(one.values[place] or 0 for one in chart.series) for place in range(len(chart.groups))]
        order = sorted(range(len(sizes)), key=lambda place: -sizes[place])
        chart.groups = [chart.groups[place] for place in order]
        for one in chart.series:
            one.values = [one.values[place] for place in order]
    _check(chart)
    chart.description = description or _describe(chart, named(by) if by else "")
    return chart


def _drawn(data, kind, x, y, by, statistic, stacked, largest_first, title, description, formats, labels, missing):
    from .report_plots import box, histogram

    if by or stacked or largest_first or statistic != "sum":
        raise ValueError(
            f"A {kind} chart shows every value, so it doesn't take by, statistic, stacked or largest_first."
        )
    options = {"title": title, "description": description, "formats": formats, "labels": labels}
    if kind == "histogram":
        if y:
            raise ValueError("A histogram needs only a column for x.")
        return histogram(data, x, normal=False, **options)
    if not y:
        raise ValueError("A box plot needs a column of groups for x, and one of numbers for y.")
    return box(data, y, x, missing=missing, **options)


def _groups(data, kind, x, y, by, statistic, formats, labels, missing, named) -> Chart:
    x_format = formats.get(str(x).lower())
    over_time = kind == "line" and not x_format and _holds_dates(data[x])
    note = ""
    if over_time and (gone := int(data[x].isna().sum())):  # there's no place for them on a line over time
        data = data[data[x].notna()]
        note = f"{_rows(gone)} without a value for {named(x)}."
    if y and statistic not in STATISTICS:
        raise ValueError(f"{statistic!r} isn't one of {', '.join(STATISTICS)}.")
    count = "" if y else "Number of rows"
    options = {"count": count, "formats": formats, "labels": labels, "missing": missing, "title": ""}
    values = {y: statistic} if y else None
    made = summarize(data, [x], values, columns=[by] if by else [], subtotals=False, total=False, **options)
    first, rest = made.columns[0], made.columns[1:]
    word = STATISTICS[statistic][0]
    y_name = labels.get((str(y).lower(), statistic)) or f"{named(y)} ({word.lower()})" if y else count
    groups = [datetime.fromisoformat(text) for text in first.values] if over_time else list(first.values)
    if over_time and all(value.time() == datetime.min.time() for value in groups):
        groups = [value.date() for value in groups]
    series = [Series(str(column.headings[0]) if by else y_name, list(column.values)) for column in rest]
    y_format = next((column.format for column in rest), None)
    return Chart(kind, "", named(x), y_name, groups, series, None, y_format, note=note)


def _scatter(data, x, y, by, named, format_of, missing) -> Chart:
    if not y:
        raise ValueError("A scatter chart needs a column for x and one for y.")
    _numbers(data, x)
    _numbers(data, y)
    formats = [format_of(name) for name in (x, y)]
    if any(isinstance(one, ValueFormat) for one in formats):
        raise ValueError("A scatter chart shows numbers, so its formats can't give words.")
    kept = data[data[x].notna() & data[y].notna()]
    gone = len(data) - len(kept)
    note = f"{_rows(gone)} with a missing value." if gone else ""
    if by:
        groups = _Group(kept[by], format_of(by), missing)
        parts = [(name, kept[groups.codes == code]) for code, name in enumerate(groups.names)]
    else:
        parts = [(named(y), kept)]
    series = [Series(name, _plain(rows[y]), _plain(rows[x])) for name, rows in parts]
    return Chart("scatter", "", named(x), named(y), [], series, *formats, note=note)


def _rows(gone: int) -> str:
    return f"Leaves out {gone:,} {'row' if gone == 1 else 'rows'}"


def _holds_dates(values: pd.Series) -> bool:
    if pd.api.types.is_datetime64_any_dtype(values.dtype):
        return True
    present = values.dropna()
    return len(present) > 0 and all(isinstance(value, date) for value in present)


def _check(chart):
    if not chart.series or not any(value is not None for one in chart.series for value in one.values):
        raise ValueError("There is nothing to draw.")
    if chart.kind == "pie":
        if len(chart.series) > 1:
            raise ValueError("A pie chart shows one set of numbers, so it can't use by.")
        if any(value is not None and value < 0 for value in chart.series[0].values):
            raise ValueError("A pie chart can't show numbers below zero. Use a bar chart.")
    if len(chart.groups) > MOST_GROUPS.get(chart.kind, math.inf):
        raise ValueError(
            f"A {chart.kind} chart can show up to {MOST_GROUPS[chart.kind]} groups, and there are "
            f"{len(chart.groups):,}. Make fewer groups, for example with a format."
        )
    if len(chart.series) > len(COLORS):
        raise ValueError(
            f"A chart can show up to {len(COLORS)} colors, and there are {len(chart.series)}. Make fewer groups."
        )
    if chart.stacked and any(value is not None and value < 0 for one in chart.series for value in one.values):
        raise ValueError("A stacked chart can't show numbers below zero.")


def _describe(chart, by: str) -> str:
    """The main facts, in words."""
    name = {"bar": "Bar", "pie": "Pie", "line": "Line", "column": "Column", "scatter": "Scatter"}[chart.kind]
    if chart.kind == "scatter":
        places = [place for one in chart.series for place in one.places]
        values = [value for one in chart.series for value in one.values]
        across, up = (
            Column([], [min(places), max(places)], chart.x_format).shown,
            chart.shown([min(values), max(values)]),
        )
        split = f", by {by}" if by else ""
        return (
            f"{name} chart of {chart.y_name} against {chart.x_name}{split}, with {len(values):,} points. "
            f"{chart.x_name} runs from {across[0]} to {across[1]}, and {chart.y_name} from {up[0]} to {up[1]}."
        )
    names = Column([], list(chart.groups)).shown
    found = [
        (value, f"{names[place]}, {one.name}" if by else names[place])
        for one in chart.series
        for place, value in enumerate(one.values)
        if value is not None
    ]
    split = f" and {by}" if by else ""
    text = f"{name} chart of {chart.y_name} by {chart.x_name}{split}."
    if len(found) == 1:
        return f"{text} {found[0][1]} is {chart.shown([found[0][0]])[0]}."
    high, low = max(found, key=lambda item: item[0]), min(found, key=lambda item: item[0])
    shown = chart.shown([high[0], low[0]])
    return f"{text} The highest is {high[1]}, at {shown[0]}. The lowest is {low[1]}, at {shown[1]}."


# --- The picture ---------------------------------------------------------------------


def picture(chart: Chart, style, kind: str = "svg") -> bytes:
    """An SVG or PNG file, without the title."""
    import matplotlib
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.backends.backend_svg import FigureCanvasSVG
    from matplotlib.figure import Figure

    logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)  # the team's font may not be installed here
    tall = max(2.2, 0.32 * len(chart.groups) * (1 if chart.stacked else max(1, len(chart.series) * 0.6)) + 1)
    size = getattr(chart, "size", None) or ((8, min(16, tall)) if chart.kind == "bar" else (8, 4.2))
    settings = {
        "font.family": [style.font, "Arial", "Liberation Sans", "DejaVu Sans"],
        "font.size": 10,
        "text.color": INK,
        "axes.labelcolor": SOFT,
        "axes.edgecolor": SOFT,
        "xtick.color": SOFT,
        "ytick.color": SOFT,
        "xtick.labelcolor": INK,
        "ytick.labelcolor": INK,
        "axes.unicode_minus": False,
        "text.parse_math": False,  # a dollar sign is only a dollar sign
        "svg.hashsalt": "statsforge",  # the same numbers give the same file
    }
    with matplotlib.rc_context(settings):
        figure = Figure(figsize=size, layout="constrained")
        (FigureCanvasSVG if kind == "svg" else FigureCanvasAgg)(figure)
        if draw := getattr(chart, "draw", None):
            draw(figure, style.color)
            return _saved(figure, kind)
        axes = figure.add_subplot()
        {"pie": _pie, "scatter": _points, "line": _lines}.get(chart.kind, _bars)(chart, axes, chart.colors(style))
        if chart.kind != "pie":
            _finish(chart, figure, axes)
        return _saved(figure, kind)


def _saved(figure, kind: str) -> bytes:
    file = io.BytesIO()
    options = {"metadata": {"Date": None}} if kind == "svg" else {"dpi": 200}
    figure.savefig(file, format=kind, **options)
    return file.getvalue()


def _bars(chart, axes, colors):
    side, places = chart.kind == "bar", range(len(chart.groups))
    wide = 0.72 if chart.stacked or len(chart.series) == 1 else 0.8 / len(chart.series)
    below = [0.0] * len(chart.groups)
    for number, (one, color) in enumerate(zip(chart.series, colors, strict=False)):
        values = [value or 0 for value in one.values]
        shift = 0 if chart.stacked else (number - (len(chart.series) - 1) / 2) * wide
        options = {"color": color, "label": one.name, "edgecolor": "white", "linewidth": 1}
        options["left" if side else "bottom"] = below if chart.stacked else 0
        drawn = (axes.barh if side else axes.bar)([place + shift for place in places], values, wide, **options)
        if chart.stacked:
            below = [start + value for start, value in zip(below, values, strict=True)]
        elif len(chart.series) == 1 and len(chart.groups) <= 12:  # more than that would be hard to read
            shown = [
                "" if value is None else text for value, text in zip(one.values, chart.shown(one.values), strict=True)
            ]
            axes.bar_label(drawn, shown, padding=3, fontsize=9)
            axes.margins(**{"x" if side else "y": 0.12})
    names = [_short(name) for name in chart.groups]
    if side:
        axes.set_yticks(places, names)
        axes.invert_yaxis()
        axes.axvline(0, color=SOFT, linewidth=0.8)
    else:
        crowded = sum(len(name) + 2 for name in names) > 95
        axes.set_xticks(places, names, rotation=40 if crowded else 0, ha="right" if crowded else "center")
        axes.axhline(0, color=SOFT, linewidth=0.8)


def _lines(chart, axes, colors):
    from matplotlib import dates

    places = chart.groups if chart.over_time else range(len(chart.groups))
    for one, color in zip(chart.series, colors, strict=False):
        values = [math.nan if value is None else value for value in one.values]
        few = len(values) <= 40
        # A point between two gaps has no line, so it would vanish without a dot.
        axes.plot(places, values, color=color, linewidth=2, label=one.name, marker="o" if few else None, markersize=4.5)
        if not few:
            alone = [
                place
                for place, value in enumerate(values)
                if value == value
                and all(not 0 <= near < len(values) or values[near] != values[near] for near in (place - 1, place + 1))
            ]
            axes.plot([places[place] for place in alone], [values[place] for place in alone], ".", color=color)
    if chart.over_time:
        finder = dates.AutoDateLocator(maxticks=9)
        axes.xaxis.set_major_locator(finder)
        axes.xaxis.set_major_formatter(dates.ConciseDateFormatter(finder))
        return
    step = max(1, math.ceil(sum(len(_short(name)) + 2 for name in chart.groups) / 95))
    axes.set_xticks(list(places)[::step], [_short(name) for name in chart.groups[::step]])


def _points(chart, axes, colors):
    many = sum(len(one.values) for one in chart.series) > 500
    for one, color, marker in zip(chart.series, colors, "os^DvPX*", strict=False):
        options = {"s": 12 if many else 32, "alpha": 0.5 if many else 0.85, "linewidths": 0.4, "edgecolors": "white"}
        axes.scatter(one.places, one.values, color=color, label=one.name, marker=marker, **options)
    axes.grid(axis="x", color=GRID, linewidth=0.6)
    axes.xaxis.set_major_formatter(_ticks(axes.xaxis, chart.x_format))


def _pie(chart, axes, colors):
    values = [value or 0 for value in chart.series[0].values]
    total, shown = sum(values), chart.shown(values)
    if not total:
        raise ValueError("A pie chart needs a number above zero.")
    parts, _ = axes.pie(
        values, colors=colors, startangle=90, counterclock=False, wedgeprops={"edgecolor": "white", "linewidth": 2}
    )
    names = [
        f"{_short(name)}: {text} ({value / total:.0%})"
        for name, text, value in zip(chart.groups, shown, values, strict=True)
    ]
    axes.legend(parts, names, loc="center left", bbox_to_anchor=(1.02, 0.5), frameon=False)


def _finish(chart, figure, axes):
    side = chart.kind == "bar"
    for edge in ("top", "right", "bottom" if side else "left"):
        axes.spines[edge].set_visible(False)
    axes.set_axisbelow(True)
    axes.grid(axis="x" if side else "y", color=GRID, linewidth=0.6)
    axes.tick_params(length=0)
    along, up = (axes.yaxis, axes.xaxis) if side else (axes.xaxis, axes.yaxis)
    along.set_label_text(chart.x_name)
    up.set_label_text(chart.y_name)
    up.set_major_formatter(_ticks(up, chart.y_format))
    if len(chart.series) > 1:
        figure.legend(loc="outside upper left", ncols=min(4, len(chart.series)), frameon=False)


def _ticks(axis, name):
    """The chart's own format, without decimals that are all zero."""

    def show(value, _):
        whole = all(abs(tick - round(tick)) < 1e-9 for tick in axis.get_majorticklocs())
        text = name or "comma20.2"
        kind, width, decimals = _parse(text)
        if decimals and whole and kind not in ("PERCENT", "PERCENTN"):
            text = f"{kind}{width or ''}."
        return put(pd.Series([0.0 if abs(value) < 1e-12 else float(value)]), text)[0] or ""

    return show


def _short(name) -> str:
    text = Column([], [name]).shown[0]
    return text if len(text) <= 32 else text[:31] + "…"
