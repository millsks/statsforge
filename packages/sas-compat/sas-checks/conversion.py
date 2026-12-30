"""Run the Python in the conversion guide, and compare its tables with those that conversion.sas makes.

python conversion.py path/to/folder
"""

import re
import sys
from pathlib import Path

import pandas as pd
from statsforge_sas import compare
from statsforge_sas import datastep as ds

GUIDE = Path(__file__).parents[3] / "docs" / "guides" / "convert-sas-programs.md"
TABLES = ["deposits", "bands", "large", "small", "everything", "latest", "totals", "stats", "regions"]
HALVES = [0.5, 1.5, 2.5, -2.5, 0, -0.4, 1.005, 2.675, 1234.565, -1234.565, 0.285, 1.45, 8.345, 33.335, 1e9 + 0.5, 12.5]


def functions(text: str) -> list[tuple[str, str, str]]:
    """The rows of the guide's table: SAS, Python and the result."""
    table = re.search(r"## Functions.*?\| --- \| --- \| --- \|\n(.*?)\n\n", text, re.S)[1]
    return [re.fullmatch(r"\| `(.*?)` \| `(.*?)` \| `(.*?)` \|", row).groups() for row in table.split("\n")]


def rebuild() -> dict:
    text = GUIDE.read_text(encoding="utf-8")
    names = {}
    for block in re.findall(r"```python\n(.*?)```", text, re.S):
        exec(block, names)  # noqa: S102
    made = {name: names[name] for name in TABLES}
    made["monthly"] = names["monthly"].drop(columns="month")
    result = names["result"]
    made["chi"] = pd.DataFrame({"_PCHI_": [result.statistic], "P_PCHI": [result.pvalue]})
    rows = enumerate(functions(text), start=1)
    made["functions"] = pd.DataFrame({f"f{number:02}": list(eval(code, names)) for number, (_, code, _) in rows})  # noqa: S307
    x = pd.Series(HALVES)
    made["rounding"] = pd.DataFrame(
        {
            "x": x,
            "whole": ds.round_to(x),
            "cents": ds.round_to(x, 0.01),
            "tens": ds.round_to(x, 10),
            "twentieth": ds.round_to(x, 0.05),
        }
    )
    return made


def check(folder) -> dict:
    """Compare every table with the SAS datasets in a folder."""
    files = {path.stem.lower(): path for path in Path(folder).iterdir() if path.suffix.lower() in (".sas7bdat", ".xpt")}
    # SAS keeps the first date of each month, and the guide's Python makes a month.
    return {
        name: compare(table, files[name], ignore=["paid"] * (name == "monthly")) for name, table in rebuild().items()
    }


if __name__ == "__main__":
    results = check(sys.argv[1])
    for name, result in results.items():
        print(f"{name}: {result}\n")
    sys.exit(0 if all(result.matches for result in results.values()) else 1)
