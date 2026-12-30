import datetime as dt
import html
import re
import zipfile
from xml.etree import ElementTree

import numpy as np
import openpyxl
import pandas as pd
import pytest
from statsforge_sas import formats as fm
from statsforge_sas.report import Report, Style
from statsforge_sas.report_chart import COLORS, KINDS, picture

SVG = "{http://www.w3.org/2000/svg}"
DRAW = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"


@pytest.fixture(autouse=True)
def no_team(monkeypatch):
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER", raising=False)


@pytest.fixture
def sales():
    return pd.DataFrame(
        {
            "region": ["WEST", "EAST", "EAST", "NORTH", None, "WEST"],
            "segment": ["a", "b", "a", "a", "a", "a"],
            "amount": [10.0, 20, None, 5, 7, 8],
            "score": [600.0, 610, 620, None, 640, 650],
            "opened": pd.to_datetime(["2026-05-01", "2026-01-02", "2026-04-30", "2025-12-31", "2026-02-02", None]),
        }
    )


def only(report):
    return report.parts[-1][1]


def test_groups_and_colors(sales):
    chart = only(Report("x").chart(sales, "column", "region", "amount", by="segment"))
    assert chart.groups == ["Missing", "EAST", "NORTH", "WEST"]
    assert {one.name: one.values for one in chart.series} == {"a": [7, None, 5, 18], "b": [None, 20, None, None]}


def test_counting_rows_and_ordering_by_size(sales):
    chart = only(Report("x").chart(sales, "bar", "region", largest_first=True, missing=None))
    assert (chart.groups, chart.series[0].values, chart.y_name) == (
        ["EAST", "WEST", "NORTH"],
        [2, 2, 1],
        "Number of rows",
    )


def test_a_format_decides_the_groups(sales):
    band = fm.value_format("band", {"low -< 8": "Small", "8 - high": "Big"})
    chart = only(Report("x").chart(sales, "pie", "amount", formats={"amount": band}))
    assert chart.groups == ["Missing", "Small", "Big"]


def test_a_line_over_time_keeps_real_dates(sales):
    chart = only(Report("x").chart(sales, "line", "opened", "amount"))
    assert chart.groups[0] == dt.date(2025, 12, 31)
    assert chart.note == "Leaves out 1 row without a value for opened."
    named = only(Report("x").chart(sales, "line", "opened", "amount", formats={"opened": "yyq6."}))
    assert named.groups == ["Missing", "2025Q4", "2026Q1", "2026Q2"]


def test_a_scatter_chart_shows_every_complete_row(sales):
    chart = only(Report("x").chart(sales, "scatter", "score", "amount", by="region"))
    assert {one.name: (one.places, one.values) for one in chart.series} == {
        "Missing": ([640], [7]),
        "EAST": ([610], [20]),
        "WEST": ([600, 650], [10, 8]),
    }
    assert "2 rows" in chart.note


def test_descriptions(sales):
    labels, formats = {"region": "Region", "amount": "Amount"}, {"amount": "dollar8.2"}
    chart = only(Report("x").chart(sales, "column", "region", "amount", labels=labels, formats=formats))
    assert chart.description == (
        "Column chart of Amount (sum) by Region. The highest is EAST, at $20.00. The lowest is NORTH, at $5.00."
    )
    chart = only(Report("x").chart(sales, "scatter", "score", "amount", labels=labels))
    assert "with 4 points" in chart.description
    assert only(Report("x").chart(sales, "bar", "region", description="Mine.")).description == "Mine."


@pytest.mark.parametrize(
    ("kind", "options"),
    [
        ("donut", {}),
        ("column", {"statistic": "nope", "y": "amount"}),
        ("line", {"stacked": True}),
        ("pie", {"by": "segment", "y": "amount"}),
        ("scatter", {}),
        ("scatter", {"x": "score", "y": "amount", "largest_first": True}),
        ("line", {"x": "opened", "largest_first": True}),
    ],
)
def test_mistakes_are_refused(sales, kind, options):
    with pytest.raises(ValueError):
        Report("x").chart(sales, kind, **{"x": "region"} | options)


def test_numbers_that_would_mislead_are_refused(sales):
    below = sales.assign(amount=-sales["amount"])
    with pytest.raises(ValueError, match="below zero"):
        Report("x").chart(below, "pie", "region", "amount")
    with pytest.raises(ValueError, match="below zero"):
        Report("x").chart(below, "column", "region", "amount", by="segment", stacked=True)
    with pytest.raises(ValueError, match="nothing"):
        Report("x").chart(sales.head(0), "column", "region", "amount")
    many = pd.DataFrame({"g": range(9), "h": [1] * 9})
    with pytest.raises(ValueError, match="up to 8 groups"):
        Report("x").chart(many, "pie", "g")
    with pytest.raises(ValueError, match="up to 8 colors"):
        Report("x").chart(many, "column", "h", by="g")


def test_colors(sales):
    style = Style(color="#123456", chart_colors=["#111111", "#222222"])
    one = only(Report("x").chart(sales, "column", "region"))
    two = only(Report("x").chart(sales, "column", "region", by="segment"))
    assert (one.colors(style), two.colors(style)) == (["#123456"], ["#111111", "#222222"])
    assert two.colors(Style()) == list(COLORS[:2])
    # A team that chose too few colors gets the usual ones, so that nothing goes missing.
    four = only(Report("x").chart(sales, "column", "segment", by="region"))
    assert four.colors(style) == list(COLORS[:4])


def every_kind(sales) -> Report:
    report = Report("All")
    for kind in KINDS:
        x, y = ("score", "amount") if kind == "scatter" else ("region", "amount")
        report.chart(sales, kind, x, y, title=f"One {kind}", formats={"amount": "dollar8.2"})
        if kind != "pie":
            report.chart(sales, kind, x, y, by="segment", title=f"Two {kind}")
    report.chart(sales, "column", "region", "amount", by="segment", stacked=True, title="Stacked")
    report.chart(sales, "line", "opened", "amount", title="Time")
    return report.chart(sales.assign(region="$5 & <b> $6"), "column", "region", title="Signs <&>")


def test_every_kind_has_a_picture_and_its_numbers(tmp_path, sales):
    report = every_kind(sales)
    text = report.save(tmp_path / "a.html").read_text(encoding="utf-8")
    pictures = re.findall(r'<img src="data:image/svg\+xml;base64,[^"]+" alt="([^"]+)">', text)
    assert [html.unescape(one) for one in pictures] == [chart.description for _, chart in report.parts]
    assert text.count("<details>") == len(report.parts)
    assert "Signs &lt;&amp;&gt;" in text
    for _, chart in report.parts:
        drawn = picture(chart, report.style)
        assert drawn == picture(chart, report.style)  # the same numbers give the same file
        assert ElementTree.fromstring(drawn).tag == f"{SVG}svg"  # noqa: S314
        assert b"<script" not in drawn and b"http://127" not in drawn
    assert picture(report.parts[0][1], report.style, "png").startswith(b"\x89PNG")


def test_excel_draws_charts_from_the_numbers_beside_them(tmp_path, sales):
    report = every_kind(sales)
    book = openpyxl.load_workbook(report.save(tmp_path / "a.xlsx"))
    numbers = book["Chart data"]
    checked = 0
    with zipfile.ZipFile(tmp_path / "a.xlsx") as parts:
        files = sorted(
            (name for name in parts.namelist() if "charts/chart" in name), key=lambda name: int(re.sub(r"\D", "", name))
        )
        assert len(files) == len(report.parts)
        for file, (_, chart) in zip(files, report.parts, strict=True):
            drawing = ElementTree.fromstring(parts.read(file))  # noqa: S314
            found = drawing.findall(f".//{DRAW}ser")
            assert len(found) == len(chart.series)
            for one, series in zip(found, chart.series, strict=True):
                along, up = ("xVal", "yVal") if chart.kind == "scatter" else ("cat", "val")
                for tag, expected in ((along, series.places or chart.groups), (up, series.values)):
                    where = one.find(f"{DRAW}{tag}//{DRAW}f").text.partition("!")[2].replace("$", "")
                    cells = numbers[where]
                    values = [row[0].value for row in cells] if isinstance(cells, tuple) else [cells.value]
                    values = [value.date() if isinstance(value, dt.datetime) else value for value in values]
                    assert values == expected
                    checked += len(values)
            # Bars start at zero, or a small difference would look like a big one.
            if chart.kind in ("column", "bar"):
                assert [one.get("val") for one in drawing.iter(f"{DRAW}min")] == ["0"]
    assert checked > 60


def test_a_sheet_called_chart_data_is_not_in_the_way(tmp_path, sales):
    report = Report("x").table(sales, title="Chart data").chart(sales, "column", "region", title="More")
    names = openpyxl.load_workbook(report.save(tmp_path / "a.xlsx")).sheetnames
    assert names == ["Chart data 2", "More", "Chart data"]


def test_long_charts(tmp_path):
    random = np.random.default_rng(1)
    days = pd.date_range("2020-01-01", periods=2000)
    table = pd.DataFrame(
        {
            "day": days,
            "value": random.normal(size=2000).cumsum(),
            "name": [f"A long name {n % 40}" for n in range(2000)],
        }
    )
    report = Report("x").chart(table, "line", "day", "value").chart(table, "bar", "name").chart(table, "column", "name")
    report.chart(table.assign(other=random.normal(size=2000)), "scatter", "other", "value")
    text = report.save(tmp_path / "a.html").read_text(encoding="utf-8")
    assert text.count("<details>") == 3  # 2,000 points would be too many to list
    report.save(tmp_path / "a.xlsx")


def test_characters_that_a_file_cant_hold_are_left_out(tmp_path):
    odd = pd.DataFrame({"na\x07me": ["a\x07b", "c"], "amount": [1, 2]})
    report = (
        Report("ti\x07tle").table(odd, title="ta\x07ble").chart(odd, "column", "na\x07me", "amount", title="ch\x07art")
    )
    with zipfile.ZipFile(report.save(tmp_path / "report.xlsx")) as file:
        for name in file.namelist():
            if name.endswith((".xml", ".rels")):
                ElementTree.fromstring(file.read(name))  # noqa: S314
    assert "\x07" not in report.save(tmp_path / "report.html").read_text(encoding="utf-8")
