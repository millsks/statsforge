"""Reports as Word documents."""

import zipfile
from datetime import UTC, datetime

import pandas as pd
import pytest
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml.ns import qn
from pptx import Presentation
from statsforge_sas.database import DataError
from statsforge_sas.report import Report, Style


@pytest.fixture(autouse=True)
def no_team(monkeypatch):
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER", raising=False)


@pytest.fixture
def sales():
    return pd.DataFrame(
        {"region": ["East", "East", "West", "West"], "type": ["a", "b", "a", "b"], "amount": [10.5, 20.0, 30.0, 40.0]}
    )


def saved(report, folder):
    return Document(report.save(folder / "report.docx"))


def rows(table):
    return [[cell.text for cell in row.cells] for row in table.rows]


def test_a_report(sales, tmp_path):
    report = Report("Sales", "Early 2026", ["Made up"])
    report.table(sales, title="Rows", formats={"amount": "dollar8.2"}).text("Some words")
    paper = saved(report, tmp_path)
    found = [(one.style.name, one.text) for one in paper.paragraphs if one.text]
    assert found == [
        ("Title", "Sales"),
        ("Subtitle", "Early 2026"),
        ("Heading 1", "Rows"),
        ("Normal", "Some words"),
        ("Caption", "Made up"),
    ]
    assert rows(paper.tables[0])[1] == ["East", "a", "$10.50"]


def test_groups_are_merged_and_headings_repeat(sales, tmp_path):
    report = Report("Sales").summary(sales, rows=["region", "type"], values={"amount": "sum"}, subtotals=True)
    table = saved(report, tmp_path).tables[0]
    repeated = [row._tr.trPr is not None and row._tr.trPr.find(qn("w:tblHeader")) is not None for row in table.rows]
    assert repeated == [True, True] + [False] * 7
    assert table.cell(2, 0)._tc is table.cell(4, 0)._tc and table.cell(2, 0).text == "East"
    assert table.cell(0, 0)._tc is table.cell(1, 0)._tc  # its heading covers both lines
    assert rows(table)[-1][0] == "Total" and rows(table)[-1][2] == "100.5"


def test_columns_across_the_top(sales, tmp_path):
    report = Report("Sales").summary(sales, rows="region", columns="type", values={"amount": "sum"}, count="Count")
    table = saved(report, tmp_path).tables[0]
    assert len({len(row.cells) for row in table.rows}) == 1
    assert table.cell(0, 1)._tc is table.cell(0, 2)._tc


def test_long_groups_say_their_name_on_every_row(tmp_path):
    long = pd.DataFrame({"group": ["Alpha"] * 40 + ["Beta"] * 5, "n": range(45), "amount": range(45)})
    report = Report("Long").summary(long, rows=["group", "n"], values={"amount": "sum"}, subtotals=True)
    table = saved(report, tmp_path).tables[0]
    merged = [row.tc_lst[0].tcPr.find(qn("w:vMerge")) is not None for row in table._tbl.tr_lst]
    assert merged[2:43] == [False] * 41 and merged[43:49] == [True] * 6
    assert {table.cell(row, 0).text for row in range(2, 43)} == {"Alpha"}
    assert table.cell(43, 0)._tc is table.cell(48, 0)._tc


def test_wide_tables_are_turned_sideways(sales, tmp_path):
    report = Report("Sales").table(sales, title="Narrow")
    report.table(pd.DataFrame({f"column {n}": [123456.78] for n in range(12)}), title="Wide").text("After")
    paper = saved(report, tmp_path)
    assert [one.orientation for one in paper.sections] == [WD_ORIENT.PORTRAIT, WD_ORIENT.LANDSCAPE, WD_ORIENT.PORTRAIT]
    for section in paper.sections:
        assert "Page " in section.footer.paragraphs[0].text
        assert (section.page_width > section.page_height) == (section.orientation == WD_ORIENT.LANDSCAPE)


def test_too_wide_and_too_long(tmp_path):
    report = Report("Sales").table(pd.DataFrame({f"column {n}": [123456.78] for n in range(40)}))
    with pytest.raises(DataError, match="has 40 columns, which is too wide for a page"):
        report.save(tmp_path / "report.docx")
    with pytest.raises(DataError, match="more than 20,000 cells"):
        Report("Sales").table(pd.DataFrame({"n": range(20_001)})).save(tmp_path / "report.docx")


def test_charts_have_a_description_and_their_numbers(sales, tmp_path):
    report = Report("Sales").chart(
        sales, "column", x="region", y="amount", title="By region", description="What it shows"
    )
    paper = saved(report, tmp_path)
    assert [one._inline.docPr.get("descr") for one in paper.inline_shapes] == ["What it shows"]
    headings = [one.text for one in paper.paragraphs if one.style.name.startswith("Heading")]
    assert headings == ["By region", "Numbers in the charts", "By region"]
    assert rows(paper.tables[0])[1:] == [["East", "30.5"], ["West", "70"]]


def test_text_is_only_text(tmp_path):
    odd = pd.DataFrame({"a": ['<w:b/> & "q"', "two\nlines", "tab\there", "bell\x07"], "b": range(4)})
    table = saved(Report("a <b> & c").table(odd, title='"T" & <t>'), tmp_path).tables[0]
    assert [row[0] for row in rows(table)[1:]] == ['<w:b/> & "q"', "two\nlines", "tab\there", "bell"]


def test_word_can_open_the_table(sales, tmp_path):
    """Word is strict about the order of what is in a cell, and python-docx isn't."""
    order = ["tcW", "gridSpan", "vMerge", "tcBorders", "shd", "vAlign"]
    report = Report("Sales").summary(sales, rows=["region", "type"], values={"amount": "sum"}, subtotals=True)
    report.summary(sales, rows="region", columns="type", values={"amount": ["sum", "mean"]})
    for table in saved(report, tmp_path).tables:
        columns = len(table._tbl.tblGrid.findall(qn("w:gridCol")))
        for row in table._tbl.tr_lst:
            assert sum(cell.grid_span for cell in row.tc_lst) == columns
            for cell in row.tc_lst:
                names = [one.tag.rpartition("}")[2] for one in cell.tcPr]
                assert names == sorted(set(names), key=order.index)


def test_an_empty_table_says_so(sales, tmp_path):
    assert rows(saved(Report("Sales").table(sales.head(0)), tmp_path).tables[0])[1][0] == "No rows"


@pytest.mark.parametrize("ending", ["docx", "pptx"])
def test_the_file_says_nothing_about_the_library(ending, sales, tmp_path):
    file = Report("Sales").table(sales).save(tmp_path / f"report.{ending}")
    about = (Document if ending == "docx" else Presentation)(file).core_properties
    assert (about.title, about.author, about.last_modified_by, about.comments) == ("Sales", "", "", "")
    assert abs((datetime.now(UTC) - about.modified.replace(tzinfo=UTC)).total_seconds()) < 600
    with zipfile.ZipFile(file) as made:
        assert not any("thumbnail" in name for name in made.namelist())


def test_the_style(sales, tmp_path):
    report = Report("Sales", style=Style(color="#ffd400", font="Georgia", paper="A4")).table(sales)
    paper = saved(report, tmp_path)
    cell = paper.tables[0].cell(0, 0)._tc
    assert cell.tcPr.find(qn("w:shd")).get(qn("w:fill")) == "ffd400"
    assert paper.tables[0].cell(0, 0).paragraphs[0].runs[0].font.color.rgb == (0, 0, 0)
    assert paper.styles["Title"].font.name == "Georgia" and round(paper.sections[0].page_width.pt) == 595
