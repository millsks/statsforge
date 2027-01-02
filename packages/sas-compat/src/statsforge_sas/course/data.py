"""The made-up tables of the course. They are the same on every computer, so answers can be checked."""

import datetime as dt
import math
import os
import tempfile
from pathlib import Path

import pandas as pd
import pyreadstat

LABELS = {
    "ACCT_ID": "Account number",
    "REGION": "Region",
    "SEGMENT": "Kind of customer",
    "SCORE": "Credit score",
    "OPENED": "Day the account was opened",
    "BALANCE": "Balance in dollars",
    "PAY_ID": "Payment number",
    "PAID": "Day it was paid",
    "TYPE": "D for a deposit, W for a withdrawal",
    "AMOUNT": "Amount in dollars",
    "MANAGER": "Manager of the region",
    "TARGET": "Deposits wanted each month, in dollars",
    "LOAN_ID": "Loan number",
    "LOAN": "Amount of the loan in dollars",
    "RATE": "Interest rate in percent",
    "LATE": "1 if a payment was late, and 0 if not",
    "LOANS": "Number of loans",
    "TOTAL": "Total amount in dollars",
    "LATE_RATE": "Share of loans with a late payment",
    "MONTH": "Month",
    "DEPOSITS": "Deposits in whole dollars",
}
FORMATS = {"OPENED": "DATE9", "PAID": "DATE9", "BALANCE": "DOLLAR12.2", "AMOUNT": "DOLLAR12.2", "LOAN": "DOLLAR12."}
REGIONS = ("EAST", "WEST", "NORTH", "SOUTH")
START = dt.date(2026, 1, 1)


def _mixed(number: int, size: int) -> int:
    """Something that looks random and never changes."""
    return (number * 7919 + number * number * 104729 + 13) % 1_000_003 % size


def accounts() -> pd.DataFrame:
    rows = []
    for n in range(60):
        segment = ("PERSONAL", "PERSONAL", "BUSINESS", "STUDENT")[_mixed(n, 4)]
        size = {"PERSONAL": 9000, "BUSINESS": 60000, "STUDENT": 1500}[segment]
        rows.append(
            {
                "ACCT_ID": 1001.0 + n,
                "REGION": "" if n % 17 == 5 else REGIONS[_mixed(n + 100, 4)],
                "SEGMENT": segment,
                "SCORE": None if n % 9 == 4 else 520.0 + _mixed(n + 200, 300),
                "OPENED": dt.date(2015, 1, 1) + dt.timedelta(_mixed(n + 300, 3900)),
                "BALANCE": _mixed(n + 400, size) + _mixed(n + 450, 100) / 100,
            }
        )
    return pd.DataFrame(rows)


def payments(months=(1, 3)) -> pd.DataFrame:
    """Payments from the first month up to the last. A few accounts have none, and two belong to no account."""
    rows = []
    for n in range(300):
        day = START + dt.timedelta(n * 90 // 300)
        rows.append(
            {
                "PAY_ID": 1.0 + n,
                "ACCT_ID": 1099.0 if n in (70, 200) else 1001.0 + _mixed(n + 500, 55),
                "PAID": day,
                "TYPE": "W" if _mixed(n + 600, 10) < 3 else "D",
                "AMOUNT": None if n % 41 == 7 else 20 + _mixed(n + 700, 90000) / 100,
            }
        )
    frame = pd.DataFrame(rows)
    return frame[[months[0] <= day.month <= months[1] for day in frame["PAID"]]].reset_index(drop=True)


def regions() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "REGION": REGIONS,
            "MANAGER": ["Ana", "Ben", "Cam", "Dee"],
            "TARGET": [12000.0, 15000.0, 9000.0, 11000.0],
        }
    )


def loans() -> pd.DataFrame:
    """Loans whose rate falls with the score, and which are late more often with a low one."""
    rows = []
    for n in range(400):
        score, loan = 520 + _mixed(n + 1200, 300), 1000 + 50 * _mixed(n + 1300, 780)
        segment = ("PERSONAL", "PERSONAL", "BUSINESS", "STUDENT")[_mixed(n + 1400, 4)]
        chance = 1 / (1 + math.exp(0.014 * (score - 590) - (0.9 if segment == "BUSINESS" else 0)))
        rows.append(
            {
                "LOAN_ID": 5001.0 + n,
                "REGION": "" if n % 29 == 3 else REGIONS[_mixed(n + 1500, 4)],
                "SEGMENT": segment,
                "SCORE": None if n % 23 == 6 else float(score),
                "LOAN": float(loan),
                "RATE": round(19 - 0.016 * score + 0.00006 * loan + (_mixed(n + 1600, 2001) - 1000) / 900, 2),
                "LATE": float(_mixed(n + 1700, 1000) < 1000 * chance),
            }
        )
    return pd.DataFrame(rows)


def sas_risk() -> pd.DataFrame:
    """Stands in for what a SAS program saved. It's worked out row by row, and not as the lesson does it."""
    found: dict[str, list] = {}
    for one in loans().to_dict("records"):
        if one["REGION"] and not (one["SCORE"] >= 600):  # a missing score is below 600 in SAS
            found.setdefault(one["REGION"], []).append(one)
    return pd.DataFrame(
        {
            "REGION": region,
            "LOANS": float(len(rows)),
            "TOTAL": sum(one["LOAN"] for one in rows),
            "LATE_RATE": sum(one["LATE"] for one in rows) / len(rows),
        }
        for region, rows in sorted(found.items())
    )


def sas_deposits() -> pd.DataFrame:
    """Stands in for SAS output too. Its program rounded to whole dollars."""
    segments = dict(zip(accounts()["ACCT_ID"], accounts()["SEGMENT"], strict=True))
    found: dict[tuple, float] = {}
    for month, months in (("FEB", (2, 2)), ("JAN", (1, 1))):
        for one in payments(months).to_dict("records"):
            segment = segments.get(one["ACCT_ID"])
            if segment and one["TYPE"] == "D" and not math.isnan(one["AMOUNT"]):
                found[month, segment] = found.get((month, segment), 0) + one["AMOUNT"]
    rows = [{"MONTH": one[0], "SEGMENT": one[1], "DEPOSITS": float(round(found[one]))} for one in sorted(found)]
    return pd.DataFrame(rows)


TABLES = {
    "accounts": accounts,
    "payments": payments,
    "payments_jan": lambda: payments((1, 1)),
    "payments_feb": lambda: payments((2, 2)),
    "regions": regions,
    "loans": loans,
    "sas_risk": sas_risk,
    "sas_deposits": sas_deposits,
}


def make(folder: Path):
    """Write the tables as SAS transport files, if they aren't there yet."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, build in TABLES.items():
        file = folder / f"{name}.xpt"
        if file.exists():
            continue
        frame = build()
        handle, new = tempfile.mkstemp(dir=folder, suffix=".tmp")
        os.close(handle)
        pyreadstat.write_xport(
            frame,
            new,
            column_labels=[LABELS[column] for column in frame],
            variable_format={column: kind for column, kind in FORMATS.items() if column in frame},
            table_name=name.upper()[:8],
        )
        os.replace(new, file)
