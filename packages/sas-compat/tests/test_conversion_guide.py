"""The conversion guide's Python runs and prints what the guide shows, and the SAS check has the same SAS code."""

import ast
import contextlib
import io
import re
import runpy
from pathlib import Path

import numpy as np
import pandas as pd
import pyreadstat
import pytest
from statsforge_sas import datastep as ds

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("scipy")

ROOT = Path(__file__).parents[3]
GUIDE = (ROOT / "docs" / "guides" / "convert-sas-programs.md").read_text(encoding="utf-8")
CHECKS = Path(__file__).parents[1] / "sas-checks"
SAVED = Path(__file__).parent / "sas-output" / "conversion"
CHECK = runpy.run_path(str(CHECKS / "conversion.py"))


def printed(code: str, names: dict) -> str:
    """What a notebook cell shows, as plain text."""
    *start, last = ast.parse(code).body
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        if isinstance(last, ast.Expr) and not isinstance(last.value, ast.Call):
            exec(compile(ast.Module(start, []), "guide", "exec"), names)  # noqa: S102
            table = eval(compile(ast.Expression(last.value), "guide", "eval"), names)  # noqa: S307
            print(table.to_string(index=table.index.name is not None))
        else:
            exec(code, names)  # noqa: S102
    return "\n".join(line.rstrip() for line in out.getvalue().splitlines())


@pytest.fixture(scope="module")
def guide() -> dict:
    """Every name that the guide's code makes, after checking what each block prints."""
    names = {}
    blocks = re.findall(r"```python\n(.*?)```(?:\n\n```text\n(.*?)\n```)?", GUIDE, re.S)
    assert len(blocks) > 15
    for code, shown in blocks:
        assert printed(code, names) == shown, code
    return names


def test_the_guides_code_prints_what_it_shows(guide):
    assert guide["everything"]["amount"].count() == 5


def test_sql_and_pandas_agree(guide):
    in_sql = re.search(r"```python\n(totals = duckdb.*?)```", GUIDE, re.S)[1]
    names = {name: guide[name] for name in ("duckdb", "customers", "payments")}
    exec(in_sql, names)  # noqa: S102
    pd.testing.assert_frame_equal(names["totals"], guide["totals"].reset_index(drop=True), check_dtype=False)


@pytest.mark.parametrize(("sas", "python", "result"), CHECK["functions"](GUIDE))
def test_functions(guide, sas, python, result):
    value = eval(python, guide).iloc[0]  # noqa: S307
    if isinstance(value, pd.Timestamp):
        value = f"{value:%Y-%m-%d}"
    elif isinstance(value, float | np.floating):
        value = "missing" if np.isnan(value) else f"{value:.10g}"
    assert str(value) == result


def test_what_the_guide_says_about_sql():
    t = pd.DataFrame({"k": ["a", None], "score": [500, np.nan]})

    connection = duckdb.connect()
    connection.register("t", t)

    def rows(query):
        return connection.sql(query).fetchall()

    assert len(rows("from t where score < 600")) == 1
    assert len(rows("from t where score < 600 or score is null")) == 2
    assert len(rows("from t where score <> 600")) == 1
    assert len(rows("from t as a join t as b on a.k = b.k")) == 1
    assert len(rows("from t as a join t as b on a.k is not distinct from b.k")) == 2
    assert rows("select k from t order by score nulls first")[0] == (None,)
    assert rows("select sum(score) over (partition by 1) from t") == [(500,), (500,)]
    assert rows("select contains('Joanna', 'ann'), date '2026-01-01' < date '2026-01-02'") == [(True, True)]
    assert len(rows("select k from t union all by name select score from t")[0]) == 2
    with pytest.raises(duckdb.BinderException):
        rows("select k, score, sum(score) from t group by k")


def test_what_the_guide_says_about_pandas():
    t = pd.DataFrame({"k": ["a", None], "score": [500, np.nan]})
    assert (t["score"] < 600).tolist() == [True, False]
    assert (t["score"] != 600).tolist() == [True, True]
    assert ds.holds(t["score"], "<", 600).tolist() == [True, True]
    assert len(t.merge(t, on="k")) == 2
    assert t["score"][1:].sum() == 0
    assert np.isnan(t["score"][1:].sum(min_count=1))
    # SAS's usual percentile: the average of two values where the count divides evenly, and otherwise the next one.
    for values, share, expected in [([1, 2, 3, 4], 0.25, 1.5), ([1, 2, 3, 4], 0.9, 4), (range(1, 11), 0.9, 9.5)]:
        assert np.quantile(list(values), share, method="averaged_inverted_cdf") == expected
    wide = pd.DataFrame({"customer_id": [1, 1], "month": ["jan", "feb"], "amount": [5, 6]}).pivot(
        index="customer_id", columns="month", values="amount"
    )
    assert wide["feb"].tolist() == [6]


def test_the_whole_program(guide):
    customers = pd.DataFrame(
        {"customer_id": [1, 2, 3, 4], "region": ["East", "West", "East", "West"], "segment": ["A", "A", "B", "B"]}
    )
    transactions = pd.DataFrame(
        {"customer_id": [1, 1, 2, 3, 3], "type": list("DPDPX"), "amount": [2000, 500, 1500, 250.5, 9]}
    )
    totals, regions = guide["customer_totals"](customers, transactions)
    assert totals["customer_id"].tolist() == [1, 2, 3]  # 1 and 2 tie, and 4 has no transactions
    assert totals["net"].tolist() == [1500, 1500, -250.5]
    assert totals["transactions"].tolist() == [2, 1, 2]
    assert regions["net"].tolist() == [1500, 1249.5]
    assert "$1,249.50" in guide["show"](regions).to_html()


def test_the_sas_check_has_the_guides_code():
    program = (CHECKS / "conversion.sas").read_text(encoding="utf-8")
    blocks = re.findall(r"```sas\n(.*?)```", GUIDE, re.S)
    assert len(blocks) > 8
    assert "\n".join(blocks) in program
    for number, (sas, _, _) in enumerate(CHECK["functions"](GUIDE), start=1):
        assert f"  f{number:02} = {sas};\n" in program
    # Both sides round the same numbers.
    halves = re.search(r"do x = (.*?);", program)[1]
    assert [sum(map(float, number.split(" + "))) for number in halves.split(", ")] == CHECK["HALVES"]


def test_a_folder_of_results_is_checked(tmp_path):
    """Stands in for SAS: our own results, in the kind of file that SAS writes."""
    for name, table in CHECK["rebuild"]().items():
        dates = [column for column in table if pd.api.types.is_datetime64_any_dtype(table[column])]
        table = table.assign(**{column: ds.to_sas_date(table[column]) for column in dates})
        if name == "monthly":
            table.insert(0, "paid", [24111.0, 24138.0])
        pyreadstat.write_xport(
            table, str(tmp_path / f"{name}.xpt"), table_name=name[:8], variable_format=dict.fromkeys(dates, "DATE9.")
        )
    results = CHECK["check"](tmp_path)
    assert len(results) == 13
    assert not [f"{name}: {result}" for name, result in results.items() if not result.matches]


@pytest.mark.skipif(not SAVED.exists(), reason="nobody has run the programs in sas-checks yet")
def test_results_match_sas():
    assert not [str(result) for result in CHECK["check"](SAVED).values() if not result.matches]
