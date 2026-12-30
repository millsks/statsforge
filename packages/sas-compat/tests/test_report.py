import datetime as dt
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path

import numpy as np
import openpyxl
import pandas as pd
import pytest
from statsforge_sas import DataError, report_excel
from statsforge_sas import formats as fm
from statsforge_sas.report import Report, Style, save_style, team_style

LOGO = Path(__file__).parents[3] / "images" / "png" / "statsforge-mark.png"
REGION = fm.value_format("$region", {"EAST": "Eastern", "WEST": "Western"})


@pytest.fixture(autouse=True)
def no_team(monkeypatch):
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER", raising=False)


@pytest.fixture
def sales():
    return pd.DataFrame(
        {
            "region": ["WEST", "EAST", "EAST", "EAST", None, "WEST"],
            "segment": ["a", "b", "a", "a", "a", "a"],
            "amount": [10.0, 20, None, 5, 7, 8],
            "opened": pd.to_datetime(["2026-05-01", "2026-01-02", "2026-04-30", "2025-12-31", "2026-02-02", None]),
        }
    )


def grid(report, part=-1):
    """What people see: headings, then rows."""
    table = report.parts[part][1]
    lines = [[column.headings[line] for column in table.columns] for line in range(table.depth)]
    return lines + [list(row) for row in zip(*(column.shown for column in table.columns), strict=True)]


def test_groups_with_subtotals(sales):
    report = Report("x").summary(
        sales, ["region", "segment"], {"amount": ["sum", "mean"]}, subtotals=True, count="Rows"
    )
    assert grid(report) == [
        ["region", "segment", "Rows", "amount", "amount"],
        [None, None, None, "Sum", "Mean"],
        ["Missing", "a", "1", "7", "7.00"],
        ["Missing", "Missing total", "1", "7", "7.00"],
        ["EAST", "a", "2", "5", "5.00"],
        ["EAST", "b", "1", "20", "20.00"],
        ["EAST", "EAST total", "3", "25", "12.50"],
        ["WEST", "a", "2", "18", "9.00"],
        ["WEST", "WEST total", "2", "18", "9.00"],
        ["Total", "", "6", "50", "10.00"],  # the mean of the rows, not of the means above
    ]
    assert report.parts[0][1].kinds == ["data", "subtotal", "data", "data", "subtotal", "data", "subtotal", "total"]


def test_groups_across_the_top(sales):
    report = Report("x").summary(sales, "segment", {"amount": "sum"}, columns="region", formats={"region": REGION})
    assert grid(report) == [
        ["segment", "Missing", "Eastern", "Western", "Total"],
        [None, "amount", "amount", "amount", "amount"],
        [None, "Sum", "Sum", "Sum", "Sum"],
        ["a", "7", "5", "18", "30"],
        ["b", "", "20", "", "20"],
        ["Total", "7", "25", "18", "50"],
    ]


def test_groups_follow_the_format_and_the_order_of_the_values(sales):
    band = fm.value_format("band", {"low -< 8": "Small", "8 - high": "Big", ".": "None given"})
    report = Report("x").summary(sales, "amount", count="Rows", formats={"amount": band})
    assert grid(report)[1:] == [["None given", "1"], ["Small", "2"], ["Big", "3"], ["Total", "6"]]
    report = Report("x").summary(
        sales, "opened", count="Rows", formats={"opened": "monyy7."}, missing=None, total=False
    )
    assert [row[0] for row in grid(report)[1:]] == ["DEC2025", "JAN2026", "FEB2026", "APR2026", "MAY2026"]


def test_missing_groups_can_be_left_out_everywhere(sales):
    report = Report("x").summary(sales, "region", {"amount": ["n", "percent"]}, count="Rows", missing=None)
    assert grid(report)[2:] == [["EAST", "3", "2", "58.1%"], ["WEST", "2", "2", "41.9%"], ["Total", "5", "4", "100.0%"]]


def test_labels_and_formats_for_one_statistic(sales):
    report = Report("x").summary(
        sales,
        "region",
        {"amount": ["sum", "mean"]},
        labels={"REGION": "Region", "amount": "Amount", ("amount", "mean"): "Average"},
        formats={"amount": "dollar12.", ("amount", "mean"): "dollar12.2"},
    )
    assert grid(report)[:2] == [["Region", "Amount", "Average"], [None, "Sum", None]]
    assert grid(report)[-1] == ["Total", "$50", "$10.00"]


def test_one_line_for_everything(sales):
    assert grid(Report("x").summary(sales, values={"amount": "max"}, labels={("amount", "max"): "Most"})) == [
        ["Most"],
        ["20"],
    ]


def test_nothing_to_add_up_is_missing_and_not_zero():
    table = pd.DataFrame({"g": ["a", "a", "b"], "v": [None, None, 1.0]})
    assert grid(Report("x").summary(table, "g", {"v": ["sum", "n"]}))[2:] == [
        ["a", "", "0"],
        ["b", "1", "1"],
        ["Total", "1", "1"],
    ]


def test_no_rows(tmp_path, sales):
    report = Report("x").summary(sales.head(0), ["region"], {"amount": "sum"}, columns="segment").table(sales.head(0))
    for name in ("a.xlsx", "a.html"):
        report.save(tmp_path / name)


@pytest.mark.parametrize("seed", range(40))
def test_every_number_matches_a_plain_calculation(seed):
    random = np.random.default_rng(seed)
    size = int(random.integers(1, 60))
    table = pd.DataFrame({name: random.choice(["p", "q", "r", None], size) for name in ("a", "b", "c", "d")})
    table["v"] = np.where(random.random(size) < 0.2, np.nan, random.integers(-50, 50, size))
    statistics = {"sum": lambda v: v.sum(min_count=1), "mean": pd.Series.mean, "median": pd.Series.median}
    statistics |= {"min": pd.Series.min, "max": pd.Series.max, "std": pd.Series.std, "n": pd.Series.count}
    report = Report("x").summary(
        table, ["a", "b"], {"v": list(statistics)}, columns=["c", "d"], subtotals=True, count="#"
    )
    made = report.parts[0][1]
    checked = 0
    for line, kind in enumerate(made.kinds):
        first, second = (made.columns[place].values[line] for place in (0, 1))
        rows = table.fillna({name: "Missing" for name in "abcd"})
        if kind != "total":
            rows = rows[rows["a"] == first]
        if kind == "data":
            rows = rows[rows["b"] == second]
        for column in made.columns[2:]:
            third, fourth, name, one = column.headings
            some = rows if third == "Total" else rows[(rows["c"] == third) & (rows["d"] == fourth)]
            value = column.values[line]
            if name == "#":
                assert (value or 0) == len(some)
            elif not len(some):
                assert value is None
            else:
                word = {"Minimum": "min", "Maximum": "max", "Standard deviation": "std", "Count": "n"}.get(
                    one, one.lower()
                )
                assert value == pytest.approx(statistics[word](some["v"])) or (value is None and some["v"].count() < 2)
            checked += 1
    assert checked


def test_rows_as_they_are(sales):
    report = Report("x").table(sales, ["REGION", "amount", "opened"], formats={"opened": "date9."}, totals="amount")
    lines = grid(report)
    assert lines[:2] == [["region", "amount", "opened"], ["WEST", "10", "01MAY2026"]]
    assert lines[-1] == ["Total", "50", ""]


@pytest.mark.parametrize(
    "options",
    [
        {"rows": "nope", "count": "x"},
        {"rows": "region"},
        {"rows": "region", "values": {"amount": "variance"}},
        {"rows": "region", "values": {"segment": "sum"}},
        {"rows": "region", "columns": "region", "count": "x"},
        {"rows": "region", "values": {"amount": "sum"}, "formats": {"amount": fm.value_format("x", {1: "a"})}},
    ],
)
def test_mistakes_are_refused(sales, options):
    with pytest.raises((KeyError, TypeError, ValueError)):
        Report("x").summary(sales, **options)


def test_what_a_report_needs(tmp_path, sales):
    with pytest.raises(ValueError, match="title"):
        Report("")
    with pytest.raises(ValueError, match="empty"):
        Report("x").save(tmp_path / "a.xlsx")
    with pytest.raises(ValueError, match="xlsx"):
        Report("x").table(sales).save(tmp_path / "a.xls")
    assert list(tmp_path.iterdir()) == []


# --- Excel ------------------------------------------------------------------------


def saved(report, tmp_path):
    return openpyxl.load_workbook(report.save(tmp_path / "report.xlsx"))


def cell(sheet, text, right=0, down=0):
    for row in sheet.iter_rows():
        for one in row:
            if one.value == text:
                return one.offset(down, right)
    raise AssertionError(f"{text!r} isn't on the sheet")


def test_numbers_and_dates_stay_real_in_excel(tmp_path):
    table = pd.DataFrame(
        {
            "name": ["n"],
            "money": [-1234.5],
            "share": [0.125],
            "day": [dt.date(2026, 1, 31)],
            "moment": [dt.datetime(2026, 1, 31, 13, 5)],
            "quarter": [dt.date(2026, 1, 31)],
            "account": [1234567890123456],
            "yes": [True],
            "old": [dt.date(1899, 1, 1)],
            "endless": [float("inf")],
        }
    )
    formats = {"money": "dollar12.2", "share": "percent8.1", "day": "date9.", "quarter": "yyq6."}
    sheet = saved(Report("Types").table(table, formats=formats), tmp_path).active
    found = {name: cell(sheet, name, down=1) for name in table}
    assert (found["money"].value, found["money"].number_format) == (-1234.5, '"$"#,##0.00;-"$"#,##0.00')
    assert (found["share"].value, found["share"].number_format) == (0.125, "0.0%_);(0.0%)")
    assert (found["day"].value, found["day"].number_format) == (dt.datetime(2026, 1, 31), "ddmmmyyyy")
    assert found["moment"].value == dt.datetime(2026, 1, 31, 13, 5)
    # Excel can't show a quarter, keeps only 15 digits, and has no dates before 1900.
    assert [found[name].value for name in ("quarter", "account", "yes", "old")] == [
        "2026Q1",
        "1234567890123456",
        "Yes",
        "1899-01-01",
    ]
    assert isinstance(found["endless"].value, (str, type(None)))


def test_text_never_becomes_a_formula_or_a_link(tmp_path):
    texts = ["=1+1", "=cmd|' /C calc'!A0", "+1", "-1", "@SUM(1)", "https://example.com", "{=1}", "0012"]
    report = Report("=1+1", "=2+2", ["=3+3"]).table(pd.DataFrame({"=a": texts}), title="=b").text("=c")
    book = saved(report, tmp_path)
    for sheet in book:
        for row in sheet.iter_rows():
            assert all(one.data_type in ("s", "n") and not one.hyperlink for one in row)
            assert all(one.data_type != "f" for one in row)
    assert [one.value for one in book.active["A"] if one.value in texts][1:] == texts  # after the title
    with zipfile.ZipFile(tmp_path / "report.xlsx") as parts:
        assert not any(b"<f>" in parts.read(name) for name in parts.namelist() if "sheet" in name)


def test_each_table_has_a_sheet_unless_they_share_one(tmp_path, sales):
    report = Report("All")
    names = ["By region", "a/b:c*d?e[f]g", "x" * 40, "x" * 41, "History", "by REGION "]
    for name in names:
        report.table(sales, title=name)
    report.table(sales, sheet="Two").table(sales).text("Both are here.")
    found = saved(report, tmp_path).sheetnames
    assert found[:2] == ["By region", "a b c d e f g"]
    assert len(found) == 7
    assert len({name.lower() for name in found}) == 7
    assert all(len(name) <= 31 for name in found)


def test_a_sheet_is_ready_to_print_and_use(tmp_path, sales):
    report = Report("x").summary(sales, ["region", "segment"], {"amount": "sum"}, title="Sums", subtotals=True)
    sheet = saved(report, tmp_path)["Sums"]
    assert sheet.freeze_panes == "C6"
    assert sheet.print_title_rows == "$4:$5"
    # Every line has its group, so that sorting and filtering work.
    assert [one.value for one in sheet["A"][5:]] == [
        "Missing",
        "Missing",
        "EAST",
        "EAST",
        "EAST",
        "WEST",
        "WEST",
        "Total",
    ]
    listed = saved(Report("x").table(sales), tmp_path).active
    assert listed.auto_filter.ref == "A3:D9"
    assert saved(Report("x").table(sales, totals="amount"), tmp_path).active.auto_filter.ref is None


def test_every_number_format_shows_the_same_in_excel():
    for name in [*fm.NUMBERS, *fm.DATES, "DATETIME", "TIME", "TOD", "DTDATE", "E8601DT"]:
        report_excel.number_format(f"{name or '8'}.")  # none of them stops a report
    assert report_excel.number_format("mmddyy10.") == 'mm"/"dd"/"yyyy'
    assert report_excel.number_format("yymmdd10.") == 'yyyy"-"mm"-"dd'
    assert report_excel.number_format("yymmddn8.") == "yyyymmdd"
    assert report_excel.number_format("z8.") == "00000000"
    assert report_excel.number_format("qtr1.") is None


def test_a_table_that_is_too_big_for_excel(tmp_path, monkeypatch, sales):
    monkeypatch.setattr(report_excel, "MOST_ROWS", 5)
    with pytest.raises(DataError, match="rows"):
        Report("x").table(sales).save(tmp_path / "a.xlsx")
    assert list(tmp_path.iterdir()) == []


# --- HTML -------------------------------------------------------------------------


class Tables(HTMLParser):
    """Lays out each table the way a browser does, and finds gaps and overlaps."""

    def __init__(self):
        super().__init__()
        self.tables, self.tags = [], []

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        self.tags.append((tag, attributes))
        if tag == "table":
            self.tables.append({})
            self.row = -1
        elif tag == "tr":
            self.row, self.place = self.row + 1, 0
        elif tag in ("td", "th"):
            taken = self.tables[-1]
            while (self.row, self.place) in taken:
                self.place += 1
            for down in range(int(attributes.get("rowspan", 1))):
                for right in range(int(attributes.get("colspan", 1))):
                    assert (self.row + down, self.place + right) not in taken
                    taken[self.row + down, self.place + right] = (tag, attributes)


def test_html_tables_are_complete_and_have_headings(tmp_path, sales):
    report = Report("Sales <2026>", "R&D", ["<b>"])
    report.summary(
        sales, ["region", "segment", "opened"], {"amount": ["sum", "n"]}, columns=["segment"][:0], subtotals=True
    )
    report.summary(sales, ["segment"], {"amount": ["sum", "n"]}, columns="region", count="Rows")
    report.table(sales, totals="amount", title="All & more").text("<script>alert(1)</script>")
    text = report.save(tmp_path / "a.html").read_text(encoding="utf-8")
    assert "<title>Sales &lt;2026&gt;</title>" in text
    assert "<script" not in text
    assert "&lt;b&gt;" in text
    assert not re.search(r"(src|href)=\"(?!data:)", text)  # it needs nothing from anywhere else
    found = Tables()
    found.feed(text)
    assert len(found.tables) == 3
    for cells in found.tables:
        rows, columns = max(row for row, _ in cells) + 1, max(place for _, place in cells) + 1
        assert len(cells) == rows * columns
    assert all("scope" in attributes for tag, attributes in found.tags if tag == "th")
    assert ("html", {"lang": "en"}) in found.tags


def test_a_notebook_shows_the_start_of_a_long_table(tmp_path):
    report = Report("x").table(pd.DataFrame({"n": range(1000)}))
    assert report._repr_html_().count("<tr") == 201
    assert "first 200 of 1,000" in report._repr_html_()
    assert report.save(tmp_path / "a.html").read_text().count("<tr") == 1001


# --- Style ------------------------------------------------------------------------


def test_a_teams_style(tmp_path, monkeypatch, sales):
    with pytest.raises(DataError, match="session"):
        save_style(Style())
    monkeypatch.setenv("STATSFORGE_TEAM_FOLDER", str(tmp_path))
    assert team_style() == Style()
    save_style(Style(color="#ebcb7c", font="Calibri", logo=str(LOGO), logo_text="Our logo", footnotes=["Internal"]))
    save_style(team_style())  # the logo is already there
    report = Report("x", footnotes=["Mine"]).table(sales)
    text = report._repr_html_()
    assert 'alt="Our logo"' in text
    assert "background:#ebcb7c;color:#000000" in text
    assert text.index("Mine") < text.index("Internal")
    sheet = saved(report, tmp_path).active
    with zipfile.ZipFile(tmp_path / "report.xlsx") as parts:
        assert b'descr="Our logo"' in parts.read("xl/drawings/drawing1.xml")
    assert cell(sheet, "region").fill.fgColor.rgb == "FFEBCB7C"
    assert cell(sheet, "region").font.name == "Calibri"
    assert Report("x", style=Style()).style.color == "#1f3440"


@pytest.mark.parametrize(
    "options",
    [{"color": "blue"}, {"color": "#12345g"}, {"font": "a;b{}"}, {"logo": "a.svg"}, {"logo": "a.png"}, {"color": None}],
)
def test_a_style_that_cannot_work_is_refused(options):
    with pytest.raises(ValueError):
        Style(**options)
