"""How long does common work on a large table take, and how much memory? Each piece runs in a process of its own.

    pixi run time-work --rows 1000000 10000000

``same-work.sas`` does the same in SAS, for someone who has it. Check your license before you share those times.
"""

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import psutil

ROOT = Path(__file__).parents[2]
REGIONS = ["EAST", "WEST", "NORTH", "SOUTH", "CENTRAL", "ABROAD", "ONLINE", "BRANCH", "PARTNER", "OTHER"]


def make(folder: Path, rows: int):
    """Trades, and the customers who made them: one customer for every ten trades."""
    random, customers = np.random.default_rng(62), rows // 10
    amount, balance = random.gamma(2, 500, rows), random.normal(5000, 1500, rows)
    age, score = random.integers(18, 90, rows), random.normal(650, 80, rows)
    trades = pd.DataFrame(
        {
            "customer": random.integers(0, customers, rows),
            "region": pd.Series(np.array(REGIONS)[random.integers(0, 10, rows)], dtype="str"),
            "amount": amount.round(2),
            "balance": balance.round(2),
            "age": age,
            "score": score.round(1),
            "risk": (0.02 * amount - 0.001 * balance + 0.1 * age - 0.01 * score + random.normal(0, 5, rows)).round(3),
        }
    )
    trades.to_parquet(folder / "trades.parquet")
    names = random.permutation(customers)
    about = {"customer": names, "segment": names % 7, "since": 1990 + names % 35}
    pd.DataFrame(about).to_parquet(folder / "customers.parquet")


# Two kinds of work. The first gets tables that are in memory already, and the second reads the files too.


def sort(trades, customers):
    from statsforge_sas import datastep

    return datastep.sort(trades, ["region", "customer", "amount"])


def join(trades, customers):
    from statsforge_sas import datastep

    return datastep.merge(trades, customers, by="customer")


def summarize(trades, customers):
    from statsforge_sas import procedures

    return procedures.means(trades, ["amount", "balance"], "region", ("n", "mean", "std", "min", "max", "median"))


def count(trades, customers):
    from statsforge_sas import procedures

    return procedures.freq(trades, "region")


def regression(trades, customers):
    from statsforge_sas import procedures

    return procedures.reg(trades, "risk", ["amount", "balance", "age", "score"], plots=False)


# The names of the files are our own.
def duckdb_sort(trades, customers):
    return duckdb.sql(f"SELECT * FROM '{trades}' ORDER BY region, customer, amount").df()  # noqa: S608


def duckdb_join(trades, customers):
    return duckdb.sql(f"SELECT * FROM '{trades}' JOIN '{customers}' USING (customer)").df()  # noqa: S608


def duckdb_summarize(trades, customers):
    totals = ", ".join(
        f"{total}({column})"
        for column in ("amount", "balance")
        for total in ("count", "avg", "stddev", "min", "max", "median")
    )
    return duckdb.sql(f"SELECT region, {totals} FROM '{trades}' GROUP BY region").df()  # noqa: S608


# What to run, and what the same is called in SAS. The ones with DuckDB read the files themselves.
WORK = {
    "Sort by three columns": (sort, "PROC SORT"),
    "Join with customers": (join, "MERGE, BY"),
    "Summarize by region": (summarize, "PROC MEANS"),
    "Count by region": (count, "PROC FREQ"),
    "Regression on four columns": (regression, "PROC REG"),
    "Sort, with DuckDB": (duckdb_sort, ""),
    "Join, with DuckDB": (duckdb_join, ""),
    "Summarize, with DuckDB": (duckdb_summarize, ""),
}


def one(name: str, folder: Path) -> dict:
    """In this process, so that the memory is what this piece of work needed."""
    work = WORK[name][0]
    files = folder / "trades.parquet", folder / "customers.parquet"
    given = files if name.endswith("DuckDB") else tuple(pd.read_parquet(file) for file in files)
    import statsforge_sas.datastep
    import statsforge_sas.procedures  # noqa: F401

    process = psutil.Process()
    loaded = process.memory_info().rss
    began, used = time.perf_counter(), process.cpu_times()
    work(*given)
    seconds, now = time.perf_counter() - began, process.cpu_times()
    import resource

    most = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    cores = (now.user + now.system - used.user - used.system) / seconds
    return {"seconds": round(seconds, 2), "cores": round(cores, 1), "loaded_mb": loaded >> 20, "most_mb": most >> 20}


def main():
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--rows", type=int, nargs="+", default=[1_000_000, 10_000_000])
    parser.add_argument("--times", type=int, default=3, help="how often to run each, to report the middle one")
    parser.add_argument("--one", nargs=2, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.one:
        print(json.dumps(one(options.one[0], Path(options.one[1]))))
        return
    found = {}
    for rows in options.rows:
        with tempfile.TemporaryDirectory() as folder:
            make(Path(folder), rows)
            for name in WORK:
                tries = []
                for _ in range(options.times):
                    command = [sys.executable, __file__, "--one", name, folder]
                    done = subprocess.run(command, capture_output=True, text=True)  # noqa: S603
                    if done.returncode:
                        why = done.stderr.strip().splitlines()[-1:] or [f"it stopped with {done.returncode}"]
                        print(f"{rows:,} rows, {name}: {why[0]}", flush=True)
                        break
                    tries.append(json.loads(done.stdout))
                else:
                    found.setdefault(name, {})[rows] = sorted(tries, key=lambda each: each["seconds"])[len(tries) // 2]
    memory = round(psutil.virtual_memory().total / 2**30)
    about = {"cores": os.cpu_count(), "memory_gb": memory, "system": platform.platform()}
    file = ROOT / ".dev" / "performance" / "work.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps({"about": about, "work": found}, indent=1))
    print(f"\nOn {about['cores']} cores with {memory} GB\n")
    print("| Work | In SAS | " + " | ".join(f"{rows:,} rows | Memory" for rows in options.rows) + " |")
    print("|---|---" + "|---|---" * len(options.rows) + "|")
    for name, each in found.items():
        cells = [
            f"{each[rows]['seconds']} s | {each[rows]['most_mb'] / 1024:.1f} GB" if rows in each else "– | –"
            for rows in options.rows
        ]
        print(f"| {name} | {WORK[name][1]} | " + " | ".join(cells) + " |")
    raise SystemExit(0 if all(len(found.get(name, {})) == len(options.rows) for name in WORK) else 1)


if __name__ == "__main__":
    main()
