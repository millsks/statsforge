"""Compare the helpers with datasets that SAS made. See sas-checks/README.md."""

import datetime as dt
import runpy
import warnings
from pathlib import Path

import pandas as pd
import pyreadstat
import pytest
from statsforge_sas import datastep as ds

CHECKS = runpy.run_path(str(Path(__file__).parents[1] / "sas-checks" / "datastep.py"))
SAVED = Path(__file__).parent / "sas-output"


@pytest.mark.skipif(not (SAVED / "datastep").exists(), reason="nobody has run the programs in sas-checks yet")
def test_results_match_sas():
    results = CHECKS["check"](SAVED / "datastep")
    assert not [str(result) for result in results.values() if not result.matches]


@pytest.mark.skipif(not (SAVED / "formats").exists(), reason="nobody has run the programs in sas-checks yet")
def test_formats_match_sas():
    formats = runpy.run_path(str(Path(__file__).parents[1] / "sas-checks" / "formats.py"))
    assert formats["check"](SAVED / "formats") == []


def inputs() -> dict:
    """The data that the SAS program makes."""
    none = float("nan")
    customers = pd.DataFrame(
        {
            "id": [1, 2, 2, 3, 5, none],
            "region": ["EAST", "WEST", "WEST", "", "east", "EAST"],
            "shared": ["c1", "c2", "c2b", "c3", "c5", "c0"],
            "score": [590, none, none, 600, none, 720],
        }
    )
    days = "31JAN2026 28FEB2026 01MAR2026 29FEB2024 31DEC2025 01JAN2026 11JAN2026 17JAN2026 31AUG2025".split()
    payments = pd.DataFrame(
        {
            "id": [1.0, 1, 1, 2, 2, 2, 4, 4, 4],
            "type": list("DPDPDDDPP"),
            "amount": [100.25, none, -20.5, 40, 60, none, 5, 7.75, 3],
            "shared": [f"p{number}" for number in range(1, 10)],
            "posted": [dt.datetime.strptime(day, "%d%b%Y").date() for day in days],
        }
    )
    quarters = pd.DataFrame(
        {"id": [1, 2, 3, 4], "q1": [1, 1, none, 0], "q2": [2, none, none, none], "q3": [3, 3, none, -5]}
    ).assign(q4=[4, none, none, 2.5])
    return {"customers": customers, "payments": payments, "quarters": quarters}


def rebuild() -> dict:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ds.SasNote)
        return CHECKS["rebuild"](**inputs())


def test_the_python_side_runs():
    """A few results were worked out by hand from the SAS documentation."""
    made = rebuild()
    assert made["merged"]["shared"].tolist() == ["c0", "p1", "p2", "p3", "p4", "p5", "p6", "c3", "p7", "p8", "p9", "c5"]
    assert made["merged_back"]["shared"].tolist()[1:7] == ["c1", "p2", "p3", "c2", "c2b", "p6"]
    assert made["retained"]["total"].tolist() == [100.25, 100.25, 79.75, 40, 100, 100, 5, 12.75, 15.75]
    assert made["retained"]["previous_d"].dropna().tolist() == [100.25, -20.5, 60]
    assert made["sorted"]["id"].dropna().tolist() == [3, 1, 2, 2, 5]
    assert made["conditions"]["below"].tolist() == [False, True, True, True]
    assert made["dates"]["week_n"].tolist()[6:8] == [0, 0]
    assert str(made["dates"]["month_s"][0]) == "2027-02-28 00:00:00"
    assert {len(table) for table in made.values()} == {4, 6, 9, 12}


def test_a_folder_of_results_is_checked(tmp_path):
    """Stands in for SAS: our own results, written the way SAS writes them."""
    for name, table in (inputs() | rebuild()).items():
        table = table.copy()
        for column in table:
            if table[column].dtype == bool:
                table[column] = table[column].astype(float)
        dates = [column for column in table if column == "posted" or column[-2:] in ("_b", "_e", "_s")]
        for column in dates:
            table[column] = ds.to_sas_date(pd.to_datetime(table[column]))
        formats = dict.fromkeys(dates, "DATE9.")
        if name == "dates":
            table["moment"], table["clock"] = ds.to_sas_datetime(table["moment"]), ds.to_sas_time(table["clock"])
            formats |= {"moment": "DATETIME22.2", "clock": "TIME11.2"}
        pyreadstat.write_xport(table, str(tmp_path / f"{name}.xpt"), variable_format=formats, table_name=name[:8])
    results = CHECKS["check"](tmp_path)
    assert len(results) == 10
    assert not [f"{name}: {result}" for name, result in results.items() if not result.matches]

    wrong = rebuild()["across"]
    wrong["total"] += 1
    pyreadstat.write_xport(wrong, str(tmp_path / "across.xpt"), table_name="across")
    assert [name for name, result in CHECKS["check"](tmp_path).items() if not result.matches] == ["across"]
