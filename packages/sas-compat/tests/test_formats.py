import datetime as dt
import runpy
from pathlib import Path

import numpy as np
import pandas as pd
import pyreadstat
import pytest
from statsforge_sas import DataError, lib
from statsforge_sas import formats as fm

CHECKS = runpy.run_path(str(Path(__file__).parents[1] / "sas-checks" / "formats.py"))
BANDS = {
    ".A": "Refused",
    ".": "Unknown",
    "low -< 600": "Below 600",
    "600 -< 720": "600 to 719",
    "720 - high": "720 and above",
}


@pytest.fixture
def team(tmp_path, monkeypatch):
    monkeypatch.setenv("STATSFORGE_TEAM_FOLDER", str(tmp_path / "team"))
    return tmp_path / "team"


@pytest.mark.parametrize(
    ("name", "value", "shown"),
    [
        ("comma12.2", 1234567.891, "1,234,567.89"),
        ("COMMA9.", -1234.5, "-1,235"),
        ("dollar10.2", 1254.71, "$1,254.71"),
        ("dollar12.2", -1254.71, "$-1,254.71"),
        ("dollarx10.2", 1254.71, "$1.254,71"),
        ("8.2", 2.345, "2.35"),
        ("8.", 2.5, "3"),
        ("8.", -2.5, "-3"),
        ("8.2", 1.005, "1.01"),
        ("percent10.", 1.2, "120%"),
        ("percent10.", -0.05, "(5%)"),
        ("percentn10.1", -0.05, "-5.0%"),
        ("negparen8.", -100, "(100)"),
        ("negparen8.", 1000, "1,000"),
        ("z8.", 1350, "00001350"),
        ("z6.1", -1.25, "-001.3"),
        ("best12.", 1257000, "1257000"),
        ("best3.", 1257000, "1E6"),
        ("best12.", 1 / 3, "0.3333333333"),
        ("best12.", 0.1 + 0.2, "0.3"),
        ("comma20.", 12345678901234567, "12,345,678,901,234,567"),
        ("$3.", "Eastern", "Eas"),
        ("$upcase9.", "Eastern", "EASTERN"),
    ],
)
def test_one_value(name, value, shown):
    found = fm.put(pd.Series([value, None], dtype=object if isinstance(value, str) else None), name)
    if isinstance(value, int) and value > 2**53:
        found = fm.put(pd.Series([value]), name)
    assert found[0] == shown
    assert found.isna().sum() == len(found) - 1


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("date.", "05MAR26"),
        ("date9.", "05MAR2026"),
        ("date11.", "05-MAR-2026"),
        ("mmddyy10.", "03/05/2026"),
        ("mmddyy.", "03/05/26"),
        ("mmddyyd10.", "03-05-2026"),
        ("ddmmyy10.", "05/03/2026"),
        ("yymmdd10.", "2026-03-05"),
        ("yymmdds10.", "2026/03/05"),
        ("yymmddn8.", "20260305"),
        ("monyy7.", "MAR2026"),
        ("yymmn6.", "202603"),
        ("yyq6.", "2026Q1"),
        ("year4.", "2026"),
        ("month.", "3"),
        ("worddate18.", "March 5, 2026"),
        ("worddatx18.", "5 March 2026"),
        ("weekdate29.", "Thursday, March 5, 2026"),
        ("downame.", "Thursday"),
        ("julian7.", "2026064"),
        ("e8601da10.", "2026-03-05"),
        ("datetime.", "05MAR26:09:07:30"),
        ("datetime20.", "05MAR2026:09:07:30"),
        ("time8.", "9:07:30"),
        ("tod8.", "09:07:30"),
        ("hhmm5.", "9:08"),
        ("dtdate9.", "05MAR2026"),
    ],
)
def test_one_moment(name, shown):
    moment = dt.datetime(2026, 3, 5, 9, 7, 30)
    assert fm.put(pd.Series([moment, None]), name).tolist() == [shown, None]
    days = (moment - dt.datetime(1960, 1, 1)) / dt.timedelta(days=1)
    kind = "clock" if name.startswith(("time", "tod", "hhmm")) else "moment"
    stored = {"clock": 9 * 3600 + 7 * 60 + 30, "moment": days * 86400}[kind]
    if not name.startswith(("time", "tod", "hhmm", "dt", "datetime")):
        stored = int(days)  # the numbers that SAS keeps give the same text
        assert fm.put(pd.Series([moment.date()]), name)[0] == shown
    assert fm.put(pd.Series([stored]), name)[0] == shown


@pytest.mark.parametrize("name", ["date8.", "nosuch.", "", "comma 12", "weekdate9.", "hex8.", "time5."])
def test_formats_that_are_not_supported_are_refused(name, team):
    with pytest.raises(ValueError):
        fm.put(pd.Series([1.0]), name)


@pytest.mark.parametrize(("name", "values"), [("comma8.", ["a"]), ("$8.", [1]), ("date9.", ["a"]), ("time8.", ["a"])])
def test_the_wrong_kind_of_column_is_refused(name, values):
    with pytest.raises(TypeError):
        fm.put(pd.Series(values), name)


def test_ranges():
    band = fm.value_format("score_band", BANDS)
    scores = pd.Series([599.9, 600, 719.999, 720, 1e9, -5, None, None], name="score")
    letters = pd.Series([""] * 7 + ["A"])
    found = band(scores, letters)
    assert found.tolist() == [
        *["Below 600", "600 to 719", "600 to 719", "720 and above", "720 and above", "Below 600"],
        *["Unknown", "Refused"],
    ]
    # Tables and charts come out in the order of the values, not of the alphabet.
    assert found.cat.categories.tolist() == list(BANDS.values())


def test_values_without_a_label():
    form = fm.value_format("size", {1: "Small", "2, 3, 5 - 9": "Medium"})
    assert form(pd.Series([1, 3, 4, 7.5, 12.25, None])).tolist()[:5] == ["Small", "Medium", "4", "Medium", "12.25"]
    assert form(pd.Series([None, 1.0])).isna().tolist() == [True, False]
    other = fm.value_format("size", {1: "Small"}, other="Else")(pd.Series([None, 7, 1]))
    assert other.tolist() == ["Else", "Else", "Small"]
    assert other.cat.categories.tolist() == ["Small", "Else"]


def test_text_is_matched_exactly_apart_from_spaces_at_the_end():
    region = fm.value_format("$region", {"EAST": "Eastern", ("N", "NZ"): "Northern", "": "None given"})
    found = region(pd.Series(["EAST", "EAST  ", "east", "NORTH", " EAST", None, ""]))
    assert found.tolist() == ["Eastern", "Eastern", "east", "Northern", " EAST", "None given", "None given"]


def test_a_value_on_the_edge_of_two_ranges_gets_the_first_label():
    form = fm.value_format("x", {"0 - 10": "low", "10 - 20": "high", 20: "top"})
    assert [form.label(value) for value in (0, 10, 10.1, 20)] == ["low", "low", "high", "high"]
    # A number that is only a rounding error away still counts, but not past an edge that was left out.
    form = fm.value_format("x", {"0 - 10": "a", "20 <- 30": "b"})
    assert [form.label(value) for value in (10 + 1e-13, 10.001, -1e-13, 20, 20 - 1e-13)] == ["a", None, "a", None, None]


@pytest.mark.parametrize(
    ("name", "labels"),
    [
        ("x", {"1 - 10": "a", "5 - 20": "b"}),
        ("x", {"low - 10": "a", "low - 5": "b"}),
        ("x", {1: "a", "1": "b"}),
        ("x", {"10 - 1": "a"}),
        ("x", {"abc": "a"}),
        ("x1", {1: "a"}),
        ("no spaces", {1: "a"}),
        ("$x", {1: "a"}),
    ],
)
def test_mistakes_in_a_format_are_refused(name, labels):
    with pytest.raises(ValueError):
        fm.value_format(name, labels)


def test_labels_match_a_plain_search():
    random = np.random.default_rng(3)
    for _ in range(200):
        edges = np.unique(random.integers(-9, 10, random.integers(2, 9)))
        ranges, labels = [], {}
        for low, high in zip(edges, edges[1:], strict=False):
            left, right = random.random(2) < 0.5
            if random.random() < 0.7 and high > low:
                ranges.append((low, high, left, right, f"r{low}"))
                labels[f"{low} {'<' if left else ''}-{'<' if right else ''} {high}"] = f"r{low}"
        form = fm.value_format("x", labels)
        for value in np.arange(-10, 10.5, 0.5):
            expected = next(
                (
                    label
                    for low, high, left, right, label in ranges
                    if (value > low if left else value >= low) and (value < high if right else value <= high)
                ),
                None,
            )
            assert form.label(value) == expected, (labels, value)


def test_a_team_shares_its_formats(team):
    band = fm.value_format("score_band", BANDS)
    region = fm.value_format("$region", {"EAST": "Östlich", ("N", "NZ"): "Northern"}, other="?")
    fm.save_format(band)
    fm.save_format(region)
    assert fm.team_formats() == {"score_band": band, "$region": region}
    assert fm.put(pd.Series(["EAST", "x"]), "$region.").tolist() == ["Östlich", "?"]
    assert fm.put(pd.Series([None, 5.0]), fm.value_format("y", {5: "five"})).tolist() == [None, "five"]
    with pytest.raises(DataError, match="already"):
        fm.save_format(band)
    fm.save_format(fm.value_format("score_band", {1: "one"}), replace=True)
    assert fm.team_formats()["score_band"].label(1) == "one"
    (team / "formats" / "broken.json").write_text("{")
    with pytest.warns(UserWarning, match="broken.json"):
        assert len(fm.team_formats()) == 2


def test_without_a_session_there_is_nowhere_to_save(monkeypatch):
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER", raising=False)
    assert fm.team_formats() == {}
    with pytest.raises(DataError, match="session"):
        fm.save_format(fm.value_format("x", {1: "a"}))


def test_a_table_to_show(team):
    table = pd.DataFrame({"REGION": ["EAST", "WEST"], "amount": [1234.5, None], "opened": [dt.date(2026, 1, 5)] * 2})
    region = fm.value_format("$region", {"EAST": "Eastern"})
    shown = fm.format_table(
        table, {"region": region, "AMOUNT": "dollar12.2", "opened": ""}, labels={"amount": "Total", "gone": "x"}
    )
    assert shown.columns.tolist() == ["REGION", "Total", "opened"]
    assert shown["REGION"].tolist() == ["Eastern", "WEST"]
    assert shown["Total"].tolist() == ["$1,234.50", None]
    assert table["amount"][0] == 1234.5
    with pytest.warns(UserWarning, match="no format called"):
        assert fm.format_table(table, {"amount": "nosuch."})["amount"][0] == 1234.5
    with pytest.raises(KeyError):
        fm.format_table(table, {"x": "8."})
    with pytest.raises(ValueError, match="heading"):
        fm.format_table(table, {}, labels={"amount": "REGION"})


CNTLOUT = pd.DataFrame(
    [
        ("SCORE_BAND", "A", "A", "Refused", "N", "N", "N", ""),
        ("SCORE_BAND", ".", ".", "Unknown", "N", "N", "N", ""),
        ("SCORE_BAND", "LOW", "             600", "Below 600", "N", "N", "Y", "L"),
        ("SCORE_BAND", "             600", "             720", "600 to 719", "N", "N", "Y", ""),
        ("SCORE_BAND", "             720", "HIGH", "720 and above", "N", "N", "N", "H"),
        ("REGION", "EAST", "EAST", "Eastern", "C", "N", "N", ""),
        ("REGION", "**OTHER**", "**OTHER**", "Elsewhere", "C", "N", "N", "O"),
        ("THOUSANDS", "LOW", "HIGH", "000,009.9K", "P", "N", "N", "LH"),
        ("READS", "a", "a", "1", "I", "N", "N", ""),
        ("MANY", "1", "1", "x", "N", "N", "N", "M"),
        ("OPENED", "LOW", "HIGH", "DATE9.", "N", "N", "N", "LHF"),
    ],
    columns=["FMTNAME", "START", "END", "LABEL", "TYPE", "SEXCL", "EEXCL", "HLO"],
)


def test_formats_from_proc_format(tmp_path):
    with pytest.warns(UserWarning) as warned:
        found = fm.formats_from_cntlout(CNTLOUT)
    assert found == {
        "score_band": fm.value_format("score_band", BANDS),
        "$region": fm.value_format("$region", {"EAST": "Eastern"}, other="Elsewhere"),
    }
    text = str(warned[0].message)
    assert all(name in text for name in ("THOUSANDS (a picture)", "READS (an informat)", "many (", "opened ("))
    pyreadstat.write_xport(CNTLOUT.iloc[:7], str(tmp_path / "formats.xpt"))
    assert fm.formats_from_cntlout(tmp_path / "formats.xpt") == found
    with pytest.raises(ValueError, match="PROC FORMAT"):
        fm.formats_from_cntlout(pd.DataFrame({"a": [1]}))


def test_reading_a_file_uses_the_teams_formats(tmp_path, team, monkeypatch):
    folder = tmp_path / "library"
    folder.mkdir()
    table = pd.DataFrame({"SCORE": [590.0, 650, None], "REGION": ["EAST", "WEST", ""], "AMOUNT": [1.0, 2, 3]})
    formats = {"SCORE": "SCORE_BAND.", "REGION": "$REGION.", "AMOUNT": "DOLLAR8.2"}
    pyreadstat.write_xport(table, str(folder / "a.xpt"), variable_format=formats)
    monkeypatch.setenv("STATSFORGE_LIBRARIES", f'{{"risk": {{"kind": "sas", "path": "{folder.as_posix()}"}}}}')
    dataset = lib("risk")["a"]
    assert dataset.read()["SCORE"].tolist()[:2] == [590, 650]

    fm.save_format(fm.value_format("score_band", {"low -< 600": "Below 600", "600 - high": "600 and above"}))
    fm.save_format(fm.value_format("$region", {"EAST": "Eastern"}))
    for _ in range(2):
        found = dataset.read()
        assert found["SCORE"].tolist()[:2] == ["Below 600", "600 and above"]
        assert found["SCORE"].isna().tolist() == [False, False, True]
        assert found["REGION"].tolist()[:2] == ["EAST", "WEST"]  # one value has no label, so none are replaced
        assert dataset.read(labels=False)["SCORE"].tolist()[:2] == [590, 650]
        shown = fm.format_table(dataset.read(), dataset.formats)
        assert shown["AMOUNT"].tolist() == ["$1.00", "$2.00", "$3.00"]
        assert shown["REGION"].tolist()[:2] == ["Eastern", "WEST"]
        dataset.convert()  # the copy gives the same


def test_the_check_against_sas(tmp_path):
    """Stands in for SAS: our own results, written the way the SAS program writes them."""
    for name, table in CHECKS["rebuild"]().items():
        pyreadstat.write_xport(table.astype(object).where(table.notna(), ""), str(tmp_path / f"{name}.xpt"))
    pyreadstat.write_xport(CHECKS["control"](), str(tmp_path / "control.xpt"))
    assert CHECKS["check"](tmp_path) == []
    wrong = CHECKS["rebuild"]()["numbers"].astype(object).fillna("")
    wrong.iloc[0, 0] = "x"
    pyreadstat.write_xport(wrong, str(tmp_path / "numbers.xpt"))
    assert len(CHECKS["check"](tmp_path)) == 1
