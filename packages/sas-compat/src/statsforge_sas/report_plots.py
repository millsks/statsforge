"""Statistical charts for reports: histograms, box plots, and the diagnostics of a model.

Excel and PowerPoint have no such charts of their own that work everywhere, so these are pictures in every format.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .datastep import _find as find_columns
from .formats import ValueFormat
from .report import Column, Table, _Group, _numbers
from .report_chart import GRID, INK, SOFT, Chart, _rows, _short, _ticks

MOST_POINTS = 5000  # as in SAS, where a scatter plot with more is left out
MOST_BOXES = 40


@dataclass
class Drawing(Chart):
    """A chart that only this file knows how to draw. ``draw`` gets a figure and the team's color."""

    draw: Callable | None = None
    size: tuple = (8, 4.2)
    numbers: Table | None = None

    def table(self) -> Table | None:
        return self.numbers


def make(kind, title, draw, description, size=(8, 4.2), numbers=None, note="") -> Drawing:
    return Drawing(
        kind, title, "", "", [], [], description=description, note=note, draw=draw, size=size, numbers=numbers
    )


def numbers_in(data: pd.DataFrame, name) -> np.ndarray:
    """A column as ordinary numbers, with nan where one is missing."""
    _numbers(data, name)
    return data[name].to_numpy(dtype=float, na_value=math.nan)


def percentile(ordered: np.ndarray, share: float) -> float:
    """PCTLDEF=5, which SAS uses unless told otherwise. ``ordered`` is sorted and has nothing missing."""
    if not len(ordered):
        return math.nan
    place = len(ordered) * share
    whole = math.floor(place + 1e-9)
    if place - whole > 1e-9:
        return float(ordered[whole])
    return float((ordered[max(whole - 1, 0)] + ordered[min(whole, len(ordered) - 1)]) / 2)


# --- Histograms and box plots ------------------------------------------------------------


def histogram(data, x, *, normal=True, title="", description="", formats=None, labels=None) -> Drawing:
    x = find_columns(data, x)[0]
    name = (labels or {}).get(str(x).lower()) or str(x)
    kind = _number_format(formats, x)
    values = numbers_in(data, x)
    present = np.sort(values[~np.isnan(values)])
    if not len(present):
        raise ValueError("There is nothing to draw.")
    edges = _edges(present)
    counts, _ = np.histogram(present, edges)
    shares = counts / len(present)
    mean, std = present.mean(), present.std(ddof=1) if len(present) > 1 else 0.0
    curve = normal and std > 0

    def draw(figure, color):
        axes = figure.add_subplot()
        wide = edges[1] - edges[0]
        axes.bar(edges[:-1], shares * 100, wide, align="edge", color=color, edgecolor="white", linewidth=1)
        if curve:
            along = np.linspace(min(edges[0], mean - 3 * std), max(edges[-1], mean + 3 * std), 300)
            height = np.exp(-(((along - mean) / std) ** 2) / 2) / (std * math.sqrt(2 * math.pi)) * wide * 100
            axes.plot(along, height, color=INK, linewidth=1.6, label="Normal curve with the same mean and spread")
            figure.legend(loc="outside upper left", frameon=False)
        finish(axes, name, "Percent")
        axes.xaxis.set_major_formatter(_ticks(axes.xaxis, kind))

    gone = len(values) - len(present)
    most = int(counts.argmax())
    ends = Column([], [float(present[0]), float(present[-1]), float(edges[most]), float(edges[most + 1])], kind).shown
    said = (
        f"Histogram of {name}, with {len(present):,} values from {ends[0]} to {ends[1]}. The tallest bar is from "
        f"{ends[2]} to {ends[3]}, with {shares[most]:.1%} of them."
    )
    listed = Table(
        [
            Column(["From"], edges[:-1].tolist(), kind),
            Column(["To, not included"], edges[1:].tolist(), kind),
            Column(["Count"], counts.tolist(), "comma12."),
            Column(["Share"], shares.tolist(), "percent8.1"),
        ],
        ["data"] * len(counts),
        title,
    )
    note = f"{_rows(gone)} without a value for {name}." if gone else ""
    return make("histogram", title, draw, description or said, numbers=listed, note=note)


def _edges(ordered) -> np.ndarray:
    """Bars of a round width, that start at a round number."""
    low, high = float(ordered[0]), float(ordered[-1])
    if high == low:
        wide = abs(low) * 0.1 or 1.0
        return np.array([low - wide / 2, low + wide / 2])
    wanted = (high - low) / min(60, math.ceil((2 * len(ordered)) ** (1 / 3) * 1.6))
    scale = 10 ** math.floor(math.log10(wanted))
    wide = next(step * scale for step in (1, 2, 2.5, 5, 10) if step * scale >= wanted * (1 - 1e-9))
    first = math.floor(low / wide + 1e-9)
    count = math.floor(high / wide + 1e-9) - first + 1
    return np.round(np.arange(first, first + count + 1) * wide, 12)


def box(data, y, by="", *, title="", description="", formats=None, labels=None, missing="Missing") -> Drawing:
    y = find_columns(data, y)[0]
    by = find_columns(data, by)[0] if by else ""

    def named(name):
        return (labels or {}).get(str(name).lower()) or str(name)

    kind, values = _number_format(formats, y), numbers_in(data, y)
    present = ~np.isnan(values)
    if by:
        groups = _Group(data[by], (formats or {}).get(str(by).lower()), missing)
        parts = [(name, values[present & (groups.codes == code)]) for code, name in enumerate(groups.names)]
        parts = [(name, part) for name, part in parts if len(part)]
    else:
        parts = [(named(y), values[present])]
    if not parts or not present.any():
        raise ValueError("There is nothing to draw.")
    if len(parts) > MOST_BOXES:
        raise ValueError(f"A box plot can show up to {MOST_BOXES} groups, and there are {len(parts):,}.")
    boxes = [_box(_short(name), np.sort(part)) for name, part in parts]

    def draw(figure, color):
        axes = figure.add_subplot()
        axes.bxp(
            boxes,
            showmeans=True,
            patch_artist=True,
            widths=0.5,
            boxprops={"facecolor": color + "33", "edgecolor": color, "linewidth": 1.4},
            medianprops={"color": INK, "linewidth": 2},
            whiskerprops={"color": color, "linewidth": 1.4},
            capprops={"color": color, "linewidth": 1.4},
            meanprops={"marker": "D", "markerfacecolor": INK, "markeredgecolor": "white", "markersize": 6},
            flierprops={"marker": "o", "markerfacecolor": "none", "markeredgecolor": color, "markersize": 4},
        )
        finish(axes, named(by) if by else "", named(y))
        axes.yaxis.set_major_formatter(_ticks(axes.yaxis, kind))
        if sum(len(one["label"]) + 2 for one in boxes) > 95:
            axes.tick_params(axis="x", rotation=40)

    middle = [one["med"] for one in boxes]
    shown = Column([], middle, kind).shown
    if len(boxes) == 1:
        ends = Column([], [boxes[0]["q1"], boxes[0]["q3"]], kind).shown
        said = (
            f"Box plot of {named(y)}. The median is {shown[0]}, and half of the values are from {ends[0]} to {ends[1]}."
        )
    else:
        high, low = int(np.argmax(middle)), int(np.argmin(middle))
        said = (
            f"Box plot of {named(y)} by {named(by)}. The highest median is {parts[high][0]}, at {shown[high]}. "
            f"The lowest is {parts[low][0]}, at {shown[low]}."
        )
    said += f" {sum(len(one['fliers']) for one in boxes):,} values are far from the rest."
    measures = [("Minimum", "low"), ("Lower quartile", "q1"), ("Median", "med"), ("Mean", "mean")]
    measures += [("Upper quartile", "q3"), ("Maximum", "high")]
    listed = Table(
        [
            Column([named(by) if by else "Column"], [str(name) for name, _ in parts], names_row=True),
            Column(["Count"], [len(part) for _, part in parts], "comma12."),
            *(Column([text], [one[key] for one in boxes], kind) for text, key in measures),
        ],
        ["data"] * len(boxes),
        title,
    )
    note = "The line in a box is the median, and the diamond is the mean."
    if gone := int((~present).sum()):
        note += f" {_rows(gone)} without a value for {named(y)}."
    return make("box", title, draw, description or said, numbers=listed, note=note)


def _box(label, ordered) -> dict:
    q1, q3 = percentile(ordered, 0.25), percentile(ordered, 0.75)
    reach = 1.5 * (q3 - q1)
    inside = ordered[(ordered >= q1 - reach) & (ordered <= q3 + reach)]
    return {
        "label": label,
        "q1": q1,
        "med": percentile(ordered, 0.5),
        "q3": q3,
        "mean": float(ordered.mean()),
        "whislo": float(min(inside[0], q1)) if len(inside) else q1,
        "whishi": float(max(inside[-1], q3)) if len(inside) else q3,
        "fliers": ordered[(ordered < q1 - reach) | (ordered > q3 + reach)],
        "low": float(ordered[0]),
        "high": float(ordered[-1]),
    }


def _number_format(formats, name):
    kind = (formats or {}).get(str(name).lower())
    if isinstance(kind, ValueFormat):
        raise ValueError("This chart shows numbers, so its format can't give words.")
    return kind


# --- Diagnostics -----------------------------------------------------------------------


def finish(axes, x_name="", y_name="", title=""):
    for edge in ("top", "right"):
        axes.spines[edge].set_visible(False)
    axes.set_axisbelow(True)
    axes.grid(axis="y", color=GRID, linewidth=0.6)
    axes.tick_params(length=0)
    axes.set_xlabel(x_name)
    axes.set_ylabel(y_name)
    if title:
        axes.set_title(title, fontsize=10, color=INK, loc="left")


def _dots(axes, x, y, color):
    many = len(x) > 500
    axes.scatter(x, y, s=8 if many else 20, color=color, alpha=0.5 if many else 0.85, linewidths=0)


def _level(axes, *values):
    for value in values:
        axes.axhline(value, color=SOFT, linewidth=0.9, linestyle="--")


def _normal_places(count) -> np.ndarray:
    from scipy.stats import norm

    return norm.ppf((np.arange(1, count + 1) - 0.375) / (count + 0.25))  # as PROC UNIVARIATE and PROC REG do


def quantile_plot(values, name, title) -> Drawing:
    """Values against where a normal distribution would put them. Points on the line are what it expects."""
    ordered = np.sort(values)

    def draw(figure, color):
        axes = figure.add_subplot()
        _against_normal(axes, ordered, color)
        finish(axes, "Normal quantile", name)

    said = f"Quantile plot of {name} against a normal distribution, with {len(ordered):,} points."
    return make("quantiles", title, draw, said)


def _against_normal(axes, ordered, color):
    places = _normal_places(len(ordered))
    _dots(axes, places, ordered, color)
    if len(ordered) > 1:
        axes.plot(places[[0, -1]], ordered.mean() + ordered.std(ddof=1) * places[[0, -1]], color=INK, linewidth=1.2)


def fit_diagnostics(output: pd.DataFrame, observed: np.ndarray, parameters: int, y_name: str) -> Drawing:
    """Six small charts, like the panel from PROC REG."""
    used = output["residual"].notna().to_numpy()
    rows = output[used]
    observed, count = observed[used], int(used.sum())
    limit = 4 / count
    predicted, residual = rows["predicted"].to_numpy(), rows["residual"].to_numpy()

    def draw(figure, color):
        (one, two, three), (four, five, six) = figure.subplots(2, 3)
        _dots(one, predicted, residual, color)
        _level(one, 0)
        finish(one, "Predicted", "Residual", "Residuals")
        _dots(two, rows["leverage"], rows["rstudent"], color)
        _level(two, -2, 2)
        two.axvline(2 * parameters / count, color=SOFT, linewidth=0.9, linestyle="--")
        finish(two, "Leverage", "RStudent", "Outliers and leverage")
        three.vlines(np.arange(1, count + 1), 0, rows["cooksd"], color=color, linewidth=1.2)
        _level(three, limit)
        finish(three, "Row used", "Cook’s D", "Influence")
        _against_normal(four, np.sort(residual), color)
        finish(four, "Normal quantile", "Residual", "Are residuals normal?")
        _dots(five, predicted, observed, color)
        ends = [min(predicted.min(), observed.min()), max(predicted.max(), observed.max())]
        five.plot(ends, ends, color=INK, linewidth=1.2)
        finish(five, "Predicted", y_name, "Observed and predicted")
        edges = _edges(np.sort(residual))
        six.hist(residual, edges, weights=np.full(count, 100 / count), color=color, edgecolor="white")
        finish(six, "Residual", "Percent", "Spread of residuals")

    outliers = int((rows["rstudent"].abs() > 2).sum())
    strong = int((rows["cooksd"] > limit).sum())
    said = (
        f"Six charts that show how well the model fits {count:,} rows. RStudent is beyond 2 for {outliers:,} rows, and "
        f"Cook’s D is above {limit:.3g} for {strong:,}."
    )
    return make("diagnostics", "Fit diagnostics", draw, said, (10, 6.2))


def residuals_by(columns: dict[str, np.ndarray], residual: np.ndarray) -> Drawing:
    """Residuals against each column that predicts. A pattern here means that something is missing from the model."""
    shown = list(columns.items())[:6]
    across = min(3, len(shown))
    down = math.ceil(len(shown) / across)

    def draw(figure, color):
        for place, (name, values) in enumerate(shown, start=1):
            axes = figure.add_subplot(down, across, place)
            _dots(axes, values, residual, color)
            _level(axes, 0)
            finish(axes, name, "Residual" if (place - 1) % across == 0 else "")

    names = ", ".join(name for name, _ in shown)
    note = f"Shows the first 6 of {len(columns)} columns." if len(columns) > 6 else ""
    size = (10 if across > 1 else 8, max(3.4 if across > 1 else 4.2, 3.1 * down))
    return make("residuals", "Residuals by regressor", draw, f"Residuals against {names}.", size, note=note)


def fitted_line(x, y, line: Callable, x_name, y_name, share) -> Drawing:
    """One predictor: the line, where its mean may be, and where a new value may be."""
    along = np.linspace(x.min(), x.max(), 200)
    middle, mean, new = line(along)

    def draw(figure, color):
        axes = figure.add_subplot()
        axes.fill_between(
            along, middle - mean, middle + mean, color=color, alpha=0.2, linewidth=0, label=f"{share} for the mean"
        )
        axes.plot(along, middle - new, color=SOFT, linewidth=1, linestyle="--", label=f"{share} for a new value")
        axes.plot(along, middle + new, color=SOFT, linewidth=1, linestyle="--")
        axes.plot(along, middle, color=INK, linewidth=1.6, label="Fit")
        _dots(axes, x, y, color)
        finish(axes, x_name, y_name)
        figure.legend(loc="outside upper left", ncols=3, frameon=False)

    ends = f"{middle[0]:.4g} to {middle[-1]:.4g}"
    said = f"{y_name} against {x_name} with the fitted line, which runs from {ends}, and its {share} limits."
    return make("fit", "Fit", draw, said)


def roc(missed: np.ndarray, found: np.ndarray, area: float) -> Drawing:
    def draw(figure, color):
        axes = figure.add_subplot()
        axes.plot([0, 1], [0, 1], color=SOFT, linewidth=1, linestyle="--")
        axes.plot(missed, found, color=color, linewidth=2)
        axes.set_aspect("equal")
        finish(axes, "1 - specificity", "Sensitivity")

    said = f"ROC curve. The area under it is {area:.4f}. An area of 0.5 is no better than chance, and 1 is perfect."
    return make("roc", "ROC curve", draw, said, (5.2, 5), note=f"Area under the curve: {area:.4f}")
