"""Statistics that SAS users know, with SAS's rules, names and layout.

>>> from statsforge_sas import procedures as proc
>>> proc.means(table, var="amount", class_="region")
>>> proc.freq(table, "region * segment", chisq=True)

Each one returns a ``Result``. It shows its tables in a notebook, keeps the numbers in ``tables`` as pandas tables under
the names that ODS uses, and goes into a report with ``report.add(result)``.

They also take a table on disk, from ``on_disk()``, and then have only a few of its columns in memory at a time.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .datastep import _find as find_columns
from .large import DiskTable
from .report import MISSING, Column, Report, Table, Text, _Group, _is_number, _lower, _plain
from .report_plots import box, histogram, numbers_in, percentile, quantile_plot

P = "pvalue6.4"
FOUR = "12.4"


@dataclass
class Result:
    """What a procedure found.

    tables: each table as numbers that you can go on working with, such as ``result.tables["ParameterEstimates"]``.
    output: the rows you gave it with new columns, such as ``predicted``, for a model.
    """

    title: str
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    output: pd.DataFrame | None = None
    parts: list = field(default_factory=list)

    def _add(self, name: str, title: str, frame: pd.DataFrame, headings: dict, formats: dict | None = None, names=1):
        """Keep a table, and show it. ``formats`` holds one format for a column, or a list with one for each row."""
        self.tables[name] = frame
        made = []
        for place, column in enumerate(frame.columns):
            kind = (formats or {}).get(column)
            each = kind if isinstance(kind, list) else None
            heading = headings.get(column, str(column))
            values = _plain(frame[column])
            made.append(Column([heading], values, None if each else kind, place < names, each))
        self.parts.append(Table(made, ["data"] * len(frame), title, max(0, names - 1)))

    def _note(self, text: str):
        self.parts.append(Text(text))

    def _repr_html_(self) -> str:
        shown = Report(self.title)
        shown.parts = [("", part) for part in self.parts]
        return shown._repr_html_()


def _scipy():
    try:
        from scipy import stats
    except ImportError:
        raise ImportError("This needs SciPy. Add it to your project with `pixi add scipy`.") from None
    return stats


def _names(data, names) -> list:
    return find_columns(data, names) if names is not None and len(names) else []


def _holds_numbers(data, name) -> bool:
    return data.holds_numbers(name) if isinstance(data, DiskTable) else _is_number(data[name])


def _label(labels: dict, name) -> str:
    return labels.get(str(name).lower()) or str(name)


def _rows(count: int) -> str:
    return f"{count:,} {'row' if count == 1 else 'rows'}"


# --- PROC MEANS -------------------------------------------------------------------------

SHARES = {"p1": 0.01, "p5": 0.05, "p10": 0.1, "p25": 0.25, "q1": 0.25, "median": 0.5, "p50": 0.5}
SHARES |= {"p75": 0.75, "q3": 0.75, "p90": 0.9, "p95": 0.95, "p99": 0.99}
MEASURES = {
    "n": "N",
    "nmiss": "N Miss",
    "sum": "Sum",
    "mean": "Mean",
    "std": "Std Dev",
    "stderr": "Std Error",
    "var": "Variance",
    "cv": "Coeff of Variation",
    "min": "Minimum",
    "max": "Maximum",
    "range": "Range",
    "median": "Median",
    "mode": "Mode",
    "q1": "Lower Quartile",
    "q3": "Upper Quartile",
    "qrange": "Quartile Range",
    "skewness": "Skewness",
    "kurtosis": "Kurtosis",
    "uss": "Uncorrected SS",
    "css": "Corrected SS",
    "t": "t Value",
    "probt": "Pr > |t|",
    "lclm": "Lower CL for Mean",
    "uclm": "Upper CL for Mean",
    **{f"p{share}": f"{share}th Pctl" for share in (5, 10, 25, 50, 75, 90, 95, 99)},
    "p1": "1st Pctl",
}
OTHER_NAMES = {"stddev": ["std"], "clm": ["lclm", "uclm"], "average": ["mean"], "prt": ["probt"]}


def means(
    data: pd.DataFrame,
    var=None,
    class_=(),
    statistics: Iterable[str] | str = ("n", "mean", "std", "min", "max"),
    *,
    maxdec: int | None = None,
    alpha: float = 0.05,
    missing: bool = False,
    formats: dict | None = None,
    labels: dict | None = None,
) -> Result:
    """PROC MEANS and PROC SUMMARY.

    var: the columns to summarize. Without it, every number column that isn't in ``class_``.
    class_: the columns to group by. With a format, rows that look the same are one group, as in SAS.
    statistics: any of n, nmiss, sum, mean, std, stderr, var, cv, min, max, range, median, mode, p1, p5, p10, q1, q3,
        p90, p95, p99, qrange, skewness, kurtosis, uss, css, t, probt and clm.
    maxdec: how many decimals to show. The numbers in ``tables`` keep them all.
    alpha: 0.05 gives 95% limits for clm.
    missing: treat a missing ``class_`` value as a group. Otherwise those rows are left out, as in SAS.
    """
    groups = _names(data, class_)
    chosen = _names(data, var) or [name for name in data.columns if name not in groups and _holds_numbers(data, name)]
    if not chosen:
        raise ValueError("There are no columns with numbers to summarize.")
    wanted = _wanted(statistics)
    _alpha(alpha)
    formats, labels = _lower(formats), _lower(labels)
    keys, codes, kept = _keys(data, groups, formats, missing)
    split = _split(codes, kept)
    measured = []
    for name in chosen:  # one column at a time, because a table on disk may not fit in memory
        values = numbers_in(data, name)
        measured.append([_measures(values[places], wanted, alpha) for _, places in split])
    rows = []
    for group, (key, places) in enumerate(split):
        for name, each in zip(chosen, measured, strict=True):
            found = each[group]
            row = {f"key{number}": keys[number][code] for number, code in enumerate(key)}
            rows.append([*row.values(), *([len(places)] if groups else []), str(name), *(found[one] for one in wanted)])
    heads = [*map(str, groups), *(["n_obs"] if groups else []), "variable", *wanted]
    frame = pd.DataFrame(rows, columns=heads)
    result = Result("Summary statistics")
    words = {str(name): _label(labels, name) for name in groups} | {"n_obs": "N Obs", "variable": "Variable"}
    words |= {one: _limit_name(one, alpha) for one in wanted}
    shown = {"probt": P, "t": "12.2"} | {
        one: f"32.{maxdec}" if maxdec is not None else "best12."
        for one in wanted
        if one not in ("t", "probt", "n", "nmiss")
    }
    named = frame.assign(variable=[_label(labels, name) for name in frame["variable"]])
    result._add("Summary", "", named, words, shown, names=len(groups) + 1 + bool(groups))
    if groups:  # the count belongs to a group, but it isn't a name
        result.parts[-1].columns[len(groups)].names_row = False
        result.parts[-1].groups = len(groups) if len(chosen) > 1 else len(groups) - 1
    result.tables["Summary"] = frame
    if gone := len(data) - len(kept):
        result._note(f"{_rows(gone)} left out, because a class column is missing.")
    return result


def _limit_name(one: str, alpha: float) -> str:
    if one in ("lclm", "uclm"):
        return f"{'Lower' if one == 'lclm' else 'Upper'} {100 * (1 - alpha):g}% CL for Mean"
    return MEASURES[one]


def _alpha(alpha):
    if not 0 < alpha < 1:
        raise ValueError("alpha is between 0 and 1, such as 0.05.")


def _wanted(statistics) -> list[str]:
    made = []
    for one in [statistics] if isinstance(statistics, str) else statistics:
        for name in OTHER_NAMES.get(one.lower(), [one.lower()]):
            if name not in MEASURES:
                raise ValueError(f"{one!r} isn't a statistic. Use any of {', '.join([*MEASURES, 'clm'])}.")
            made.append(name)
    if not made:
        raise ValueError("Say which statistics you want.")
    return list(dict.fromkeys(made))


def _keys(data, names, formats, missing):
    """For each class column: what each group is called. Then the group of each row, and the rows to use."""
    called, codes = [], []
    for name in names:
        kind = formats.get(str(name).lower())
        places, different = pd.factorize(data[name], use_na_sentinel=False)  # each value is looked at once
        different = pd.Series(different)
        group = _Group(different, kind, MISSING if missing else None)
        if kind:
            called.append(list(group.names))
        else:  # the values themselves, not their text
            values = [None] * len(group.names)
            for code, value in zip(group.codes, _plain(different), strict=True):
                values[code] = value if code >= 0 else values[code]
            called.append([MISSING if value is None or value == "" else value for value in values])
        codes.append(group.codes[places] if len(different) else np.empty(0, int))
    codes = np.column_stack(codes) if codes else np.empty((len(data), 0), int)
    return called, codes, np.flatnonzero((codes >= 0).all(axis=1))


def _split(codes, kept):
    """Each group that has rows, in order, and which rows those are."""
    if not codes.shape[1]:
        return [((), kept)]
    if not len(kept):
        return []
    order = kept[np.lexsort(codes[kept].T[::-1])]
    sorted_ = codes[order]
    starts = np.flatnonzero(np.r_[True, (np.diff(sorted_, axis=0) != 0).any(axis=1)])
    return [
        (tuple(sorted_[start]), np.sort(part)) for start, part in zip(starts, np.split(order, starts[1:]), strict=True)
    ]


def _measures(values: np.ndarray, wanted, alpha=0.05) -> dict:
    """Each statistic for one column, leaving out missing values."""
    x = np.sort(values[~np.isnan(values)])
    n = len(x)
    nothing = math.nan
    mean = float(x.mean()) if n else nothing
    off = x - mean
    css = float((off**2).sum()) if n else nothing
    var = css / (n - 1) if n > 1 else nothing
    std = math.sqrt(var) if var == var else nothing
    error = std / math.sqrt(n) if n else nothing
    even = std == 0 or std != std

    def scaled(power):
        return float(((off / std) ** power).sum())

    makers = {
        "n": lambda: n,
        "nmiss": lambda: len(values) - n,
        "sum": lambda: float(x.sum()) if n else nothing,
        "mean": lambda: mean,
        "std": lambda: std,
        "stderr": lambda: error,
        "var": lambda: var,
        "cv": lambda: 100 * std / mean if mean else nothing,
        "min": lambda: float(x[0]) if n else nothing,
        "max": lambda: float(x[-1]) if n else nothing,
        "range": lambda: float(x[-1] - x[0]) if n else nothing,
        "mode": lambda: _mode(x),
        "qrange": lambda: percentile(x, 0.75) - percentile(x, 0.25),
        "skewness": lambda: nothing if n < 3 or even else n / ((n - 1) * (n - 2)) * scaled(3),
        "kurtosis": lambda: (
            nothing
            if n < 4 or even
            else n * (n + 1) / ((n - 1) * (n - 2) * (n - 3)) * scaled(4) - 3 * (n - 1) ** 2 / ((n - 2) * (n - 3))
        ),
        "uss": lambda: float((x**2).sum()) if n else nothing,
        "css": lambda: css,
        "t": lambda: nothing if even else mean / error,
        "probt": lambda: nothing if even else float(2 * _scipy().t.sf(abs(mean / error), n - 1)),
        "lclm": lambda: mean - _scipy().t.isf(alpha / 2, n - 1) * error if n > 1 else nothing,
        "uclm": lambda: mean + _scipy().t.isf(alpha / 2, n - 1) * error if n > 1 else nothing,
    }
    return {one: percentile(x, SHARES[one]) if one in SHARES else makers[one]() for one in wanted}


def _mode(ordered) -> float:
    """The value that comes up most often, and the smallest of several. Missing if none comes up twice."""
    if not len(ordered):
        return math.nan
    found, counts = np.unique(ordered, return_counts=True)
    return float(found[counts.argmax()]) if counts.max() > 1 else math.nan


# --- PROC FREQ --------------------------------------------------------------------------

ORDERS = ("internal", "formatted", "freq", "data")
CELL = {"frequency": "Frequency", "expected": "Expected", "percent": "Percent"}
CELL |= {"row_percent": "Row Pct", "col_percent": "Col Pct"}


def freq(
    data: pd.DataFrame,
    tables: str | list[str],
    *,
    weight: str = "",
    chisq: bool = False,
    show: Iterable[str] = ("frequency", "percent", "row_percent", "col_percent"),
    order: str = "internal",
    missing: bool = False,
    formats: dict | None = None,
    labels: dict | None = None,
) -> Result:
    """PROC FREQ, for one column or for two.

    tables: ``"region"``, or ``"region * segment"`` for a table with regions down the side.
    weight: a column that says how many each row stands for, for data that was counted before.
    chisq: test whether two columns are related, or whether the groups of one column are equally common.
    show: what to put in the cells of a two-way table: frequency, expected, percent, row_percent and col_percent.
    order: internal is by value, and formatted by its text. freq puts the largest group first, and data the first seen.
    missing: count missing values as a group. Otherwise they are left out of the table, as in SAS.
    """
    asked = tables if isinstance(tables, str) else " * ".join(map(str, tables))
    names = find_columns(data, [part.strip() for part in asked.split("*")])
    if len(names) > 2:
        raise ValueError(
            "freq takes one column or two. For a table for each value of a third, filter the rows and call it for each."
        )
    if len(set(names)) < len(names):
        raise ValueError("Name two different columns.")
    if order not in ORDERS:
        raise ValueError(f"order is one of {', '.join(ORDERS)}.")
    show = [show] if isinstance(show, str) else list(show)
    if unknown := [one for one in show if one not in CELL]:
        raise ValueError(f"{unknown[0]!r} can't be shown. Use any of {', '.join(CELL)}.")
    formats, labels = _lower(formats), _lower(labels)
    if weight:
        weights = numbers_in(data, find_columns(data, weight)[0])
        if (weights < 0).any():
            raise ValueError("A weight can't be below zero.")
        weights = np.nan_to_num(weights)
    else:
        weights = np.ones(len(data))
    called, codes, kept = _keys(data, names, formats, missing)
    gone = weights.sum() - weights[kept].sum()
    kept = kept[weights[kept] > 0]
    sizes = [len(one) for one in called]
    counts = np.zeros(sizes)
    np.add.at(counts, tuple(codes[kept].T), weights[kept])
    if not counts.sum():
        raise ValueError("There are no rows to count.")
    scores = [_scores(data[name], codes[:, place], sizes[place], formats, name) for place, name in enumerate(names)]
    for axis in range(len(names)):
        places = _order(order, counts, axis, called[axis], codes[kept, axis])
        counts = counts.take(places, axis)
        called[axis] = [called[axis][place] for place in places]
        scores[axis] = scores[axis][places]
    result = Result(" by ".join(_label(labels, name) for name in names))
    if len(names) == 1:
        _one_way(result, names[0], _label(labels, names[0]), called[0], counts, chisq)
    else:
        _two_way(result, names, [_label(labels, name) for name in names], called, counts, scores, show, chisq)
    if gone:
        result._note(f"Frequency missing = {gone:,g}")
    return result


def _scores(values, codes, size, formats, name) -> np.ndarray:
    """What the Mantel-Haenszel test counts with: a number's own value, or 1, 2, 3 for text."""
    if not _is_number(values) or formats.get(str(name).lower()):
        return np.arange(1.0, size + 1)
    numbers = values.to_numpy(float, na_value=math.nan)
    return np.array([np.nanmin(numbers[codes == code], initial=math.inf) for code in range(size)])


def _order(order, counts, axis, called, codes) -> list[int]:
    """The places of the groups that have rows, in the order that was asked for."""
    other = tuple(place for place in range(counts.ndim) if place != axis)
    totals = counts.sum(axis=other)
    places = [place for place in range(len(called)) if totals[place]]
    if order == "freq":
        places.sort(key=lambda place: -totals[place])
    elif order == "data":
        places = list(dict.fromkeys(codes.tolist()))
    elif order == "formatted":
        places.sort(key=lambda place: str(called[place]))
    return places


def _one_way(result, name, label, called, counts, chisq):
    total = counts.sum()
    frame = pd.DataFrame(
        {
            str(name): called,
            "frequency": _counted(counts),
            "percent": counts / total * 100,
            "cum_frequency": _counted(counts.cumsum()),
            "cum_percent": counts.cumsum() / total * 100,
        }
    )
    words = {str(name): label, "frequency": "Frequency", "percent": "Percent"}
    words |= {"cum_frequency": "Cumulative Frequency", "cum_percent": "Cumulative Percent"}
    kinds = {"percent": "12.2", "cum_percent": "12.2"}
    result._add("OneWayFreqs", "", frame, words, kinds)
    if chisq:
        if len(counts) < 2:
            raise ValueError("The chi-square test needs at least two groups.")
        expected = total / len(counts)
        value = float(((counts - expected) ** 2 / expected).sum())
        rows = [("Chi-Square", len(counts) - 1, value, _scipy().chi2.sf(value, len(counts) - 1))]
        _tests(result, "OneWayChiSq", "Chi-square test for equal proportions", rows)
        if expected < 5:
            result._note("Each group has an expected count below 5, so the chi-square test may not be valid.")


def _counted(counts) -> np.ndarray:
    whole = np.round(counts)
    return whole.astype("int64") if np.allclose(counts, whole, rtol=0, atol=1e-9) else counts


def _tests(result, name, title, rows):
    frame = pd.DataFrame(rows, columns=["statistic", "df", "value", "p"])
    frame["df"] = frame["df"].astype("Int64")
    result._add(
        name,
        title,
        frame,
        {"statistic": "Statistic", "df": "DF", "value": "Value", "p": "Prob"},
        {"value": FOUR, "p": P},
    )


def _two_way(result, names, labels, called, counts, scores, show, chisq):
    total, across, down = counts.sum(), counts.sum(axis=1), counts.sum(axis=0)
    expected = np.outer(across, down) / total
    cells = {
        "frequency": _counted(counts),
        "expected": expected,
        "percent": counts / total * 100,
        "row_percent": counts / across[:, None] * 100,
        "col_percent": counts / down * 100,
    }
    size = counts.shape
    frame = pd.DataFrame(
        {
            str(names[0]): [name for name in called[0] for _ in range(size[1])],
            str(names[1]): called[1] * size[0],
            **{name: values.ravel() for name, values in cells.items()},
        }
    )
    result.tables["CrossTabFreqs"] = frame
    result.parts.append(_grid(labels, called, cells, across, down, total, show))
    if chisq:
        if min(size) < 2:
            raise ValueError("The chi-square test needs at least two groups in each column.")
        _related(result, counts, expected, scores)


def _grid(labels, called, cells, across, down, total, show) -> Table:
    """The table as SAS lays it out, with several lines for each group."""
    margins = {"frequency": _counted(across), "percent": across / total * 100}
    below = {"frequency": _counted(down), "percent": down / total * 100}
    ends = {"frequency": _counted(np.array([total]))[0], "percent": 100.0}
    last = [one for one in show if one in margins] or ["frequency"]
    kinds = {"frequency": None, "expected": "12.2", "percent": "12.2", "row_percent": "12.2", "col_percent": "12.2"}
    lines = [(place, one) for place in range(len(called[0])) for one in show] + [(None, one) for one in last]
    formats = [kinds[one] for _, one in lines]

    def column(heading, values):
        return Column(
            heading,
            [None if value is None else getattr(value, "item", lambda v=value: v)() for value in values],
            row_formats=formats,
        )

    first = Column(
        [labels[0], None], ["Total" if place is None else _said(called[0][place]) for place, _ in lines], names_row=True
    )
    columns = [first]
    if len(show) > 1:
        columns.append(Column(["", None], [CELL[one] for _, one in lines], names_row=True))
    for number, name in enumerate(called[1]):
        values = [below[one][number] if place is None else cells[one][place, number] for place, one in lines]
        columns.append(column([labels[1], _said(name)], values))
    values = [ends[one] if place is None else margins[one][place] if one in margins else None for place, one in lines]
    columns.append(column(["Total", None], values))
    kinds_ = ["data" if place is not None else "total" for place, _ in lines]
    return Table(columns, kinds_, "", 1 if len(show) > 1 else 0)


def _said(value) -> str:
    return Column([], [value]).shown[0]


def _related(result, counts, expected, scores):
    chi2 = _scipy().chi2
    total, (rows, columns) = counts.sum(), counts.shape
    df = (rows - 1) * (columns - 1)
    pearson = float(((counts - expected) ** 2 / expected).sum())
    present = counts > 0
    ratio = float(2 * (counts[present] * np.log(counts[present] / expected[present])).sum())
    found = [
        ("Chi-Square", df, pearson, chi2.sf(pearson, df)),
        ("Likelihood Ratio Chi-Square", df, ratio, chi2.sf(ratio, df)),
    ]
    if (rows, columns) == (2, 2):
        near = float((np.maximum(0, abs(counts - expected) - 0.5) ** 2 / expected).sum())
        found.append(("Continuity Adj. Chi-Square", 1, near, chi2.sf(near, 1)))
    linear = (total - 1) * _correlation(counts, scores) ** 2
    found.append(("Mantel-Haenszel Chi-Square", 1, linear, chi2.sf(linear, 1)))
    phi = math.sqrt(pearson / total)
    if (rows, columns) == (2, 2):
        phi = float(counts[0, 0] * counts[1, 1] - counts[0, 1] * counts[1, 0]) / math.sqrt(
            float(np.prod(counts.sum(axis=0)) * np.prod(counts.sum(axis=1)))
        )
    cramer = phi if (rows, columns) == (2, 2) else math.sqrt(pearson / total / min(rows - 1, columns - 1))
    found.append(("Phi Coefficient", None, phi, None))
    found.append(("Contingency Coefficient", None, math.sqrt(pearson / (pearson + total)), None))
    found.append(("Cramer's V", None, cramer, None))
    _tests(result, "ChiSq", "Tests for a relation between the two", found)
    if (few := (expected < 5).mean()) > 0.2:
        result._note(f"{few:.0%} of the cells have expected counts less than 5. Chi-square may not be a valid test.")
    if (rows, columns) == (2, 2) and np.allclose(counts, np.round(counts)):
        _fisher(result, np.round(counts).astype(int))


def _correlation(counts, scores) -> float:
    total = counts.sum()
    down, across = scores
    down = down - counts.sum(axis=1) @ down / total
    across = across - counts.sum(axis=0) @ across / total
    spread = (counts.sum(axis=1) @ down**2) * (counts.sum(axis=0) @ across**2)
    return float(down @ counts @ across / math.sqrt(spread)) if spread else math.nan


def _fisher(result, counts):
    stats = _scipy()
    here = int(counts[0, 0])
    spread = stats.hypergeom(counts.sum(), counts[0].sum(), counts[:, 0].sum())
    least, most = (int(end) for end in spread.support())
    chances = spread.pmf(np.arange(least, most + 1))
    chance = float(spread.pmf(here))
    rows = [
        ("Cell (1,1) Frequency (F)", here),
        ("Left-sided Pr <= F", float(spread.cdf(here))),
        ("Right-sided Pr >= F", float(spread.sf(here - 1))),
        ("Table Probability (P)", chance),
        ("Two-sided Pr <= P", min(1.0, float(chances[chances <= chance * (1 + 1e-7)].sum()))),
    ]
    frame = pd.DataFrame(
        {"statistic": [name for name, _ in rows], "value": pd.Series([v for _, v in rows], dtype=float)}
    )
    kinds = {"value": ["12.", P, P, P, P]}
    result._add("FishersExact", "Fisher’s exact test", frame, {"statistic": "Statistic", "value": "Value"}, kinds)


# --- PROC UNIVARIATE --------------------------------------------------------------------


def univariate(
    data: pd.DataFrame,
    var: str,
    *,
    mu0: float = 0,
    normal: bool = False,
    plots: bool = True,
    formats: dict | None = None,
    labels: dict | None = None,
) -> Result:
    """PROC UNIVARIATE, for one column.

    mu0: what the tests for location compare the values with.
    normal: test whether the values could come from a normal distribution.
    plots: add a histogram, a box plot and a quantile plot.
    """
    name = find_columns(data, var)[0]
    formats, labels = _lower(formats), _lower(labels)
    values, title = numbers_in(data, name), _label(labels, name)
    x = np.sort(values[~np.isnan(values)])
    n = len(x)
    if not n:
        raise ValueError(f"{name} has no values.")
    result = Result(title)

    def listed(table, heading, rows, kinds="best10."):
        frame = pd.DataFrame(rows, columns=["statistic", "value"])
        frame["value"] = frame["value"].astype(float)
        result._add(table, heading, frame, {"statistic": "Statistic", "value": "Value"}, {"value": kinds})

    wanted = ["n", "mean", "std", "skewness", "uss", "cv", "sum", "var", "kurtosis", "css", "stderr"]
    found = _measures(values, wanted)
    words = {"n": "N", "mean": "Mean", "std": "Std Deviation", "sum": "Sum Observations", "stderr": "Std Error Mean"}
    listed("Moments", "Moments", [(words.get(one, MEASURES[one]), found[one]) for one in wanted])
    basic = ["mean", "median", "mode", "std", "var", "range", "qrange"]
    more = _measures(values, basic)
    listed("BasicMeasures", "Location and variability", [(words.get(one, MEASURES[one]), more[one]) for one in basic])
    alike = np.unique(x, return_counts=True)[1]
    if alike.max() > 1 and (several := int((alike == alike.max()).sum())) > 1:
        result._note(f"The mode is the smallest of {several} modes with a count of {alike.max()}.")
    _location(result, x, mu0)
    if normal:
        _normality(result, x)
    marks = [("100% Max", 1), ("99%", 0.99), ("95%", 0.95), ("90%", 0.9), ("75% Q3", 0.75), ("50% Median", 0.5)]
    marks += [("25% Q1", 0.25), ("10%", 0.1), ("5%", 0.05), ("1%", 0.01), ("0% Min", 0)]
    kind = formats.get(str(name).lower())
    listed(
        "Quantiles",
        "Quantiles (Definition 5)",
        [(text, x[-1] if share == 1 else percentile(x, share)) for text, share in marks],
        kind if isinstance(kind, str) else "best12.",
    )
    _extremes(result, values)
    if gone := len(values) - n:
        result._note(f"{_rows(gone)} without a value.")
    if plots:
        options = {"formats": formats, "labels": labels}
        result.parts.append(histogram(data, name, title=f"Distribution of {title}", **options))
        result.parts.append(box(data, name, title="Box plot", **options))
        result.parts.append(quantile_plot(x, title, "Quantile plot"))
    return result


def _location(result, x, mu0):
    stats = _scipy()
    n, off = len(x), x - mu0
    error = x.std(ddof=1) / math.sqrt(n) if n > 1 else math.nan
    t = off.mean() / error if error else math.nan
    above, below = int((off > 0).sum()), int((off < 0).sum())
    sign = 1.0 if above == below else min(1.0, 2 * float(stats.binom.cdf(min(above, below), above + below, 0.5)))
    rank, chance = _signed_rank(off[off != 0])
    rows = [
        ("Student's t", "t", t, float(2 * stats.t.sf(abs(t), n - 1)) if t == t else math.nan),
        ("Sign", "M", (above - below) / 2, sign),
        ("Signed Rank", "S", rank, chance),
    ]
    frame = pd.DataFrame(rows, columns=["test", "statistic", "value", "p"])
    words = {"test": "Test", "statistic": "Statistic", "value": "Value", "p": "p Value"}
    result._add("TestsForLocation", f"Tests for location: Mu0={mu0:g}", frame, words, {"value": "best9.", "p": P})


def _signed_rank(off) -> tuple[float, float]:
    """Wilcoxon's test. Exact for up to 20 values, and close to Student's t beyond that, as in SAS."""
    stats, n = _scipy(), len(off)
    if not n:
        return 0.0, 1.0
    ranks = stats.rankdata(np.round(np.abs(off), 12))
    value = float(ranks[off > 0].sum() - n * (n + 1) / 4)
    if n <= 20:
        # Every way to give signs to these ranks is equally likely. Ranks can end in a half, so they count double.
        steps = np.round(2 * ranks).astype(int)
        ways = np.zeros(steps.sum() + 1)
        ways[0] = 1
        for step in steps:
            ways[step:] = ways[step:] + ways[:-step]
        places = np.arange(len(ways)) / 2 - n * (n + 1) / 4
        return value, float(ways[np.abs(places) >= abs(value) - 1e-9].sum() / 2.0**n)
    ties = np.unique(ranks, return_counts=True)[1].astype(float)
    spread = n * (n + 1) * (2 * n + 1) / 24 - (ties**3 - ties).sum() / 48
    below = n * spread - value**2
    if below <= 0:
        return value, 0.0
    return value, float(2 * stats.t.sf(abs(value) * math.sqrt((n - 1) / below), n - 1))


def _normality(result, x):
    stats, n, rows = _scipy(), len(x), []
    spread = x.std(ddof=1) if n > 1 else 0
    if n < 4 or not spread:
        result._note("There are too few different values to test for a normal distribution.")
        return
    if n <= 2000:
        found = stats.shapiro(x)
        rows.append(("Shapiro-Wilk", "W", float(found.statistic), float(found.pvalue)))
    z = (x - x.mean()) / spread
    odd = 2 * np.arange(1, n + 1) - 1
    distance = float(-n - (odd * (stats.norm.logcdf(z) + stats.norm.logsf(z[::-1]))).sum() / n)
    rows.append(("Anderson-Darling", "A-Sq", distance, _anderson(distance * (1 + 0.75 / n + 2.25 / n**2))))
    frame = pd.DataFrame(rows, columns=["test", "statistic", "value", "p"])
    words = {"test": "Test", "statistic": "Statistic", "value": "Value", "p": "p Value"}
    result._add("TestsForNormality", "Tests for normality", frame, words, {"value": "12.6", "p": P})
    if n > 2000:
        result._note("Shapiro-Wilk is left out above 2,000 values, as in SAS.")


def _anderson(a: float) -> float:
    """Stephens' formulas, for a mean and a spread that come from the data."""
    if a < 0.2:
        return 1 - math.exp(-13.436 + 101.14 * a - 223.73 * a**2)
    if a < 0.34:
        return 1 - math.exp(-8.318 + 42.796 * a - 59.938 * a**2)
    if a < 0.6:
        return math.exp(0.9177 - 4.279 * a - 1.38 * a**2)
    return math.exp(1.2937 - 5.709 * a + 0.0186 * a**2) if a < 10 else 0.0


def _extremes(result, values):
    places = np.flatnonzero(~np.isnan(values))
    order = places[np.argsort(values[places], kind="stable")]
    low, high = order[:5], order[-5:]
    size = len(low)
    frame = pd.DataFrame(
        {"low": values[low], "low_row": low + 1, "high": values[high], "high_row": high + 1}, index=range(size)
    )
    words = {"low": "Lowest", "low_row": "Row of lowest", "high": "Highest", "high_row": "Row of highest"}
    result._add("ExtremeObs", "Extreme values", frame, words, {"low": "best12.", "high": "best12."}, names=0)


def __getattr__(name):
    """``reg`` and ``logistic`` are in a file of their own."""
    if name in ("reg", "logistic"):
        from . import procedures_models

        return getattr(procedures_models, name)
    raise AttributeError(name)
