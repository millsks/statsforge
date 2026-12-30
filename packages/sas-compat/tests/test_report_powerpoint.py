"""Reports as PowerPoint slides."""

import io
import zipfile
from datetime import datetime

import openpyxl
import pandas as pd
import pytest
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.oxml import parse_xml
from pptx.oxml.ns import qn
from pptx.util import Pt
from statsforge_sas.database import DataError
from statsforge_sas.report import Report, Style, save_style, team_style
from statsforge_sas.report_fit import length, lines
from statsforge_sas.report_powerpoint import _split


@pytest.fixture(autouse=True)
def no_team(monkeypatch):
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER", raising=False)


@pytest.fixture
def sales():
    return pd.DataFrame(
        {
            "region": ["East", "East", "West", "West"],
            "type": ["Retail", "Business", "Retail", "Business"],
            "amount": [10.5, 20.0, 30.0, 40.0],
            "day": [datetime(2026, 1, 1), datetime(2026, 2, 1), datetime(2026, 3, 1), datetime(2026, 4, 1)],
        }
    )


def saved(report, folder):
    report.save(folder / "report.pptx")
    return Presentation(folder / "report.pptx")


def title(slide):
    return slide.shapes.title.text_frame.text


def words(slide):
    return [shape.text_frame.text for shape in slide.shapes if shape.has_text_frame]


def tables(deck):
    return [shape.table for slide in deck.slides for shape in slide.shapes if shape.has_table]


def rows(table):
    return [[cell.text_frame.text for cell in row.cells] for row in table.rows]


def charts(deck):
    return [shape.chart for slide in deck.slides for shape in slide.shapes if shape.has_chart]


def template(folder, name="template.pptx", change=None, slides=2):
    """A template like a company's: its own layout names, sample slides and a list of sections."""
    deck = Presentation()
    for number, layout in enumerate(deck.slide_layouts):
        layout.name = f"Acme {number}"
    for _ in range(slides):
        deck.slides.add_slide(deck.slide_layouts[1]).shapes.title.text_frame.text = "SAMPLE"
    ids = "".join(f'<p14:sldId id="{slide.slide_id}"/>' for slide in deck.slides)
    deck.part._element.append(
        parse_xml(
            '<p:extLst xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            '<p:ext uri="{521415D9-36F7-43E2-AB2F-B90AF26B5E84}">'
            '<p14:sectionLst xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main">'
            '<p14:section name="Samples" id="{11111111-1111-1111-1111-111111111111}">'
            f"<p14:sldIdLst>{ids}</p14:sldIdLst></p14:section></p14:sectionLst></p:ext></p:extLst>"
        )
    )
    if change:
        change(deck)
    deck.save(folder / name)
    return folder / name


def as_potx(file):
    made = file.with_suffix(".potx")
    with zipfile.ZipFile(file) as old, zipfile.ZipFile(made, "w") as new:
        for item in old.infolist():
            content = old.read(item)
            if item.filename == "[Content_Types].xml":
                content = content.replace(b"presentation.main+xml", b"template.main+xml")
            new.writestr(item, content)
    return made


# --- Slides ---------------------------------------------------------------------------------


def test_each_table_and_chart_gets_a_slide_and_texts_share_one(sales, tmp_path):
    report = Report("Sales", subtitle="Early 2026", footnotes=["Made up"])
    report.table(sales[["region", "amount"]], title="Rows")
    report.text("First")
    report.text("Second")
    report.chart(sales, "column", x="region", y="amount", title="By region")
    deck = saved(report, tmp_path)
    assert [title(slide) for slide in deck.slides] == ["Sales", "Rows", "Sales", "By region"]
    assert "Early 2026" in words(deck.slides[0])
    assert "First\nSecond" in words(deck.slides[2])
    assert "Made up" in words(deck.slides[1]) and "Made up" in words(deck.slides[3])
    assert deck.core_properties.title == "Sales" and deck.core_properties.author == ""


def test_no_slide_asks_for_text(sales, tmp_path):
    report = Report("Sales")
    report.table(sales)
    for slide in saved(report, tmp_path).slides:
        assert all(holder.has_text_frame and holder.text_frame.text for holder in slide.placeholders)


def test_the_slide_number_is_read_last(sales, tmp_path):
    report = Report("Sales", footnotes=["A note"])
    report.table(sales)
    for slide in saved(report, tmp_path).slides:
        assert list(slide.shapes)[-1].placeholder_format.type == PP_PLACEHOLDER.SLIDE_NUMBER


def test_the_slides_are_wide_and_have_the_style(sales, tmp_path):
    report = Report("Sales", style=Style(color="#ffd400", font="Georgia"))
    report.table(sales)
    deck = saved(report, tmp_path)
    assert deck.slide_width / deck.slide_height == pytest.approx(16 / 9)
    assert "type" not in deck.part._element.find(qn("p:sldSz")).attrib
    cell = tables(deck)[0].cell(0, 0)
    assert cell.fill.fore_color.rgb == RGBColor.from_string("FFD400")
    assert cell.text_frame.paragraphs[0].runs[0].font.color.rgb == RGBColor(0, 0, 0)  # white can't be read on yellow
    with zipfile.ZipFile(tmp_path / "report.pptx") as file:
        theme = file.read("ppt/theme/theme1.xml").decode()
    assert theme.count('typeface="Georgia"') == 2 and 'val="ffd400"' in theme


def test_long_text_goes_on(tmp_path):
    report = Report("Words")
    report.text(" ".join(["several words"] * 600))
    deck = saved(report, tmp_path)
    assert len(deck.slides) > 2
    assert " ".join(words(slide)[1] for slide in list(deck.slides)[1:]).split() == ["several", "words"] * 600


# --- Tables ---------------------------------------------------------------------------------


def test_a_table_is_a_table(sales, tmp_path):
    report = Report("Sales")
    report.summary(sales, rows="region", values={"amount": "sum"}, formats={"amount": "DOLLAR10.2"})
    found = rows(tables(saved(report, tmp_path))[0])
    assert found[2][:2] == ["East", "$30.50"]
    assert found[-1][0] == "Total" and "$100.50" in found[-1]


def test_groups_and_headings_are_merged(sales, tmp_path):
    report = Report("Sales")
    report.summary(sales, rows=["region", "type"], values={"amount": "sum"}, subtotals=True)
    table = tables(saved(report, tmp_path))[0]
    assert table.cell(0, 0).is_merge_origin and table.cell(0, 0).span_height == 2
    assert table.cell(2, 0).is_merge_origin and table.cell(2, 0).span_height == 3
    assert table.cell(2, 0).text_frame.text == "East" and table.cell(3, 0).is_spanned


def test_a_long_table_goes_on_with_its_headings_and_group(tmp_path):
    long = pd.DataFrame({"group": ["A"] * 30 + ["B"] * 10, "n": range(40), "amount": range(40)})
    report = Report("Long")
    report.summary(long, rows=["group", "n"], values={"amount": "sum"}, title="Numbers", subtotals=True)
    deck = saved(report, tmp_path)
    found = tables(deck)
    count = len(found)
    assert count > 1
    assert (
        title(deck.slides[1]) == f"Numbers (1 of {count})" and title(deck.slides[-1]) == f"Numbers ({count} of {count})"
    )
    for table in found:
        assert rows(table)[:2] == rows(found[0])[:2]
        assert rows(table)[2][0] in ("A", "B")  # says which group it is again
    numbers = [row[1] for table in found for row in rows(table)[2:] if row[1].isdigit()]
    assert numbers == [str(number) for number in range(40)]


@pytest.mark.parametrize("count", range(10, 45))
def test_a_total_never_stands_alone(count, tmp_path):
    report = Report("Long")
    report.table(pd.DataFrame({"n": [f"row {n}" for n in range(count)], "amount": range(count)}), totals=["amount"])
    last = rows(tables(saved(report, tmp_path))[-1])
    assert len(last) >= 3 and last[-1][0] == "Total"


def test_tables_stay_on_the_slide(tmp_path):
    long = pd.DataFrame({"name": ["a rather long name that has to be broken"] * 60, "n": range(60)})
    report = Report("Long", footnotes=["A note"])
    report.table(long)
    deck = saved(report, tmp_path)
    for slide in list(deck.slides)[1:]:
        notes = next(shape for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text == "A note")
        table = next(shape for shape in slide.shapes if shape.has_table)
        assert table.top + sum(row.height for row in table.table.rows) <= notes.top
        assert table.left + sum(column.width for column in table.table.columns) <= deck.slide_width


def test_too_many_slides_is_an_error(tmp_path):
    report = Report("Long")
    report.table(pd.DataFrame({"n": range(1000)}), title="All of it")
    with pytest.raises(DataError, match=r"'All of it' has 1,000 rows and would need \d+ slides. The most is 10"):
        report.save(tmp_path / "report.pptx")
    assert not list(tmp_path.iterdir())


def test_too_many_columns_is_an_error(tmp_path):
    report = Report("Wide")
    report.table(pd.DataFrame({f"column number {n}": [123456] for n in range(30)}))
    with pytest.raises(DataError, match="has 30 columns, which is too wide"):
        report.save(tmp_path / "report.pptx")


def test_an_empty_table_has_its_headings(sales, tmp_path):
    report = Report("Nothing")
    report.table(sales.head(0))
    assert len(tables(saved(report, tmp_path))[0].rows) == 1


def test_measuring_text():
    assert length("WWW", 10) > length("iii", 10)
    assert lines("one two", 12, Pt(500)) == 1
    exact = length("one", 12)
    assert lines("one", 12, Pt(exact + 1)) == 1 and lines("one one", 12, Pt(exact + 1)) == 2
    assert lines("x" * 100, 12, Pt(100)) > 5
    assert _split("one two three", 12, Pt(500), 1) == ["one two three"]


# --- Charts ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "options", "expected"),
    [
        ("column", {"x": "region"}, XL_CHART_TYPE.COLUMN_CLUSTERED),
        ("column", {"x": "region", "by": "type", "stacked": True}, XL_CHART_TYPE.COLUMN_STACKED),
        ("bar", {"x": "region"}, XL_CHART_TYPE.BAR_CLUSTERED),
        ("line", {"x": "day"}, XL_CHART_TYPE.LINE_MARKERS),
        ("pie", {"x": "region"}, XL_CHART_TYPE.PIE),
        ("scatter", {"x": "amount"}, XL_CHART_TYPE.XY_SCATTER),
    ],
)
def test_charts_can_be_changed_in_powerpoint(kind, options, expected, sales, tmp_path):
    report = Report("Charts")
    report.chart(sales, kind, y="amount", **options)
    deck = saved(report, tmp_path)
    (chart,) = charts(deck)
    assert chart.chart_type == expected
    book = openpyxl.load_workbook(io.BytesIO(chart.part.chart_workbook.xlsx_part.blob))
    shown = [value for one in chart.plots[0].series for value in one.values]
    kept = [cell.value for row in book.active.iter_rows() for cell in row]
    assert shown and all(value in kept for value in shown)
    frame = next(shape for shape in deck.slides[1].shapes if shape.has_chart)
    assert frame._element.xpath(".//p:cNvPr")[0].get("descr")


def test_the_sheet_behind_a_chart_matches_every_reference(sales, tmp_path):
    report = Report("Charts")
    report.chart(sales, "column", x="region", y="amount", by="type")
    report.chart(sales, "scatter", x="amount", y="amount", by="type")
    report.chart(sales, "line", x="day", y="amount")
    for chart in charts(saved(report, tmp_path)):
        sheet = openpyxl.load_workbook(io.BytesIO(chart.part.chart_workbook.xlsx_part.blob))["Sheet1"]
        checked = 0
        for place in chart._chartSpace.iter(qn("c:strRef"), qn("c:numRef")):
            where = place.find(qn("c:f")).text.partition("!")[2].replace("$", "")
            cells = sheet[where] if ":" in where else ((sheet[where],),)
            values = [cell.value for row in cells for cell in row]
            for point in place.iter(qn("c:pt")):
                value, shown = values[int(point.get("idx"))], point.find(qn("c:v")).text
                if isinstance(value, datetime):
                    value = (value - datetime(1899, 12, 30)).days
                assert float(shown) == value if place.tag == qn("c:numRef") else shown == value
                checked += 1
        assert checked


# PowerPoint wants the parts of an axis in this order, each at most once. Otherwise it offers to repair the file,
# and the chart is gone. LibreOffice and python-pptx don't mind, so nothing else here would notice.
AXIS = """
axId scaling delete axPos majorGridlines minorGridlines title numFmt majorTickMark minorTickMark
tickLblPos spPr txPr crossAx crosses crossesAt crossBetween auto lblAlgn lblOffset noMultiLvlLbl
baseTimeUnit majorUnit majorTimeUnit minorUnit minorTimeUnit dispUnits extLst
""".split()
REPEATED = {"ser", "pt", "axId", "valAx", "p", "r", "dPt"}


@pytest.mark.parametrize("by", ["", "type"])
@pytest.mark.parametrize(
    ("kind", "x", "stacked"),
    [
        *[("column", "region", False), ("column", "region", True), ("bar", "region", False), ("bar", "region", True)],
        *[("column", "day", False), ("line", "region", False), ("line", "day", False), ("scatter", "amount", False)],
    ],
)
def test_powerpoint_can_open_the_chart(kind, x, stacked, by, sales, tmp_path):
    report = Report("Charts")
    report.chart(sales, kind, x=x, y="amount", by=by, stacked=stacked)
    (chart,) = charts(saved(report, tmp_path))
    for parent in chart._chartSpace.iter():
        names = [str(child.tag).rpartition("}")[2] for child in parent]
        once = [name for name in names if name not in REPEATED]
        assert len(once) == len(set(once)), f"{parent.tag} has a part twice: {names}"
        if str(parent.tag).endswith("Ax") and names:
            assert names == sorted(names, key=AXIS.index)
    for number in chart._chartSpace.iter(qn("c:axId"), qn("c:crossAx")):
        assert int(number.get("val")) >= 0
    # It refuses labels outside the end of a bar that others are stacked on.
    if "Stacked" in str(chart._chartSpace.xpath("//c:grouping/@val")):
        assert not chart._chartSpace.xpath("//c:dLblPos[@val='outEnd']")


def test_one_set_of_bars_is_never_stacked(sales, tmp_path):
    report = Report("Charts")
    report.chart(sales, "column", x="region", y="amount", stacked=True)
    (chart,) = charts(saved(report, tmp_path))
    assert chart.chart_type == XL_CHART_TYPE.COLUMN_CLUSTERED


def test_characters_that_a_file_cant_hold_are_left_out(tmp_path):
    odd = pd.DataFrame({"na\x07me": ["a\x07b", "c & <d>"], "amount": [1, 2]})
    report = Report("Long title \x07 " * 40, "sub\x0btitle", footnotes=["no\x00te"])
    report.table(odd, title="ta\x07ble")
    report.chart(odd, "column", x="na\x07me", y="amount", title="ch\x07art")
    report.text("wo\x1frds")
    deck = saved(report, tmp_path)
    assert [title(slide) for slide in deck.slides][1:3] == ["table", "chart"]
    assert rows(tables(deck)[0])[1][0] == "ab"
    assert list(charts(deck)[0].plots[0].categories) == ["ab", "c & <d>"]


def test_text_never_becomes_a_formula(tmp_path):
    bad = pd.DataFrame({"name": ["=1+1", '=HYPERLINK("http://x")'], "amount": [1, 2]})
    report = Report("Charts")
    report.chart(bad, "column", x="name", y="amount")
    (chart,) = charts(saved(report, tmp_path))
    sheet = openpyxl.load_workbook(io.BytesIO(chart.part.chart_workbook.xlsx_part.blob)).active
    found = {cell.value: cell.data_type for row in sheet.iter_rows() for cell in row}
    assert found["=1+1"] == "s" and "f" not in found.values()


def test_bars_start_at_zero_and_read_from_the_top(sales, tmp_path):
    report = Report("Charts")
    report.chart(sales, "bar", x="region", y="amount")
    (chart,) = charts(saved(report, tmp_path))
    assert chart.value_axis.minimum_scale == 0 and chart.category_axis.reverse_order


def test_a_note_about_a_chart_is_on_its_slide(sales, tmp_path):
    sales.loc[0, "amount"] = None
    report = Report("Charts")
    report.chart(sales, "scatter", x="amount", y="amount")
    assert any("missing" in text for text in words(saved(report, tmp_path).slides[1]))


# --- Templates ------------------------------------------------------------------------------


@pytest.mark.parametrize("ending", [".pptx", ".potx"])
def test_a_template(ending, sales, tmp_path):
    file = template(tmp_path)
    file = as_potx(file) if ending == ".potx" else file
    report = Report("Sales", subtitle="Early", style=Style(template=str(file)))
    report.table(sales, title="Rows")
    report.chart(sales, "column", x="region", y="amount", by="type")
    deck = saved(report, tmp_path)
    assert [slide.slide_layout.name for slide in deck.slides] == ["Acme 0", "Acme 5", "Acme 5"]
    assert "SAMPLE" not in [title(slide) for slide in deck.slides]
    with zipfile.ZipFile(tmp_path / "report.pptx") as made:
        assert b"sectionLst" not in made.read("ppt/presentation.xml")
        assert b"presentation.main+xml" in made.read("[Content_Types].xml")
        slides = [name for name in made.namelist() if name.startswith("ppt/slides/slide")]
        assert len(slides) == 3 and len(set(made.namelist())) == len(made.namelist())
        assert not any(b"SAMPLE" in made.read(name) for name in slides)
    assert tables(deck)[0].cell(0, 0).fill.fore_color.theme_color == 5  # the template's first color
    assert charts(deck)[0].plots[0].series[1].format.fill.fore_color.theme_color == 6


def test_layouts_can_be_named(sales, tmp_path):
    style = Style(template=str(template(tmp_path)), title_layout="acme 2", content_layout="Acme 1")
    report = Report("Sales", style=style)
    report.table(sales)
    assert [slide.slide_layout.name for slide in saved(report, tmp_path).slides] == ["Acme 2", "Acme 1"]


def test_a_layout_that_isnt_there(sales, tmp_path):
    report = Report("Sales", style=Style(template=str(template(tmp_path)), content_layout="Tables"))
    report.table(sales)
    with pytest.raises(DataError, match="no layout called 'Tables'. It has Acme 0, Acme 1"):
        report.save(tmp_path / "report.pptx")


def test_a_layout_without_a_title(sales, tmp_path):
    report = Report("Sales", style=Style(template=str(template(tmp_path)), content_layout="Acme 6"))
    report.table(sales)
    with pytest.raises(DataError, match="'Acme 6' has no place for a title"):
        report.save(tmp_path / "report.pptx")


def test_words_in_the_templates_footer_are_kept(sales, tmp_path):
    def footer(deck):
        for holder in deck.slide_layouts[5].placeholders:
            if holder.placeholder_format.type == PP_PLACEHOLDER.FOOTER:
                holder.text_frame.text = "For internal use"

    report = Report("Sales", style=Style(template=str(template(tmp_path, change=footer))))
    report.table(sales)
    assert "For internal use" in words(saved(report, tmp_path).slides[1])


def test_a_template_that_cant_be_read(sales, tmp_path):
    (tmp_path / "bad.pptx").write_bytes(b"not a presentation")
    for name, message in (
        ("bad", "bad.pptx isn't a PowerPoint file that can be read"),
        ("gone", "There is no template"),
    ):
        report = Report("Sales", style=Style(template=str(tmp_path / f"{name}.pptx")))
        report.table(sales)
        with pytest.raises(DataError, match=message):
            report.save(tmp_path / "report.pptx")
    with pytest.raises(ValueError, match=".pptx or .potx"):
        Style(template="template.docx")


def test_a_team_keeps_its_template(sales, tmp_path, monkeypatch):
    team = tmp_path / "team"
    team.mkdir()
    monkeypatch.setenv("STATSFORGE_TEAM_FOLDER", str(team))
    save_style(Style(template=str(template(tmp_path))))
    (tmp_path / "template.pptx").unlink()
    save_style(team_style())  # saving it again keeps the file
    report = Report("Sales")
    report.table(sales)
    assert saved(report, tmp_path).slides[1].slide_layout.name == "Acme 5"
