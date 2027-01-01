"""What `statsforge draft` writes code for, where pandas has other rules than SAS.

Drafts import it as ``sas``. Nothing here is only for drafts, so the code can stay as it is after a review.
"""

from pathlib import Path

import numpy as np
import pandas as pd

from . import datastep as ds
from . import formats as fm
from .compare import _plain_values
from .report import MISSING

BLANKS = " !$%&()*+,-./;<^|"  # what SCAN splits at unless told otherwise
SQL_FUNCTIONS = """
    create macro sas_round(number, unit) as sign(number)
        * floor(abs(number) / unit + 0.5 + greatest(abs(number) / unit, 1) * 1e-13)
        * case when unit < 1 then 1.0 / round(1.0 / unit) else unit end;
    create macro sas_near(number, whole) as
        case when abs(number - round(number)) <= 1e-12 then round(number) else whole end;
    create macro sas_int(number) as sas_near(number, trunc(number));
    create macro sas_floor(number) as sas_near(number, floor(number));
    create macro sas_ceil(number) as sas_near(number, ceil(number));
"""
FUZZ = 1e-12  # CEIL, FLOOR and INT take a number this close to a whole one as that


class NotConverted(NotImplementedError):
    """This part of a SAS program still needs a person."""


def todo(line: int, why: str):
    raise NotConverted(f"Line {line} of the SAS program isn't converted yet. {why}")


# --- Tables -----------------------------------------------------------------------


def table(frame: pd.DataFrame, keep=None, drop=None, rename=None) -> pd.DataFrame:
    """A copy the way SAS sees a dataset.

    Column names are in small letters, because capitals don't count in SAS. Blank text is missing, and spaces at the
    end are gone. Days and lengths of time become dates and numbers of days.
    """
    made = frame.reset_index(drop=True).rename(columns=lambda name: str(name).lower())
    if twice := [name for name in made.columns[made.columns.duplicated()]]:
        raise ValueError(f"Two columns are called {twice[0]!r}. Capital letters don't count in SAS.")
    if keep is not None:
        made = made[ds.columns(made, *keep)]
    if drop is not None:
        made = made.drop(columns=ds.columns(made, *drop))
    made = made.rename(columns=rename or {}).copy()
    for name in made.columns:
        values = made[name]
        if pd.api.types.is_timedelta64_dtype(values.dtype):
            days = values / pd.Timedelta(days=1)
            if (days.dropna() % 1 != 0).any():
                raise TypeError(f"{name!r} is a length of time. SAS counts days or seconds, so say which one it is.")
            made[name] = days
        elif pd.api.types.is_bool_dtype(values.dtype) or pd.api.types.is_numeric_dtype(values.dtype):
            made[name] = _numbers(values)
        elif isinstance(values.dtype, pd.CategoricalDtype) or pd.api.types.is_object_dtype(values.dtype):
            made[name] = _tidy(values)
        elif pd.api.types.is_string_dtype(values.dtype):
            made[name] = _tidy(values)
    return made


def _numbers(values: pd.Series) -> pd.Series:
    """Ordinary numbers. Kinds with <NA> give tests that are neither true nor false."""
    plain = isinstance(values.dtype, np.dtype)
    if values.hasnans or (not plain and values.isna().any()):
        return pd.Series(values.to_numpy(dtype=float, na_value=np.nan), index=values.index, name=values.name)
    if pd.api.types.is_bool_dtype(values.dtype):
        return values.astype(int)
    return values if plain else pd.Series(values.to_numpy(), index=values.index, name=values.name)


def _tidy(values: pd.Series) -> pd.Series:
    kind, plain = _plain_values(values, "given")
    if kind == "text":
        return pd.Series(plain, index=values.index, dtype="str")
    if kind == "date":
        return pd.to_datetime(values).astype("datetime64[us]")
    if kind == "number":  # such as decimals from a database
        return pd.Series(plain, index=values.index, dtype=float)
    return values


def put(data: pd.DataFrame, name: str, values, where=None):
    """``name = values`` in a DATA step, on the rows where ``where`` is True. A new column is missing elsewhere."""
    if isinstance(values, pd.Series) and pd.api.types.is_bool_dtype(values.dtype):
        values = values.astype(int)
    if where is None:
        where = pd.Series(True, data.index)
    if name not in data:
        text = isinstance(values, str) or (
            isinstance(values, pd.Series) and ds._plain_values(values, "new")[0] == "text"
        )
        when = isinstance(values, pd.Timestamp) or (
            isinstance(values, pd.Series) and pd.api.types.is_datetime64_dtype(values.dtype)
        )
        kind = "str" if text else "datetime64[us]" if when else float
        data[name] = pd.Series(pd.NaT if when else np.nan, index=data.index, dtype=kind)
    now = data[name]
    if values is None:
        data[name] = now.mask(where)
        return
    if not isinstance(values, pd.Series):
        values = pd.Series([values] * len(data), index=data.index)
    data[name] = values.where(where, now) if where.all() or now[~where].isna().all() else now.where(~where, values)


def check(data: pd.DataFrame, new=(), short=None, numbers=(), text=(), dates=()):
    """Stops where the SAS program would do something else than the draft.

    new: columns that keep their value from row to row. If the table has such a column already, SAS reads it instead.
    short: new text columns, and how long SAS makes them. In a table that has such a column, its own length counts.
    numbers, text, dates: what columns have to hold. SAS changes text to numbers if it must, and Python doesn't.
    """
    for name in new:
        if name in data:
            raise ValueError(
                f"The table already has {name!r}, so SAS reads it on each row and doesn't keep the last value."
            )
    for name, size in (short or {}).items():
        if name in data:
            raise ValueError(
                f"The draft cuts {name!r} to {size} letters, as for a new column. The table already has it, and SAS "
                "uses its length there. Look that up, and change the lines that cut it."
            )
    for names, word, good in ((numbers, "numbers", "number"), (text, "text", "text"), (dates, "dates", "date")):
        for name in names:
            kind = _plain_values(data[name], "given")[0]
            if kind not in (good, "empty"):
                raise TypeError(f"The draft expects {word} in {name!r}, and there is something else.")


def expect(data: pd.DataFrame, *names):
    """The program uses these before it gives them a value, so they are missing there unless the table has them."""
    for name in names:
        if name not in data:
            data[name] = pd.Series(np.nan, index=data.index, dtype=float)


def where(data: pd.DataFrame, test, **expected) -> pd.DataFrame:
    """Only the rows for which ``test`` is true. ``expected`` is what ``check`` takes."""
    check(data, **expected)
    return data[test(data)].reset_index(drop=True)


def check_merge(tables, by, names):
    """Stops if a changed column would stay changed on the next rows.

    In a MERGE, a table with fewer rows in a group than another isn't read again for the other's rows. So when the
    program changes one of its columns, SAS has the changed value on the next row, and this draft the original one.
    """
    by = [by] if isinstance(by, str) else list(by)
    counts = [table.groupby(by, dropna=False).size() for table in tables]
    rows = pd.concat(counts, axis=1).fillna(0)
    most = rows.max(axis=1)
    for name in names:
        for place, table in enumerate(tables):
            if name in table and name not in by and ((rows.iloc[:, place] < most) & (most > 1)).any():
                raise ValueError(
                    f"The program changes {name!r}, and SAS keeps the change for the next rows of the same group. "
                    "Change it before the merge, or give the new value another name, and compare the result with SAS."
                )


def append(base: pd.DataFrame, data: pd.DataFrame) -> pd.DataFrame:
    """PROC APPEND with FORCE. The base decides which columns there are."""
    return pd.concat([base, data.reindex(columns=base.columns)], ignore_index=True)


def last_row(data: pd.DataFrame) -> pd.Series:
    """END= on a SET statement."""
    return pd.Series(np.arange(len(data)) == len(data) - 1, index=data.index)


def summarize(data: pd.DataFrame, stats: dict, by=(), missing=False, formats=None, totals=True) -> pd.DataFrame:
    """The table that OUTPUT makes in PROC MEANS with NWAY, such as ``{"total": ("amount", "sum")}``.

    totals: also have ``_type_`` and ``_freq_``, as in SAS.
    """
    from . import procedures as proc

    wanted = list(dict.fromkeys(column for column, _ in stats.values()))
    asked = list(dict.fromkeys(stat for _, stat in stats.values()))
    found = proc.means(data, wanted, list(by), asked, missing=missing, formats=formats).tables["Summary"]
    first = found[found["variable"] == wanted[0]]
    made = first[list(by)].reset_index(drop=True)
    for name in by:  # a group of missing values has a name there, for people
        if (gone := made[name].map(lambda value: isinstance(value, str) and value == MISSING)).any():
            made[name] = made[name].mask(gone, None)
    if totals:
        made["_type_"] = 2 ** len(by) - 1
        made["_freq_"] = first["n_obs"].to_numpy() if by else len(data)
    for name, (column, stat) in stats.items():
        made[name] = found.loc[found["variable"] == column, stat].to_numpy()
    return made


def counts(data: pd.DataFrame, names, missing=False, weight=None) -> pd.DataFrame:
    """The table that OUT= makes in PROC FREQ. Groups with a missing value are in it, but don't count in the percent."""
    names = [names] if isinstance(names, str) else list(names)
    each = data[weight].fillna(0) if weight else pd.Series(1, index=data.index)
    groups = data[names].assign(count=each).groupby(names, dropna=False, sort=False)["count"].sum().reset_index()
    groups = ds.sort(groups[groups["count"] > 0], names)
    counted = groups["count"].where(missing | groups[names].notna().all(axis=1))
    groups["percent"] = 100 * counted / counted.sum()
    return groups


def saved(folder, name: str) -> pd.DataFrame:
    """A table that SAS saved in a folder, for a comparison."""
    from .library import Dataset

    for file in sorted(Path(folder).glob("*")):
        if file.stem.lower() == name.lower() and file.suffix.lower() in (".sas7bdat", ".xpt", ".parquet"):
            return Dataset(name, file).read()
    raise FileNotFoundError(f"There is no {name}.sas7bdat in {folder}. Save it in SAS first.")


def transpose(data: pd.DataFrame, var, by=(), id_=None, prefix="", name="_name_") -> pd.DataFrame:
    """PROC TRANSPOSE. One row for each group and each column in ``var``."""
    var, by = list(var), list(by)
    if id_ is not None and not pd.api.types.is_numeric_dtype(data[id_].dtype) and not _is_text(data[id_]):
        raise TypeError(f"{id_!r} doesn't hold text or numbers, and SAS names columns by its format. Use put() first.")
    groups = list(data.groupby(by, sort=False, dropna=False)) if by else [((), data)]
    rows, order = [], []
    for key, part in groups:
        for column in var:
            row = {**dict(zip(by, key, strict=True)), name: column}
            for place, (_, line) in enumerate(part.iterrows(), start=1):
                if id_ is None:
                    called = f"{prefix or 'col'}{place}"
                elif pd.isna(line[id_]):
                    continue  # SAS leaves these out, and says so in its log
                else:
                    called = _column_name(line[id_], prefix)
                if called in row:
                    raise ValueError(f"{line[id_]!r} comes twice in one group. SAS stops there too, unless it has LET.")
                row[called] = line[column]
                if called not in order:
                    order.append(called)
            rows.append(row)
    return pd.DataFrame(rows, columns=[*by, name, *order])


def _column_name(value, prefix: str) -> str:
    text = str(value).strip() if isinstance(value, str) else fm.put(pd.Series([value]), "best12.").iloc[0]
    made = "".join(letter if letter.isascii() and (letter.isalnum() or letter == "_") else "_" for letter in text)
    return (prefix + made if prefix or not made[:1].isdigit() else "_" + made).lower()


def _is_text(values: pd.Series) -> bool:
    return _plain_values(values, "given")[0] in ("text", "empty")


def sql(query: str, _values=None, **tables) -> pd.DataFrame:
    """PROC SQL, in DuckDB. Each table has the name that you give it here. A division by zero is missing, as in SAS."""
    try:
        import duckdb
    except ImportError:
        raise ImportError("This needs DuckDB. Add it to your project with `pixi add python-duckdb`.") from None

    with duckdb.connect() as connection:
        connection.execute("SET ieee_floating_point_ops = false")
        connection.execute(SQL_FUNCTIONS)
        for name, frame in tables.items():
            connection.register(name, frame)
        found = connection.execute(query, _values) if _values else connection.execute(query)
        names = [str(column[0]).lower() for column in found.description]
        frame = found.df().set_axis(names, axis=1)
    return table(frame.loc[:, ~frame.columns.duplicated()])  # SAS keeps the first of two with the same name


def show(result, title: str = ""):
    """What a PROC prints. In a notebook it looks like a table."""
    try:
        from IPython import get_ipython
        from IPython.display import Markdown, display
    except ImportError:
        get_ipython = None
    if get_ipython and get_ipython() is not None:
        if title:
            display(Markdown(f"**{title}**"))
        display(result)
        return
    if title:
        print(f"\n{title}")
    for part in result.tables.values() if hasattr(result, "tables") else [result]:
        print(part.to_string(index=False))


def place(values, size: int, where=None) -> pd.Series:
    """Which element of an array each row uses. SAS stops at a row that asks for one that isn't there."""
    wrong = ~values.isin(range(1, size + 1))
    if where is not None:
        wrong &= where
    if wrong.any():
        raise ValueError(f"A row uses element {values[wrong].iloc[0]} of an array with {size}. SAS stops there too.")
    return values


# --- Rows that remember --------------------------------------------------------------


def hold(values, when) -> pd.Series:
    """A retained variable that gets a new value on some rows, and keeps it until the next one."""
    places = pd.Series(np.where(when, np.arange(len(when)), np.nan)).ffill()
    return ds._take(values.reset_index(drop=True), places.fillna(-1).to_numpy(int)).set_axis(values.index)


# --- Functions -------------------------------------------------------------------------


def missing(values) -> pd.Series:
    """MISSING. Blank text counts."""
    return ~ds._present(values.reset_index(drop=True)).set_axis(values.index)


def true(values) -> pd.Series:
    """IF with a number: neither 0 nor missing."""
    return values.fillna(0) != 0


def divide(one, two):
    """Missing where SAS would divide by zero."""
    if isinstance(two, pd.Series):
        two = two.where(two != 0)
    return one / two


def whole(values):
    """INT."""
    return _close(np.trunc(values), values)


def ceil(values):
    return _close(np.ceil(values), values)


def floor(values):
    return _close(np.floor(values), values)


def _close(result, values):
    near = np.round(values)
    return result.where((values - near).abs() > FUZZ, near)


def log(values):
    return np.log(values.where(values > 0))


def log10(values):
    return np.log10(values.where(values > 0))


def sqrt(values):
    return np.sqrt(values.where(values >= 0))


def first(*values) -> pd.Series:
    """COALESCE and COALESCEC."""
    found, *others = values
    for other in others:
        found = found.where(~missing(found), other)
    return found


def choose(condition, yes, no) -> pd.Series:
    """IFN and IFC."""
    return pd.Series(np.where(condition, yes, no), index=condition.index)


def mdy(month, day, year) -> pd.Series:
    """Missing if there is no such day."""
    index = next(part.index for part in (month, day, year) if isinstance(part, pd.Series))
    parts = pd.DataFrame({"year": year, "month": month, "day": day}, index=index)
    return pd.to_datetime(parts, errors="coerce").astype("datetime64[us]")


def intck(interval: str, start, end) -> pd.Series:
    """INTCK, as an ordinary number that is missing where a date is."""
    return _numbers(ds.intck(interval, start, end))


def shown(values, format_) -> pd.Series:
    """PUT. A missing number is a period, as SAS shows it."""
    found = fm.put(values, format_)
    if _is_text(values):
        return found
    return found.where(found.notna() | values.notna(), ".")


def scan(values, n: int, at: str = BLANKS) -> pd.Series:
    """The n-th word. Separators that come together count once, and a negative n counts from the end."""

    def word(text):
        words = "".join("\0" if letter in at else letter for letter in text).split("\0")
        words = [one for one in words if one]
        return words[n - 1 if n > 0 else n] if 0 < abs(n) <= len(words) else None

    return values.map(word, na_action="ignore").astype("str").replace("", None)


def index(values, part: str) -> pd.Series:
    """INDEX and FIND: where the part begins, from 1, or 0."""
    return values.str.find(part).fillna(-1).astype(int) + 1


def length(values) -> pd.Series:
    """LENGTH, which is 1 for blank text."""
    return values.str.rstrip(" ").str.len().fillna(1).clip(lower=1).astype(int)


def compress(values, letters: str = " ") -> pd.Series:
    """Takes these letters out."""
    return values.str.translate({ord(letter): None for letter in letters})


def number(values) -> pd.Series:
    """INPUT with COMMA, DOLLAR or an ordinary informat. Text that is no number becomes missing."""
    plain = values.str.replace(r"[,$%\s]", "", regex=True).str.replace(r"^\((.*)\)$", r"-\1", regex=True)
    return pd.to_numeric(plain, errors="coerce").astype(float)


def cats(*values, sep: str = "") -> pd.Series:
    """CATS, and CATX with ``sep``. Missing parts are left out, without their separator."""
    index = next(part.index for part in values if isinstance(part, pd.Series))
    parts = [_words(part, index) for part in values]
    joined = [sep.join(one for one in row if one) for row in zip(*parts, strict=True)]
    return pd.Series(joined, index=index, dtype="str").replace("", None)


def _words(part, index) -> list:
    if not isinstance(part, pd.Series):
        part = pd.Series([part] * len(index), index=index)
    if not _is_text(part):
        part = fm.put(part, "best12.").where(part.notna(), None)
    return ["" if text is None or text != text else str(text).strip() for text in part]
