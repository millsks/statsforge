"""Rebuild what formats.sas makes, and compare the two.

python formats.py path/to/folder
"""

import sys
import warnings
from pathlib import Path

import pandas as pd
from statsforge_sas import formats as fm
from statsforge_sas.files import read_sas_file

NUMBERS = [0, 1, -1, 2.5, -2.5, 0.125, 1.005, 1234.5, -1234.565, 1234567.891, 1 / 3, 2 / 3, 0.1 + 0.2, -0.001]
NUMBERS += [0.0001234567, 0.00001234567891, 0.00000015, 99999.995, 1e9, 123456789012, 1234567890123456, 1e20, -1e15]
DATES = [0, 1, -1, 21915, 24137, 24166, 24200, 24471, -36524]
MOMENTS = [0, 0.5, 59.996, -1, 45045.25, 1893456000, 2085507605.25, 2085523199.75]
CLOCKS = [0, 29, 30, 59, 3599, 32850, 45045.25, 86399]
SCORES = [None, 0, 599, 599.9999999999999, 600, 719.5, 720, 720.0000000000001, 850, -5]

# Column: format. The names in the SAS program are the same.
NUMBER_FORMATS = {
    "best12": "best12.",
    "best8": "best8.",
    "w12": "12.",
    "w14_2": "14.2",
    "comma20": "comma20.2",
    "dollar20": "dollar20.2",
    "commax20": "commax20.2",
    "percent20": "percent20.1",
    "percntn": "percentn20.1",
    "negparen": "negparen20.2",
    "z20": "z20.2",
}
DATE_FORMATS = {
    name.replace("_", ""): f"{name.replace('_', '')}."
    for name in "date5 date7 date9 date11 mmddyy6 mmddyy8 mmddyy10 ddmmyy10 ddmmyyp10 yymmdd8 yymmdd10 yymmddn8 "
    "monyy5 monyy7 yymm7 yymmd7 yymmn6 yyq4 yyq6 year2 year4 month2 day2 qtr1 weekday1 monname9 downame9 worddate12 "
    "worddate18 worddatx18 weekdate29 weekdatx29 julian5 julian7".split()
}
MOMENT_FORMATS = {"dt16": "datetime16.", "dt18": "datetime18.", "dt19": "datetime19.", "dt20": "datetime20."}
MOMENT_FORMATS |= {"dt22_2": "datetime22.2", "dtdate9": "dtdate9.", "iso": "e8601dt19."}
CLOCK_FORMATS = {"time8": "time8.", "time11_2": "time11.2", "hhmm5": "hhmm5.", "tod8": "tod8."}
BANDS = {"low -< 600": "Below 600", "600 -< 720": "600 to 719", "720 - high": "720 and above", ".": "Unknown"}


def control() -> pd.DataFrame:
    """What PROC FORMAT should write for the formats in the program, as far as Statsforge reads it."""
    return pd.DataFrame(
        [
            ("BAND", ".", ".", "Unknown", "N", "N", "N", ""),
            ("BAND", "LOW", "600", "Below 600", "N", "N", "Y", "L"),
            ("BAND", "600", "720", "600 to 719", "N", "N", "Y", ""),
            ("BAND", "720", "HIGH", "720 and above", "N", "N", "N", "H"),
        ],
        columns=["FMTNAME", "START", "END", "LABEL", "TYPE", "SEXCL", "EEXCL", "HLO"],
    )


def rebuild() -> dict:
    made = {}
    for name, values, wanted in (
        ("numbers", NUMBERS, NUMBER_FORMATS),
        ("dates", DATES, DATE_FORMATS),
        ("moments", MOMENTS, MOMENT_FORMATS),
        ("clocks", CLOCKS, CLOCK_FORMATS),
    ):
        made[name] = pd.DataFrame({column: fm.put(pd.Series(values), kind) for column, kind in wanted.items()})
    made["bands"] = pd.DataFrame({"band": fm.value_format("band", BANDS)(pd.Series(SCORES)).astype(str)})
    return made


def check(folder) -> list[str]:
    """Every value that differs from SAS."""
    files = {path.stem.lower(): path for path in Path(folder).iterdir() if path.suffix.lower() in (".sas7bdat", ".xpt")}
    different = []
    for name, ours in rebuild().items():
        theirs = read_sas_file(files[name]).frame.rename(columns=str.lower)
        for column in ours:
            pairs = zip(ours[column], theirs[column], strict=True)
            for row, (left, right) in enumerate(pairs):
                # Statsforge leaves out the spaces that line up a column, and those inside parentheses.
                if (left or "").replace("( ", "(") != str(right or "").strip().replace(
                    " ", "" if "(" in str(right) else " "
                ):
                    different.append(f"{name}.{column}, row {row + 1}: {left!r} here, {right!r} in SAS")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        band = fm.formats_from_cntlout(files["control"])["band"]
    if band != fm.value_format("band", BANDS):
        different.append(f"control: {band}")
    return different


if __name__ == "__main__":
    found = check(sys.argv[1])
    print("\n".join(found) or "Everything matches.")
    sys.exit(bool(found))
