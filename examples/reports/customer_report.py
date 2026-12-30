"""The report from examples/sas-programs/05_formatted_report.sas, in Python. All the data is made up.

python examples/reports/customer_report.py folder/for/the/results
"""

import datetime as dt
import sys
from pathlib import Path

import pandas as pd
from statsforge_sas import datastep as ds
from statsforge_sas import formats as fm
from statsforge_sas.report import Report


def make_data() -> pd.DataFrame:
    """The same rows that 00_make_data.sas makes."""
    regions, rows = {0: "EAST", 1: "WEST", 2: "NORTH", 3: "SOUTH"}, []
    for customer in range(1001, 1041):
        refused, unknown = customer % 11 == 0, customer % 13 == 0
        for month in range(1, 13):
            amount = fm.put(
                pd.Series([50 + (customer * 37 + month * 113) % 900 + customer * month % 100 / 100]), "12.2"
            )
            rows.append(
                {
                    "region": regions[customer % 4],
                    "segment": "PERSONAL" if customer % 3 else "BUSINESS",
                    "score": None if refused or unknown else 500 + customer * 53 % 350,
                    "score_missing": "A" if refused else "",
                    "posted": dt.date(2026, month, 1 + customer * month % 28),
                    "amount": None if customer * month % 97 == 0 else float(amount[0]),
                }
            )
    return pd.DataFrame(rows)


REGION = fm.value_format(
    "$region_name", {"EAST": "Eastern", "WEST": "Western", "NORTH": "Northern", "SOUTH": "Southern"}
)
BAND = fm.value_format(
    "score_band",
    {
        ".A": "Refused",
        ".": "Unknown",
        "low -< 600": "Below 600",
        "600 -< 720": "600 to 719",
        "720 - high": "720 and above",
    },
)


def make_report(table: pd.DataFrame) -> Report:
    table["flagged"] = ds.holds(table["amount"], ">", 850).astype(int)
    table["posted_month"] = ds.intnx("month", pd.to_datetime(table["posted"]), 0)
    table["band"] = BAND(table["score"], table["score_missing"])

    report = Report("Customer activity, 2026", "Made-up data", ["Amounts include deposits and payments."])
    report.summary(
        table,
        rows=["region", "segment"],
        values={"amount": ["sum", "mean"], "flagged": "sum"},
        subtotals=True,
        title="By region",
        formats={"region": REGION, "amount": "dollar14.2", "flagged": "comma8."},
        labels={
            "region": "Region",
            "segment": "Customer type",
            ("amount", "sum"): "Total",
            ("amount", "mean"): "Average",
            ("flagged", "sum"): "Flagged",
        },
    )
    report.summary(
        table,
        rows="band",
        columns="region",
        values={"amount": "sum"},
        count="Count",
        title="By credit score",
        formats={"region": REGION, "amount": "dollar14."},
        labels={"band": "Credit score", ("amount", "sum"): "Total"},
    )
    report.chart(
        table,
        "line",
        x="posted_month",
        y="amount",
        by="region",
        title="By month",
        formats={"region": REGION, "amount": "dollar14."},
        labels={"posted_month": "Month", "amount": "Amount"},
    )
    return report


if __name__ == "__main__":
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    finished = make_report(make_data())
    for name in ("customer_report.xlsx", "customer_report.html", "customer_report.pdf", "customer_report.pptx"):
        print("Saved", finished.save(folder / name))
