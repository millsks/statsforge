"""The procedures against results that SAS and NIST publish. docs/guides/procedures.md links to each."""

import math
import re
import runpy
from pathlib import Path

import numpy as np
import openpyxl
import pandas as pd
import pytest
from docx import Document
from pptx import Presentation

pytest.importorskip("scipy")

from statsforge_sas import formats as fm
from statsforge_sas import procedures as proc
from statsforge_sas.report import Report
from statsforge_sas.report_chart import picture
from statsforge_sas.report_plots import _edges

ROOT = Path(__file__).parents[3]
PUPILS = """69.0 112.5 14 M,56.5 84.0 13 F,65.3 98.0 13 F,62.8 102.5 14 F,63.5 102.5 14 M,57.3 83.0 12 M,59.8 84.5 12 F,
62.5 112.5 15 F,62.5 84.0 13 M,59.0 99.5 12 M,51.3 50.5 11 F,64.3 90.0 14 F,56.3 77.0 12 F,66.5 112.0 15 F,
72.0 150.0 16 M,64.8 128.0 12 M,67.0 133.0 15 M,57.5 85.0 11 M,66.5 112.0 15 M"""
PATIENTS = """PF68:1N BM74:16N PF67:30N PM66:26Y BF67:28N BF77:16N AF71:12N BF72:50N BF76:9Y AM71:17Y AF63:27N AF69:18Y
BF66:12N AM62:42N PF64:1Y AF64:17N PM74:4N AF72:25N PM70:1Y BM66:19N BM59:29N AF64:30N AM70:28N AM69:1N BF78:1N PM83:1Y
BF69:42N BM75:30Y PM77:29Y PF79:20Y AM70:12N AF69:12N BF65:14N BM70:1N BM67:23N AM76:25Y PM78:12Y BM77:1Y BF69:24N
PM66:4Y PF65:29N PM60:26Y AM78:15Y BM75:21Y AF67:11N PF72:27N PF70:13Y AM75:6Y BF65:7N PF68:27Y PM68:11Y PM67:17Y
BM70:22N AM65:15N PF67:1Y AM67:10N PF72:11Y AF74:1N BM80:21Y AF69:3N"""


@pytest.fixture(autouse=True)
def no_team(monkeypatch):
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER", raising=False)


@pytest.fixture(scope="module")
def pupils():
    rows = [row.split() for row in PUPILS.replace("\n", "").split(",")]
    table = pd.DataFrame(rows, columns=["Height", "Weight", "Age", "Sex"])
    return table.astype({"Height": float, "Weight": float, "Age": int})


@pytest.fixture(scope="module")
def patients():
    rows = re.findall(r"([ABP])([FM])(\d+):(\d+)([NY])", PATIENTS)
    table = pd.DataFrame(rows, columns=["Treatment", "Sex", "Age", "Duration", "Pain"])
    assert len(table) == 60
    return table.astype({"Age": int, "Duration": int}).assign(Pain=table["Pain"].map({"N": "No", "Y": "Yes"}))


def values(frame, name="value"):
    return dict(zip(frame.iloc[:, 0], frame[name], strict=True))


def shown(result, title):
    """A table as people see it."""
    table = next(part for part in result.parts if getattr(part, "title", None) == title)
    return list(zip(*(column.shown for column in table.columns), strict=True))


# --- Published results -------------------------------------------------------------------


def test_univariate_matches_sas():
    """Test scores from the Base SAS guide. One of the 12 rows is out of order there, and doesn't matter."""
    scores = pd.DataFrame({"Test1": [94, 51, 95, 63, 79, 92, 75, 89, 80, 71, 75, 87]})
    result = proc.univariate(scores, "Test1")
    moments = values(result.tables["Moments"])
    published = {"N": 12, "Mean": 79.25, "Std Deviation": 13.3152339, "Variance": 177.295455, "Skewness": -0.7841891}
    published |= {"Kurtosis": 0.27709746, "Uncorrected SS": 77317, "Corrected SS": 1950.25}
    published |= {"Coeff of Variation": 16.801557, "Std Error Mean": 3.84377695, "Sum Observations": 951}
    assert {name: moments[name] for name in published} == pytest.approx(published, rel=1e-7)
    basic = values(result.tables["BasicMeasures"])
    assert (basic["Median"], basic["Mode"], basic["Quartile Range"], basic["Range"]) == (79.5, 75, 17.5, 44)
    assert list(result.tables["Quantiles"]["value"]) == [95, 95, 95, 94, 90.5, 79.5, 73, 63, 51, 51, 51]
    location = result.tables["TestsForLocation"]
    assert location["value"].tolist() == pytest.approx([20.61774, 6, 39], abs=5e-6)
    assert [f"{p:.4f}" for p in location["p"]] == ["0.0000", "0.0005", "0.0005"]
    extremes = result.tables["ExtremeObs"]
    assert extremes["low"].tolist() == [51, 63, 71, 75, 75] and extremes["high"].tolist() == [87, 89, 92, 94, 95]


def test_a_signed_rank_test_with_ties_matches_sas():
    change = pd.DataFrame({"change": [-3, 14, 2, 12, -5, -37, 3, -7, -3, 6, -5, -14]})
    result = proc.univariate(change, "change", plots=False)
    found = result.tables["TestsForLocation"]
    assert found["value"].tolist() == pytest.approx([-0.80079, -1, -8.5], abs=5e-6)
    assert [round(p, 4) for p in found["p"]] == [0.4402, 0.7744, 0.5278]
    assert "smallest of 2 modes" in " ".join(getattr(part, "text", "") for part in result.parts)


@pytest.mark.parametrize(
    ("x", "mean", "std"),
    [([10000001, 10000003, 10000002], 10000002, 1), ([1.2, *[1.1, 1.3] * 500], 1.2, 0.1)],
)
def test_means_match_nist_where_rounding_is_hard(x, mean, std):
    """NIST's NumAcc1 and NumAcc2."""
    found = proc.means(pd.DataFrame({"x": x}), "x").tables["Summary"].iloc[0]
    assert (found["mean"], found["std"]) == pytest.approx((mean, std), rel=1e-12)


def chi(result):
    table = result.tables["ChiSq"]
    return [round(value, 4) for value in table["value"]], [round(p, 4) for p in table["p"].dropna()]


def test_freq_matches_sas_for_two_by_two():
    diet = pd.DataFrame({"diet": list("HHLL"), "disease": ["Yes", "No", "Yes", "No"], "count": [11, 4, 2, 6]})
    result = proc.freq(diet, "diet * disease", weight="count", chisq=True, order="data")
    found, chances = chi(result)
    assert found == [4.9597, 5.0975, 3.1879, 4.7441, 0.4644, 0.4212, 0.4644]
    assert chances == [0.0259, 0.0240, 0.0742, 0.0294]
    fisher = result.tables["FishersExact"]["value"].round(4).tolist()
    assert fisher == [11, 0.9967, 0.0367, 0.0334, 0.0393]
    first = result.tables["CrossTabFreqs"].iloc[0]
    cell = first[["percent", "row_percent", "col_percent"]].astype(float).round(2).tolist()
    assert (first["frequency"], *cell) == (11, 47.83, 73.33, 84.62)
    assert any("50% of the cells" in getattr(part, "text", "") for part in result.parts)


@pytest.mark.parametrize(
    ("counts", "published", "chances", "exact"),
    [
        ((67, 39, 67, 50), [0.8189, 0.8202, 0.5899, 0.8153], [0.3655, 0.3651, 0.4425, 0.3666], [0.0726, 0.4122]),
        ((27, 14, 29, 35), [4.2366, 4.2903, 3.4515, 4.1963], [0.0396, 0.0383, 0.0632, 0.0405], [0.0196, 0.0467]),
        ((23, 53, 10, 32), [0.5593, 0.5681, 0.2848, 0.5545], [0.4546, 0.4510, 0.5936, 0.4565], [0.1311, 0.5245]),
    ],
)
def test_freq_matches_sas_for_summer_school(counts, published, chances, exact):
    school = pd.DataFrame({"internship": list("nnyy"), "enrollment": list("nyny"), "count": counts})
    result = proc.freq(school, "internship*enrollment", weight="count", chisq=True)
    assert chi(result)[0][:4] == published and chi(result)[1] == chances
    assert result.tables["FishersExact"]["value"].round(4).tolist()[-2:] == exact


def test_reg_matches_sas(pupils):
    result = proc.reg(pupils, "Weight", "Height")
    anova = result.tables["ANOVA"]
    assert anova["ss"].round(5).tolist() == [7193.24912, 2142.48772, 9335.73684]
    assert (round(anova["ms"][1], 5), round(anova["f"][0], 2), anova["df"].tolist()) == (126.02869, 57.08, [1, 17, 18])
    fit = values(result.tables["FitStatistics"])
    assert [round(value, 5) for value in fit.values()][:3] == [11.22625, 100.02632, 11.22330]
    assert (round(fit["R-Square"], 4), round(fit["Adj R-Sq"], 4)) == (0.7705, 0.7570)
    found = result.tables["ParameterEstimates"]
    assert found["estimate"].round(5).tolist() == [-143.02692, 3.89903]
    assert found["stderr"].round(5).tolist() == [32.27459, 0.51609]
    assert found["t"].round(2).tolist() == [-4.43, 7.55] and round(found["p"][0], 4) == 0.0004
    assert shown(result, "Parameter estimates")[1] == ("Height", "1", "3.8990303", "0.5160939", "7.55", "<.0001")


# NIST's Longley data: employment, and six columns that nearly repeat each other.
LONGLEY = """60323 83.0 234289 2356 1590 107608 1947,61122 88.5 259426 2325 1456 108632 1948,
60171 88.2 258054 3682 1616 109773 1949,61187 89.5 284599 3351 1650 110929 1950,
63221 96.2 328975 2099 3099 112075 1951,63639 98.1 346999 1932 3594 113270 1952,
64989 99.0 365385 1870 3547 115094 1953,63761 100.0 363112 3578 3350 116219 1954,
66019 101.2 397469 2904 3048 117388 1955,67857 104.6 419180 2822 2857 118734 1956,
68169 108.4 442769 2936 2798 120445 1957,66513 110.8 444546 4681 2637 121950 1958,
68655 112.6 482704 3813 2552 123366 1959,69564 114.2 502601 3931 2514 125368 1960,
69331 115.7 518173 4806 2572 127852 1961,70551 116.9 554894 4007 2827 130081 1962"""


def test_reg_matches_nist_on_hard_data():
    rows = [row.split() for row in LONGLEY.replace("\n", "").split(",")]
    table = pd.DataFrame(rows, columns=["y", *(f"x{n}" for n in range(1, 7))]).astype(float)
    result = proc.reg(table, "y", [f"x{n}" for n in range(1, 7)], plots=False)
    found = result.tables["ParameterEstimates"]
    certified = [-3482258.63459582, 15.0618722713733, -0.0358191792925910, -2.02022980381683, -1.03322686717359]
    certified += [-0.0511041056535807, 1829.15146461355]
    assert found["estimate"].tolist() == pytest.approx(certified, rel=1e-8)
    errors = [890420.383607373, 84.9149257747669, 0.0334910077722432, 0.488399681651699, 0.214274163161675]
    errors += [0.226073200069370, 455.478499142212]
    assert found["stderr"].tolist() == pytest.approx(errors, rel=1e-8)
    fit = values(result.tables["FitStatistics"])
    assert fit["Root MSE"] == pytest.approx(304.854073561965, rel=1e-9)
    assert fit["R-Square"] == pytest.approx(0.995479004577296, rel=1e-12)
    assert result.tables["ANOVA"]["f"][0] == pytest.approx(330.285339234588, rel=1e-9)


@pytest.mark.parametrize(
    ("param", "estimates", "errors", "chisq"),
    [
        (
            "effect",
            [19.0804, 0.8772, 1.4246, 0.9118, -0.2650],
            [6.7882, 0.5274, 0.6036, 0.3960, 0.0959],
            [7.9007, 2.7662, 5.5711, 5.3013, 7.6314],
        ),
        (
            "ref",
            [15.8669, 3.1790, 3.7264, 1.8235, -0.2650],
            [6.4056, 1.0135, 1.1339, 0.7920, 0.0959],
            [6.1357, 9.8375, 10.8006, 5.3013, 7.6314],
        ),
    ],
)
def test_logistic_matches_sas(patients, param, estimates, errors, chisq):
    model = ["Treatment", "Sex", "Age"]
    result = proc.logistic(patients, "Pain", model, event="No", class_=["Treatment", "Sex"], param=param)
    found = result.tables["ParameterEstimates"]
    assert found["estimate"].round(4).tolist() == estimates
    assert found["stderr"].round(4).tolist() == errors
    assert found["chisq"].round(4).tolist() == chisq
    type3 = result.tables["Type3"]
    assert (type3["df"].tolist(), type3["chisq"].round(4).tolist()) == ([2, 1, 1], [12.6928, 5.3013, 7.6314])
    assert type3["p"].round(4).tolist() == [0.0018, 0.0213, 0.0057]
    odds = result.tables["OddsRatios"].set_index("effect").round(3)
    assert odds.loc["Treatment A vs P"].tolist() == [24.022, 3.295, 175.121]
    assert odds.loc["Treatment B vs P"].tolist() == [41.528, 4.500, 383.262]
    assert odds.loc["Sex F vs M"].tolist() == [6.194, 1.312, 29.248]
    assert odds.loc["Age"].tolist() == [0.767, 0.636, 0.926]


# --- SAS's rules -------------------------------------------------------------------------


def test_means_groups_and_missing_values():
    table = pd.DataFrame(
        {"region": ["W", "E", None, "E", "N"], "x": [1.0, 2, 9, 4, None], "when": pd.to_datetime(["2026-01-05"] * 5)}
    )
    result = proc.means(table, class_="region", statistics=["n", "nmiss", "sum", "std"])
    found = result.tables["Summary"]
    assert found["region"].tolist() == ["E", "N", "W"] and found["variable"].unique().tolist() == ["x"]
    assert found["n"].tolist() == [2, 0, 1] and found["nmiss"].tolist() == [0, 1, 0]
    assert found["sum"][0] == 6 and math.isnan(found["sum"][1]) and math.isnan(found["std"][2])
    assert "1 row left out" in result.parts[-1].text
    kept = proc.means(table, "x", "REGION", "n", missing=True).tables["Summary"]
    assert kept["region"].tolist() == ["Missing", "E", "N", "W"]
    monthly = proc.means(table, "x", "when", "n", formats={"when": "monyy7."}).tables["Summary"]
    assert (monthly["when"].tolist(), monthly["n"].tolist()) == (["JAN2026"], [4])


def test_means_keeps_numbers_as_numbers_and_shows_them_rounded(pupils):
    result = proc.means(
        pupils, ["Height", "Weight"], ["Sex", "Age"], ["mean", "clm"], maxdec=1, labels={"height": "Tall"}
    )
    found = result.tables["Summary"]
    assert found["Age"].tolist()[:4] == [11, 11, 12, 12] and found["variable"][0] == "Height"
    row = shown(result, "")[2]
    assert row[:6] == ("F", "12", "2", "Tall", "58.1", "35.8")
    assert found["mean"][2] == pytest.approx(58.05)


@pytest.mark.parametrize("count", [1, 2, 3, 4, 7, 10, 20, 100])
def test_percentiles_use_sass_method(count):
    x = pd.DataFrame({"x": np.random.default_rng(count).normal(size=count)})
    found = proc.means(x, "x", statistics=["p1", "p10", "q1", "median", "p90"]).tables["Summary"].iloc[0, 1:]
    right = np.quantile(x["x"], [0.01, 0.1, 0.25, 0.5, 0.9], method="averaged_inverted_cdf")
    assert found.astype(float).tolist() == pytest.approx(right.tolist())


def test_freq_for_one_column():
    table = pd.DataFrame({"n": [10, 9, 10, None, 100, 10]})
    result = proc.freq(table, "n", chisq=True)
    found = result.tables["OneWayFreqs"]
    assert (found["n"].tolist(), found["frequency"].tolist()) == ([9, 10, 100], [1, 3, 1])
    assert found["cum_percent"].tolist() == pytest.approx([20, 80, 100])
    assert result.parts[-1].text == "Frequency missing = 1"
    assert result.tables["OneWayChiSq"]["value"][0] == pytest.approx(1.6)

    def order(how):
        return proc.freq(table, "n", order=how, missing=True).tables["OneWayFreqs"]["n"].tolist()

    assert order("freq") == [10, "Missing", 9, 100]
    assert order("data") == [10, 9, "Missing", 100]
    assert order("formatted") == [10, 100, 9, "Missing"]
    band = fm.value_format("size", {"low - 10": "small", "10 <- high": "large"})
    assert proc.freq(table, "n", formats={"n": band}).tables["OneWayFreqs"]["n"].tolist() == ["small", "large"]


def test_freq_shows_a_table_like_sas():
    table = pd.DataFrame({"a": ["x", "x", "y"], "b": [1, 2, 2]})
    lines = shown(proc.freq(table, "a*b", show=["frequency", "row_percent"]), "")
    assert lines == [
        ("x", "Frequency", "1", "1", "2"),
        ("x", "Row Pct", "50.00", "50.00", ""),
        ("y", "Frequency", "0", "1", "1"),
        ("y", "Row Pct", "0.00", "100.00", ""),
        ("Total", "Frequency", "1", "2", "3"),
    ]


def test_the_mantel_haenszel_test_counts_with_the_numbers_themselves():
    table = pd.DataFrame({"a": [1, 1, 2, 10, 10, 2], "b": [1, 2, 2, 3, 3, 1]})
    found = values(proc.freq(table, "a*b", chisq=True).tables["ChiSq"])
    r = np.corrcoef(table["a"], table["b"])[0, 1]
    assert found["Mantel-Haenszel Chi-Square"] == pytest.approx(5 * r**2)


def test_a_signed_rank_test_for_many_values():
    from scipy.stats import wilcoxon

    x = pd.DataFrame({"x": np.random.default_rng(3).normal(0.3, 1, 60)})
    found = proc.univariate(x, "x", plots=False).tables["TestsForLocation"].iloc[2]
    assert found["p"] == pytest.approx(wilcoxon(x["x"], method="exact").pvalue, abs=0.002)
    small = pd.DataFrame({"x": np.random.default_rng(5).normal(0.3, 1, 15)})
    found = proc.univariate(small, "x", plots=False).tables["TestsForLocation"].iloc[2]
    assert found["p"] == pytest.approx(wilcoxon(small["x"], method="exact").pvalue)


def test_normality():
    rng = np.random.default_rng(1)
    even = proc.univariate(pd.DataFrame({"x": rng.normal(size=300)}), "x", normal=True, plots=False)
    skewed = proc.univariate(pd.DataFrame({"x": rng.exponential(size=3000)}), "x", normal=True, plots=False)
    assert even.tables["TestsForNormality"]["test"].tolist() == ["Shapiro-Wilk", "Anderson-Darling"]
    assert (even.tables["TestsForNormality"]["p"] > 0.05).all()
    assert skewed.tables["TestsForNormality"]["test"].tolist() == ["Anderson-Darling"]
    assert skewed.tables["TestsForNormality"]["p"][0] < 1e-6


def test_what_a_regression_adds_to_the_rows(pupils):
    table = pupils.astype({"Weight": "Float64"}).set_index(pd.Index(range(100, 119)))
    table.loc[100, "Weight"] = pd.NA
    table.loc[101, "Height"] = None
    result = proc.reg(table, "Weight", ["Height", "Age"], vif=True, clb=True)
    out = result.output
    assert out.index.tolist() == table.index.tolist() and "predicted" not in table
    assert out["predicted"].isna().tolist() == [
        False,
        True,
        *[False] * 17,
    ]
    assert out["residual"].isna().sum() == 2 and out["residual"].sum() == pytest.approx(0, abs=1e-9)
    assert out["leverage"].sum() == pytest.approx(3)
    assert result.tables["NObs"]["count"].tolist() == [19, 17, 2]
    # Leaving a row out by hand gives the residual that rstudent is based on.
    row = 105
    rest = proc.reg(table.drop(index=row), "Weight", ["Height", "Age"], plots=False)
    error = values(rest.tables["FitStatistics"])["Root MSE"]
    by_hand = out.loc[row, "residual"] / (error * math.sqrt(1 - out.loc[row, "leverage"]))
    assert out.loc[row, "rstudent"] == pytest.approx(by_hand)
    pair = np.corrcoef(*table[["Height", "Age"]].dropna().drop(index=100).to_numpy().T)[0, 1]
    assert result.tables["ParameterEstimates"]["vif"].tolist() == pytest.approx([0, *[1 / (1 - pair**2)] * 2])


def test_a_regression_without_an_intercept(pupils):
    result = proc.reg(pupils, "Weight", "Height", intercept=False)
    slope = (pupils["Weight"] * pupils["Height"]).sum() / (pupils["Height"] ** 2).sum()
    assert result.tables["ParameterEstimates"]["estimate"].tolist() == pytest.approx([slope])
    assert result.tables["ANOVA"]["source"][2] == "Uncorrected Total" and result.tables["ANOVA"]["df"][2] == 19


def test_logistic_predictions_and_units(patients):
    table = patients.copy()
    table.loc[0, "Pain"] = None
    table.loc[1, "Age"] = 999
    table.loc[1, "Pain"] = None
    result = proc.logistic(table, "Pain", ["Age", "Sex"], event="Yes", class_={"Sex": "F"}, units={"Age": 10})
    assert result.output["predicted"].notna().all()
    used = result.output["Pain"].notna()
    assert result.output["predicted"][used].sum() == pytest.approx((table["Pain"] == "Yes").sum())
    odds = result.tables["OddsRatios"].set_index("effect")["estimate"]
    slope = result.tables["ParameterEstimates"].set_index("parameter").loc["Age", "estimate"]
    assert odds["Age, for 10 more"] == pytest.approx(math.exp(10 * slope)) and "Sex M vs F" in odds
    # Turning the outcome around turns the signs around.
    other = proc.logistic(table, "Pain", ["Age", "Sex"], event="No", class_={"Sex": "F"}, plots=False)
    assert other.tables["ParameterEstimates"]["estimate"].tolist() == pytest.approx(
        (-result.tables["ParameterEstimates"]["estimate"]).tolist()
    )


def test_the_area_under_the_curve():
    from scipy.stats import mannwhitneyu

    rng = np.random.default_rng(2)
    x = rng.integers(0, 6, 300)
    table = pd.DataFrame({"x": x, "y": rng.random(300) < 1 / (1 + np.exp(1.5 - 0.6 * x))})
    result = proc.logistic(table, "y", "x", event=True)
    area = mannwhitneyu(x[table["y"]], x[~table["y"]]).statistic / (table["y"].sum() * (~table["y"]).sum())
    assert values(result.tables["Association"])["c"] == pytest.approx(area)


# --- Mistakes -----------------------------------------------------------------------------

SIX = pd.DataFrame({"y": [0, 0, 0, 1, 1, 1], "x": [1.0, 2, 3, 4, 5, 6], "g": list("aabbbb"), "one": 1, "w": -1})


@pytest.mark.parametrize(
    ("ask", "message"),
    [
        (lambda: proc.means(SIX, "x", statistics="avg"), "isn't a statistic"),
        (lambda: proc.means(SIX, "g"), "has to hold numbers"),
        (lambda: proc.freq(SIX, "g*x*y"), "one column or two"),
        (lambda: proc.freq(SIX, "g", order="size"), "order is one of"),
        (lambda: proc.freq(SIX, "g", weight="w"), "below zero"),
        (lambda: proc.freq(SIX, "g*one", chisq=True), "two groups in each"),
        (lambda: proc.freq(SIX, "g*x", show="mean"), "can't be shown"),
        (lambda: proc.reg(SIX, "x", "g"), "has to hold numbers"),
        (lambda: proc.reg(SIX.assign(twice=SIX["x"] * 2 + 1), "y", ["x", "twice"]), "twice can be worked out from"),
        (lambda: proc.reg(SIX, "one", "x"), "nothing to explain"),
        (lambda: proc.reg(SIX.head(2), "y", "x"), "needs more than 2 rows"),
        (lambda: proc.reg(SIX.assign(predicted=1), "y", "x"), "Rename the column predicted"),
        (lambda: proc.logistic(SIX, "y", "x", event=1), "separation"),
        (lambda: proc.logistic(SIX, "y", "g", event=1, class_="g"), "separation"),
        (lambda: proc.logistic(SIX, "y", "x", event="1"), "is never '1'"),
        (lambda: proc.logistic(SIX, "x", "y", event=1), "two outcomes"),
        (lambda: proc.logistic(SIX, "y", "g", event=1), "name it in class_"),
        (lambda: proc.logistic(SIX, "y", ["g", "x"], event=1, class_={"g": "z"}), "no group 'z'"),
        (lambda: proc.logistic(SIX, "y", "x", event=1, class_="g"), "in class_ but not in x"),
        (lambda: Report("x").chart(SIX, "histogram", "x", "y"), "only a column for x"),
        (lambda: Report("x").chart(SIX, "box", "x"), "one of numbers for y"),
        (lambda: Report("x").chart(SIX, "box", "g", "x", stacked=True), "doesn't take"),
    ],
)
def test_mistakes_are_explained(ask, message):
    with pytest.raises((ValueError, TypeError), match=message):
        ask()


# --- Showing results ------------------------------------------------------------------------


def test_bars_have_round_edges():
    assert _edges(np.array([0.0, 1, 2, 3, 9.7])).tolist() == [0, 2.5, 5, 7.5, 10]
    assert len(_edges(np.array([5.0, 5]))) == 2
    x = np.sort(np.random.default_rng(0).normal(1e6, 1, 5000))
    edges = _edges(x)
    assert edges[0] <= x[0] and x[-1] <= edges[-1] and np.histogram(x, edges)[0].sum() == 5000


def test_results_in_every_kind_of_report(tmp_path, pupils, patients):
    results = [
        proc.freq(pupils, "Sex*Age", chisq=True),
        proc.univariate(pupils, "Height", normal=True),
        proc.reg(pupils, "Weight", ["Height", "Age"]),
        proc.logistic(patients, "Pain", ["Sex", "Age"], event="No", class_="Sex"),
    ]
    report = Report("All of them")
    for result in results:
        assert "<table" in result._repr_html_()
        report.add(result)
    report.chart(pupils, "box", "Sex", "Height", title="Heights")
    drawings = [part for _, part in report.parts if getattr(part, "draw", None)]
    assert [one.kind for one in drawings] == ["histogram", "box", "quantiles", "diagnostics", "residuals", "roc", "box"]
    assert all(one.description.endswith(".") and picture(one, report.style, "png") for one in drawings)

    book = openpyxl.load_workbook(report.save(tmp_path / "all.xlsx"))
    assert book.sheetnames[:4] == ["Sex by Age", "Height", "Regression of Weight", "Logistic regression of Pain"]
    assert sum(len(sheet._images) for sheet in book) == 7
    cells = {row[0].value: row for row in book["Regression of Weight"].iter_rows() if row[0].value}
    height = cells["Height"]
    assert isinstance(height[2].value, float) and height[2].number_format.startswith("0.0")  # not every digit
    assert height[5].number_format == '[<0.0001]"<.0001";0.0000'
    slides = Presentation(report.save(tmp_path / "all.pptx")).slides
    pictures = [shape for slide in slides for shape in slide.shapes if shape.shape_type == 13]
    assert len(pictures) == 7
    assert len(Document(report.save(tmp_path / "all.docx")).inline_shapes) == 7
    page = report.save(tmp_path / "all.html").read_text(encoding="utf-8")
    assert "Regression of Weight" in page and "&lt;.0001" in page


def test_a_large_model_leaves_out_its_charts():
    x = np.arange(6000.0)
    result = proc.reg(pd.DataFrame({"x": x, "y": x + np.sin(x)}), "y", "x")
    assert not any(getattr(part, "draw", None) for part in result.parts)
    assert "above 5,000 rows" in result.parts[-1].text


def test_the_guides_code_runs(tmp_path, monkeypatch):
    table = runpy.run_path(str(ROOT / "examples" / "reports" / "customer_report.py"))["make_data"]()
    table["flagged"] = (table["amount"] > 850).astype(int)
    table["month"] = pd.to_datetime(table["posted"]).dt.month
    monkeypatch.chdir(tmp_path)
    text = (ROOT / "docs" / "guides" / "procedures.md").read_text(encoding="utf-8")
    blocks = re.findall(r"^( *)```python\n(.*?)^ *```", text, re.M | re.S)
    assert len(blocks) == 9
    names = {"table": table}
    for indent, code in blocks:
        exec(re.sub(f"^{indent}", "", code, flags=re.M), names)  # noqa: S102
    assert (tmp_path / "analysis.xlsx").exists()
    assert names["likely"]["predicted"].is_monotonic_decreasing and "residual" in names["fitted"]
