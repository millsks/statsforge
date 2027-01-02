"""The made-up tables of the course. They are the same on every computer, so answers can be checked."""

import datetime as dt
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
}
FORMATS = {"OPENED": "DATE9", "PAID": "DATE9", "BALANCE": "DOLLAR12.2", "AMOUNT": "DOLLAR12.2"}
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


TABLES = {
    "accounts": accounts,
    "payments": payments,
    "payments_jan": lambda: payments((1, 1)),
    "payments_feb": lambda: payments((2, 2)),
    "regions": regions,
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
