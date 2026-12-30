"""Rebuild what datastep.sas makes, with the Python helpers, and compare the two.

python datastep.py path/to/folder
"""

import sys
import warnings
from pathlib import Path

import pandas as pd
from statsforge_sas import compare
from statsforge_sas import datastep as ds
from statsforge_sas.files import read_sas_file


def rebuild(customers, payments, quarters) -> dict:
    """The same results as the SAS program, from the same inputs."""
    made = {}
    flags = ["in_customers", "in_payments"]
    made["merged"] = ds.merge(customers, payments, by="id", flags=flags)
    made["merged_back"] = ds.merge(payments, customers, by="id", flags=flags[::-1])
    made["merged_three"] = ds.merge(quarters, customers.drop(columns="score"), payments.drop(columns="posted"), by="id")
    made["sorted"] = ds.sort(customers, ["region", "id"], descending=["id"])
    made["first_rows"] = ds.sort(customers, "region", nodupkey=True)

    edge = ds.first_last(payments, ["id", "type"], notsorted=True)
    made["edges"] = payments.join(edge.set_axis([name.replace(".", "_") for name in edge], axis=1))

    first, amount = ds.first_last(payments, "id")["first.id"], payments["amount"]
    made["retained"] = payments.assign(
        low=ds.running(amount, "min", reset=first),
        high=ds.running(amount, "max", reset=first),
        latest=ds.running(amount, "last", reset=first),
        previous=ds.lag(amount).mask(first),
        before_that=ds.lag(amount, 2),
        previous_d=ds.lag(amount, when=payments["type"] == "D"),
        change=ds.dif(amount),
        total=ds.running(amount, "sum", reset=first),
        count=ds.running(amount, "count", reset=first),
    )

    q = quarters[ds.columns(quarters, "q1-q4")]
    made["across"] = quarters.assign(
        total=ds.row_sum(q),
        total_zero=ds.row_sum(q, 0),
        average=ds.row_mean(q),
        lowest=ds.row_min(q),
        highest=ds.row_max(q),
        present=ds.row_n(q),
        absent=ds.row_nmiss(q),
    )
    made["conditions"] = quarters.assign(
        below=ds.holds(q["q2"], "<", 2),
        at_most=ds.holds(q["q2"], "<=", q["q4"]),
        equal=ds.holds(q["q2"], "=", q["q4"]),
        not_equal=ds.holds(q["q2"], "ne", 1),
        negative=ds.holds(q["q3"], "<", 0),
    )

    posted, dates = pd.to_datetime(payments["posted"]), {}
    for name in ("day", "week", "month", "qtr", "semiyear", "year"):
        dates[f"{name}_b"] = ds.intnx(name, posted, 1)
        dates[f"{name}_e"] = ds.intnx(name, posted, -2, "end")
        dates[f"{name}_s"] = ds.intnx(name, posted, 13, "same")
        dates[f"{name}_n"] = ds.intck(name, pd.Timestamp("2026-01-15"), posted)
    number = ds.to_sas_date(posted)
    seconds = 13 * 3600 + 30 * 60 + 5.25
    dates |= {
        "number": number,
        "moment": ds.from_sas_datetime(number * 86400 + seconds),
        "clock": ds.from_sas_time(number * 0 + seconds),
    }
    made["dates"] = pd.DataFrame({"posted": posted, **dates})
    return made


def check(folder) -> dict:
    """Compare every result with the SAS datasets in a folder."""
    folder = Path(folder)
    files = {path.stem.lower(): path for path in folder.iterdir() if path.suffix.lower() in (".sas7bdat", ".xpt")}
    inputs = {name: read_sas_file(files[name]).frame for name in ("customers", "payments", "quarters")}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ds.SasNote)
        made = rebuild(**inputs)
    return {name: compare(table, files[name]) for name, table in made.items()}


if __name__ == "__main__":
    results = check(sys.argv[1])
    for name, result in results.items():
        print(f"{name}: {result}\n")
    sys.exit(0 if all(result.matches for result in results.values()) else 1)
