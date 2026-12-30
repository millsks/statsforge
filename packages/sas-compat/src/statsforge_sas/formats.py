"""SAS formats for tables: how numbers and dates look, and words in place of codes.

>>> from statsforge_sas import formats as fm
>>> fm.put(table["amount"], "dollar14.2")
>>> band = fm.value_format("score_band", {"low -< 600": "Below 600", "600 - high": "600 and above"})
>>> band(table["score"])

``put`` gives text, as in SAS, but without the spaces that line it up. Where SAS would squeeze a number that is too
long for its width, or print stars, this shows the whole number.
"""

import json
import math
import os
import re
import tempfile
import warnings
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path

import pandas as pd

from .database import DataError
from .datastep import _series, _since_1960, to_sas_time

FUZZ = 1e-12  # how far outside a range a number may be, as in PROC FORMAT
SPECIAL = re.compile(r"\.[A-Za-z_]?")
START = datetime(1960, 1, 1)
MONTHS = "January February March April May June July August September October November December".split()
DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()


# --- Formats that come with SAS ------------------------------------------------


def _exact(value) -> Decimal:
    """The number as people write it, and not the binary fraction behind it. Long whole numbers stay exact."""
    return Decimal(value if isinstance(value, (int, Decimal)) else repr(float(value)))


def _fixed(value, decimals: int) -> Decimal:
    """Halves are rounded away from zero, as in SAS. Python rounds 2.5 to 2."""
    with localcontext(prec=400):
        return _exact(value).quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP)


def _plain(value, width, decimals):
    return f"{_fixed(value, decimals):f}"


def _comma(value, width, decimals):
    return f"{_fixed(value, decimals):,f}"


def _dollar(value, width, decimals):
    return "$" + _comma(value, width, decimals)


def _pvalue(value, width, decimals):
    """A chance, as SAS shows one: <.0001 for anything smaller."""
    least = Decimal(1).scaleb(-(decimals or 4))
    return f"<{str(least)[1:]}" if _exact(value) < least else _plain(value, width, decimals or 4)


def _european(function):
    return lambda *inputs: function(*inputs).translate(str.maketrans(",.", ".,"))


def _percent(value, width, decimals):
    number = _plain(abs(_exact(value) * 100), width, decimals)
    return f"({number}%)" if value < 0 else f"{number}%"


def _percentn(value, width, decimals):
    return _plain(_exact(value) * 100, width, decimals) + "%"


def _negparen(value, width, decimals):
    text = _comma(abs(value), width, decimals)
    return f"({text})" if value < 0 else text


def _zeros(value, width, decimals):
    text = _plain(abs(value), width, decimals)
    return f"-{text.zfill(width - 1)}" if value < 0 else text.zfill(width)


def _best(value, width, decimals=0):
    """As exact as the width allows."""
    value = float(f"{value:.15g}")  # SAS doesn't show more digits than a number reliably has
    with localcontext(prec=400):
        exact = f"{Decimal(repr(value)):f}"
        exact = exact.rstrip("0").rstrip(".") if "." in exact else exact
    if len(exact) <= width:
        return exact
    whole = exact.partition(".")[0]
    if len(whole) <= width:
        short = _plain(value, width, max(0, width - len(whole) - 1))
        if len(short) > width:  # rounding added a digit
            short = _plain(value, width, max(0, width - len(whole) - 2))
        short = short.rstrip("0").rstrip(".") if "." in short else short
        if abs(value) >= 1e-5:  # below this, the zeros would take the place of digits
            return short
    for digits in range(width, -1, -1):
        number, _, power = f"{value:.{digits}e}".partition("e")
        short = f"{number.rstrip('0').rstrip('.') if '.' in number else number}E{int(power)}"
        if len(short) <= width:
            break
    return short


# Each has the width it gets when none is given.
NUMBERS: dict[str, tuple[int, Callable]] = {
    "": (12, _plain),
    "F": (12, _plain),
    "BEST": (12, _best),
    "COMMA": (6, _comma),
    "COMMAX": (6, _european(_comma)),
    "DOLLAR": (6, _dollar),
    "DOLLARX": (6, _european(_dollar)),
    "NEGPAREN": (6, _negparen),
    "PERCENT": (6, _percent),
    "PERCENTN": (6, _percentn),
    "PVALUE": (6, _pvalue),
    "Z": (1, _zeros),
}


def _pattern(text: str) -> Callable:
    """Fills in parts of a date, such as ``{d:02}{mon}{yyyy}``."""

    def show(when: datetime) -> str:
        return text.format(
            d=when.day,
            m=when.month,
            yy=when.year % 100,
            yyyy=when.year,
            q=(when.month - 1) // 3 + 1,
            mon=MONTHS[when.month - 1][:3].upper(),
            Mon=MONTHS[when.month - 1][:3],
            month=MONTHS[when.month - 1],
            weekday=DAYS[when.weekday()],
            n=when.isoweekday() % 7 + 1,
            j=when.timetuple().tm_yday,
        )

    return show


_MARKS = {"": "/", "B": " ", "C": ":", "D": "-", "N": "", "P": ".", "S": "/"}


def _date_patterns() -> dict[str, tuple[int, dict[int, str]]]:
    """The usual width of each date format, and what it shows at the widths that are supported."""
    found = {
        "DATE": (7, {5: "{d:02}{mon}", 7: "{d:02}{mon}{yy:02}", 9: "{d:02}{mon}{yyyy}", 11: "{d:02}-{mon}-{yyyy}"}),
        "MONYY": (5, {5: "{mon}{yy:02}", 7: "{mon}{yyyy}"}),
        "YEAR": (4, {2: "{yy:02}", 4: "{yyyy}"}),
        "WORDDATE": (18, {12: "{Mon} {d}, {yyyy}", 18: "{month} {d}, {yyyy}"}),
        "WORDDATX": (18, {12: "{d} {Mon} {yyyy}", 18: "{d} {month} {yyyy}"}),
        "WEEKDATE": (29, {29: "{weekday}, {month} {d}, {yyyy}"}),
        "WEEKDATX": (29, {29: "{weekday}, {d} {month} {yyyy}"}),
        "JULIAN": (5, {5: "{yy:02}{j:03}", 7: "{yyyy}{j:03}"}),
        "E8601DA": (10, {10: "{yyyy}-{m:02}-{d:02}"}),
        "B8601DA": (10, {8: "{yyyy}{m:02}{d:02}", 10: "{yyyy}{m:02}{d:02}"}),
        "YYMM": (7, {5: "{yy:02}M{m:02}", 7: "{yyyy}M{m:02}"}),
        "YYQ": (6, {4: "{yy:02}Q{q}", 6: "{yyyy}Q{q}"}),
    }
    for name, default, text in (
        ("MONTH", 2, "{m}"),
        ("DAY", 2, "{d}"),
        ("QTR", 1, "{q}"),
        ("WEEKDAY", 1, "{n}"),
        ("MONNAME", 9, "{month}"),
        ("DOWNAME", 9, "{weekday}"),
    ):
        found[name] = (default, {default: text})
    for mark, between in _MARKS.items():
        for name, parts in (("MMDDYY", "m d y"), ("DDMMYY", "d m y"), ("YYMMDD", "y m d")):
            sign = between if mark or name != "YYMMDD" else "-"
            widths = {}
            for year, size in (("{yy:02}", 6), ("{yyyy}", 8)):
                pieces = [year if part == "y" else "{" + part + ":02}" for part in parts.split()]
                widths[size + 2 * len(sign)] = sign.join(pieces)
                if not mark and size == 6:
                    widths[6] = "".join(pieces)
            found[name + mark] = (8, widths)
        if mark not in ("", "B"):
            found["YYMM" + mark] = (6 if mark == "N" else 7, {len(between) + 6: "{yyyy}" + between + "{m:02}"})
    return found


DATES = _date_patterns()


def _clock(seconds: float, decimals: int) -> str:
    """Hours, minutes and seconds. SAS doesn't put a zero before a single hour."""
    parts = Decimal(repr(abs(seconds))) if decimals else Decimal(math.floor(abs(seconds)))
    parts = parts.quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP)
    minutes, rest = divmod(parts, 60)
    hours, minutes = divmod(int(minutes), 60)
    return f"{'-' if seconds < 0 else ''}{hours}:{minutes:02}:{rest:0{3 + decimals if decimals else 2}.{decimals}f}"


def _datetime(seconds: float, width: int, decimals: int) -> str:
    whole = math.floor(seconds)
    when = START + timedelta(seconds=whole)
    clock = _clock(when.hour * 3600 + when.minute * 60 + when.second + (seconds - whole if decimals else 0), decimals)
    year = "{yyyy}" if width - (decimals + 1 if decimals else 0) >= 19 else "{yy:02}"
    return _pattern("{d:02}{mon}" + year)(when) + ":" + clock.zfill(8 + (decimals + 1 if decimals else 0))


def _parse(name: str) -> tuple[str, int | None, int]:
    """``DOLLAR14.2`` becomes DOLLAR, 14 and 2."""
    found = re.fullmatch(r"(\$?(?:[A-Z_](?:\w*[A-Z_])?)?)(\d*)\.?(\d*)", name.strip().upper())
    if not found or not (found[1] or found[2]):
        raise ValueError(f"{name!r} isn't a format, such as comma12.2 or date9.")
    return found[1], int(found[2]) if found[2] else None, int(found[3] or 0)


def _built_in(name: str):
    """How to show one value, and whether that takes a number, a date, a date with a time, a time or text."""
    kind, width, decimals = _parse(name)
    if kind in NUMBERS:
        usual, function = NUMBERS[kind]
        width = width or usual
        return "number", lambda value: function(value, width, decimals)
    if kind in DATES:
        usual, widths = DATES[kind]
        if (width or usual) not in widths:
            offered = ", ".join(f"{kind}{size}." for size in widths)
            raise ValueError(f"{name} isn't supported with that width. Use {offered}")
        return "date", _pattern(widths[width or usual])
    if kind == "DTDATE" and (width or 7) in (7, 9):
        return "date", _pattern(DATES["DATE"][1][width or 7])
    if kind == "DATETIME" and (width or 16) >= 16 + (decimals + 1 if decimals else 0):
        return "datetime", lambda value: _datetime(value, width or 16, decimals)
    if kind == "E8601DT" and not decimals:
        return "datetime", lambda value: (START + timedelta(seconds=math.floor(value))).isoformat()
    if kind == "TIME" and (width or 8) >= 8 + (decimals + 1 if decimals else 0):
        return "time", lambda value: _clock(value, decimals)
    if kind == "TOD" and not decimals and (width or 8) >= 8:
        return "time", lambda value: _clock(value % 86400, 0).zfill(8)
    if kind == "HHMM" and not decimals and (width or 5) >= 5:  # this one rounds the seconds
        return "time", lambda value: _clock(math.floor(abs(value) / 60 + 0.5) * math.copysign(60, value), 0)[:-3]
    if kind in ("$", "$CHAR", "$F", "$UPCASE"):
        change = str.upper if kind == "$UPCASE" else str
        return "text", lambda value: change(value)[:width]
    return None


def put(values: pd.Series, name) -> pd.Series:
    """PUT: show a column in a SAS format, such as ``dollar14.2`` or ``date9.``, as text. Missing stays missing.

    It also takes a format from ``value_format``, or the name of one that the team saved.
    """
    values, format_ = _series(values), _find(name)
    if isinstance(format_, ValueFormat):
        return format_(values).astype(object).where(lambda shown: shown.notna(), None)
    kind, show = format_
    if kind == "text":
        plain = [None if gone else value for value, gone in zip(values, values.isna(), strict=True)]
        if not all(value is None or isinstance(value, str) for value in plain):
            raise TypeError(f"{name} is for text.")
    else:
        if kind == "number":
            if not pd.api.types.is_numeric_dtype(values.dtype):
                raise TypeError(f"{name} is for numbers.")
            numbers = values
        else:
            numbers = _since(values, kind, name)
        plain = [value if value is not pd.NA and math.isfinite(value) else None for value in numbers.tolist()]
        if kind == "date":
            plain = [value if value is None else START + timedelta(days=math.floor(value / 86400)) for value in plain]
    shown = {value: show(value) for value in set(plain) - {None}}
    return pd.Series([None if value is None else shown[value] for value in plain], values.index, object, values.name)


def _since(values: pd.Series, kind: str, name) -> pd.Series:
    """Seconds, from dates, times or the numbers that SAS stores."""
    if pd.api.types.is_numeric_dtype(values.dtype):
        seconds = values.astype(float) * (86400 if kind == "date" and _parse(str(name))[0] != "DTDATE" else 1)
    elif kind == "time" and not pd.api.types.is_datetime64_any_dtype(values.dtype):
        seconds = to_sas_time(values)
    else:
        try:
            seconds = _since_1960(values)
        except TypeError:
            raise TypeError(f"{name} is for dates and times.") from None
        if kind == "time":
            seconds = seconds % 86400
    return seconds


# --- Formats that turn values into words -----------------------------------------


@dataclass(frozen=True)
class Range:
    """Values from ``low`` to ``high`` that share a label. None is no limit."""

    low: float | str | None
    high: float | str | None
    label: str
    without_low: bool = False
    without_high: bool = False

    def holds(self, value) -> bool:
        above = self.low is None or (value > self.low if self.without_low else value >= self.low)
        return above and (self.high is None or (value < self.high if self.without_high else value <= self.high))


@dataclass(frozen=True)
class ValueFormat:
    """Labels for values, like a VALUE statement in PROC FORMAT. Call it with a column to get the labels."""

    name: str  # starts with $ if it is for text
    ranges: tuple[Range, ...] = ()
    missing: dict[str, str] = field(default_factory=dict)  # "" is an ordinary missing value, and "A" is .A
    other: str | None = None

    def __post_init__(self):
        if not re.fullmatch(r"\$?[a-z_]([a-z0-9_]*[a-z_])?", self.name) or len(self.name) > 32:
            raise ValueError(
                f"{self.name!r} can't be a format's name. Use up to 32 lowercase letters, digits and underscores, "
                "with no digit at the end, and a $ in front for text."
            )

        def place(item):
            low, high = (self._nothing if edge is None else edge for edge in (item.low, item.high))
            return item.low is not None, low, item.without_low, item.high is None, high

        ordered = sorted(self.ranges, key=place)
        for before, after in zip(ordered, ordered[1:], strict=False):
            if before.high is None or after.low is None or after.low < before.high:
                raise ValueError(f"The ranges for {before.label!r} and {after.label!r} in {self.name} overlap.")
            # A value on the edge of two ranges gets the first one's label, as in SAS. Only a repeat is a mistake.
            if before.low == before.high == after.low == after.high:
                raise ValueError(f"{self.name} has two labels for {after.low!r}.")
        object.__setattr__(self, "ranges", tuple(ordered))

    @property
    def text(self) -> bool:
        return self.name.startswith("$")

    @property
    def _nothing(self):
        return "" if self.text else 0.0

    @property
    def labels(self) -> list[str]:
        """Every label once, in the order of the values."""
        found = [*self.missing.values(), *(item.label for item in self.ranges), self.other]
        return [label for label in dict.fromkeys(found) if label is not None]

    def label(self, value) -> str | None:
        """The label for one value that isn't missing, or None if it has none."""
        # The ranges don't overlap, so the first one that ends at or after the value is the only one, or the next.
        ends = [item.high for item in self.ranges]
        last = len(ends) - 1 if ends and ends[-1] is None else len(ends)
        place = bisect_left(ends, value, hi=last)
        near = self.ranges[place : place + 2]
        if found := next((item for item in near if item.holds(value)), None):
            return found.label
        if not self.text:
            for item in self.ranges[max(0, place - 1) : place + 2]:
                edges = ((item.low, item.without_low), (item.high, item.without_high))
                if any(edge is not None and not left_out and abs(edge - value) <= FUZZ for edge, left_out in edges):
                    return item.label
        return None

    def __call__(self, values: pd.Series, missing=None) -> pd.Series:
        """The labels, as categories in the order of the values, so that tables and charts come out in that order.

        A value without a label is shown as it is. Missing values stay missing, unless the format has a label for
        them. ``missing`` is a column with the letters of special missing values, from ``read(special_missing=True)``.
        """
        values = _series(values)
        kept = values.astype(object).where(values.notna(), None)
        if self.text:
            if not all(value is None or isinstance(value, str) for value in kept):
                raise TypeError(f"{self.name} is for text, and {values.name!r} holds something else.")
            kept = kept.map(lambda value: "" if value is None else value.rstrip(" "))
        elif not pd.api.types.is_numeric_dtype(values.dtype):
            raise TypeError(f"{self.name} is for numbers, and {values.name!r} holds something else.")
        gone = kept.isna() if not self.text else kept == ""
        shown = {}
        for value in sorted(set(kept[~gone])):
            label = self.label(value)
            if label is None and self.other is not None:
                label = self.other
            if label is None:
                label = value if self.text else _best(float(value), 12)
            shown[value] = label
        blank = self.missing.get("", self.label("") if self.text else None)
        blank = self.other if blank is None else blank
        letters = [""] * len(kept) if missing is None else _series(missing).fillna("")
        found = [
            (self.missing.get(letter, self.other) if letter else blank) if empty else shown[value]
            for value, empty, letter in zip(kept, gone, letters, strict=True)
        ]
        # Missing values come first, as in SAS, and the label for everything else goes last.
        order = dict.fromkeys([*self.missing.values(), blank, *shown.values()])
        if self.other not in self.missing.values() and self.other not in {item.label for item in self.ranges}:
            order.pop(self.other, None)
            order[self.other] = None
        used = set(found)
        order = [label for label in order if label is not None and label in used]
        return pd.Series(pd.Categorical(found, categories=order), values.index, name=values.name)

    def covers(self, values: pd.Series) -> bool:
        """Whether every value has a label."""
        present = [value.rstrip(" ") if self.text else value for value in values.dropna().unique()]
        return self.other is not None or all(value == "" or self.label(value) is not None for value in present)


_NUMBER = r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?"
_RANGE = re.compile(rf"(low|{_NUMBER})\s*(<)?\s*-\s*(<)?\s*(high|{_NUMBER})", re.I)


def value_format(name: str, labels: dict, other: str | None = None) -> ValueFormat:
    """Make a format, as VALUE does in PROC FORMAT.

    >>> value_format("score_band", {".A": "Refused", "low -< 600": "Below 600", "600 -< 720": "600 to 719"})
    >>> value_format("$region", {"EAST": "Eastern", "WEST": "Western"}, other="Unknown")

    For numbers, write values and ranges as in SAS. ``<`` leaves out the value on that side. ``.`` is missing. For
    text, each key is one exact value, and a pair such as ``("A", "M")`` is a range. ``other`` labels all the rest,
    missing values too.
    """
    name = name.lower().rstrip(".")
    ranges, missing = [], {}
    for keys, label in labels.items():
        if not isinstance(label, str):
            raise TypeError(f"The label for {keys!r} has to be text.")
        if name.startswith("$"):
            pair = keys if isinstance(keys, tuple) else (keys, keys)
            if len(pair) != 2 or not all(isinstance(key, str) for key in pair):
                raise ValueError(f"{keys!r} has to be text, or a pair of texts for a range.")
            ranges.append(Range(pair[0].rstrip(" "), pair[1].rstrip(" "), label))
            continue
        for key in keys.split(",") if isinstance(keys, str) else [keys]:
            key = key.strip() if isinstance(key, str) else key
            if isinstance(key, str) and SPECIAL.fullmatch(key):
                missing[key[1:].upper()] = label
            elif isinstance(key, str) and (found := _RANGE.fullmatch(key)):
                low, high = found[1].lower(), found[4].lower()
                ranges.append(
                    Range(
                        None if low == "low" else float(low),
                        None if high == "high" else float(high),
                        label,
                        bool(found[2]),
                        bool(found[3]),
                    )
                )
            else:
                try:
                    number = float(key)
                except TypeError, ValueError:
                    raise ValueError(f"{key!r} isn't a number or a range, such as 5 or 600 -< 720.") from None
                ranges.append(Range(number, number, label))
    for item in ranges:
        if item.low is not None and item.high is not None and item.low > item.high:
            raise ValueError(f"The range for {item.label!r} ends before it starts.")
    return ValueFormat(name, tuple(ranges), missing, other)


# --- A team's own formats ---------------------------------------------------------


def _folder() -> Path | None:
    team = os.environ.get("STATSFORGE_TEAM_FOLDER")
    return Path(team) / "formats" if team else None


def _file(folder: Path, name: str) -> Path:
    return folder / (f"text-{name[1:]}.json" if name.startswith("$") else f"{name}.json")


def save_format(format_: ValueFormat, replace: bool = False):
    """Save a format in the team folder, in ``formats``, for everyone on the team."""
    folder = _folder()
    if folder is None:
        raise DataError("Formats are saved in the team folder, so this only works in a Statsforge session.")
    file = _file(folder, format_.name)
    if file.exists() and not replace:
        raise DataError(f"The team already has a format called {format_.name}. To change it, use replace=True.")
    ranges = [{key: value for key, value in vars(item).items() if value is not False} for item in format_.ranges]
    about = {"name": format_.name, "ranges": ranges, "missing": format_.missing, "other": format_.other}
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handle, new = tempfile.mkstemp(dir=folder, suffix=".tmp")
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(about, stream, indent=2, ensure_ascii=False)
        os.chmod(new, 0o664)  # the rest of the team can change it too
        os.replace(new, file)
    except OSError as error:
        raise DataError(f"The format can't be saved in the team folder: {error.strerror}.") from error


def team_formats() -> dict[str, ValueFormat]:
    """The formats that the team saved, by name."""
    folder, found = _folder(), {}
    for file in sorted(folder.glob("*.json")) if folder else ():
        try:
            about = json.loads(file.read_text(encoding="utf-8"))
            ranges = tuple(Range(**item) for item in about["ranges"])
            made = ValueFormat(about["name"], ranges, about["missing"], about["other"])
        except (OSError, ValueError, KeyError, TypeError) as error:
            warnings.warn(f"The format in {file.name} can't be read: {error}", stacklevel=2)
            continue
        found[made.name] = made
    return found


def _find(name):
    if isinstance(name, ValueFormat):
        return name
    if not isinstance(name, str):
        raise TypeError("Give a format's name, such as dollar14.2, or one from value_format.")
    if found := _built_in(name):
        return found
    kind = _parse(name)[0].lower()
    if made := team_formats().get(kind):
        return made
    raise ValueError(f"There is no format called {name}. It isn't one of SAS's that work here, or one the team saved.")


def format_table(table: pd.DataFrame, formats: dict, labels: dict | None = None) -> pd.DataFrame:
    """A copy to show or export, with formats applied and column descriptions as headings.

    >>> format_table(totals, {"amount": "dollar14.2", "region": region}, labels={"amount": "Total amount"})

    Both can come from a SAS file: ``dataset.formats`` and ``dataset.labels``. A format that isn't available gives a
    warning, and its column stays as it is.
    """
    names = {str(name).lower(): name for name in table.columns}
    shown, left = table.copy(), []
    for wanted, name in formats.items():
        if not name:
            continue
        if str(wanted).lower() not in names:
            raise KeyError(f"No column {wanted!r}. Found: {', '.join(map(str, table.columns))}")
        column = names[str(wanted).lower()]
        if isinstance(shown[column].dtype, pd.CategoricalDtype):  # labels are already in place
            continue
        try:
            shown[column] = put(table[column], name)
        except ValueError as error:
            left.append(f"{column}: {error}")
    if left:
        warnings.warn("These columns keep their stored values. " + " ".join(left), stacklevel=2)
    headings = {
        names[str(name).lower()]: text for name, text in (labels or {}).items() if text and str(name).lower() in names
    }
    headings = [headings.get(name, name) for name in table.columns]
    if len(set(headings)) != len(headings):
        raise ValueError("Two columns would get the same heading.")
    return shown.set_axis(headings, axis=1)


# --- From PROC FORMAT --------------------------------------------------------------


def formats_from_cntlout(source) -> dict[str, ValueFormat]:
    """Bring in formats from a dataset that ``PROC FORMAT CNTLOUT=`` made: a table, a file or a dataset from ``lib()``.

    Informats, picture formats, and formats that give a value several labels are left out, with a warning.
    """
    if isinstance(source, (str, Path)):
        from .files import read_sas_file

        source = read_sas_file(source).frame
    elif not isinstance(source, pd.DataFrame):
        source = source.read(labels=False)
    table = source.rename(columns=lambda name: str(name).lower())
    if absent := {"fmtname", "start", "label"} - set(table):
        raise ValueError(f"This isn't a dataset from PROC FORMAT. It has no {', '.join(sorted(absent))}.")
    for name, default in (("end", None), ("type", None), ("hlo", ""), ("sexcl", "N"), ("eexcl", "N")):
        if name not in table:
            table[name] = table["start"] if name == "end" else default
    found, left = {}, []
    names = table["fmtname"].astype(str).str.strip()
    kinds = [
        str(kind).strip().upper() if isinstance(kind, str) and kind.strip() else ("C" if name.startswith("$") else "N")
        for kind, name in zip(table["type"], names, strict=True)
    ]
    for (name, kind), rows in table.groupby([names, pd.Series(kinds, table.index)], sort=False):
        if kind not in ("N", "C"):
            left.append(f"{name} ({'a picture' if kind == 'P' else 'an informat'})")
            continue
        name = ("$" if kind == "C" else "") + name.lstrip("$").lower()
        try:
            found[name] = _from_rows(name, rows)
        except ValueError as error:
            left.append(f"{name} ({str(error).rstrip('.')})")
    if left:
        warnings.warn(f"These formats were left out: {', '.join(left)}.", stacklevel=2)
    return found


def _from_rows(name: str, rows: pd.DataFrame) -> ValueFormat:
    text, ranges, missing, other = name.startswith("$"), [], {}, None

    def edge(value):
        value = "" if value is None or value != value else value
        value = value.rstrip() if text and isinstance(value, str) else value
        return value if text else str(value).strip()

    for row in rows.itertuples():
        hlo = row.hlo.upper() if isinstance(row.hlo, str) else ""
        label = row.label if isinstance(row.label, str) else ""
        if "M" in hlo:
            raise ValueError("it can give a value several labels")
        if "F" in hlo:
            raise ValueError("it uses another format for some values")
        if "O" in hlo:
            other = label
            continue
        low, high = edge(row.start), edge(row.end)
        if not text and "L" not in hlo and (low == "" or SPECIAL.fullmatch(low) or re.fullmatch("[A-Z_]", low)):
            missing[low.lstrip(".").upper()] = label
            continue
        ranges.append(
            Range(
                None if "L" in hlo else low if text else float(low),
                None if "H" in hlo else high if text else float(high),
                label,
                row.sexcl == "Y",
                row.eexcl == "Y",
            )
        )
    return ValueFormat(name, tuple(ranges), missing, other)
