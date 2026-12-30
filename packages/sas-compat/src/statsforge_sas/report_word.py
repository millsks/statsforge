"""Reports as Word documents, with tables that people can change. Charts are pictures."""

import io
import re
from html import escape

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Pt, RGBColor

from .database import DataError
from .report import Table, Text, readable_on
from .report_chart import INK, SOFT, Chart, picture
from .report_fit import MARGIN, MOST_CELLS, fit_page, paper_size, say_who_made_it
from .report_html import _empty_after, _runs, numbers

LONG_GROUP = 25  # rows. Word can't repeat a group's name on the next page, so longer ones say it on each row.
LINE, SHADE = "d5d8d6", "f5f4f0"


def write(report, file):
    _Paper(report).make().save(file)


class _Paper:
    def __init__(self, report):
        self.report, self.style = report, report.style
        self.paper = Document()
        self.sideways = False
        self._set_up()

    def make(self):
        report, paper = self.report, self.paper
        if self.style.logo:
            picture_ = paper.add_picture(self.style.logo)
            scale = min(Pt(180) / picture_.width, Pt(42) / picture_.height)
            picture_.width, picture_.height = int(picture_.width * scale), int(picture_.height * scale)
            _describe(picture_, self.style.logo_text)
        paper.add_paragraph(report.title, "Title")
        if report.subtitle:
            paper.add_paragraph(report.subtitle, "Subtitle")
        cells, charts = 0, []
        for _, part in report.parts:
            if isinstance(part, Text):
                self.turn(False)
                paper.add_paragraph(part.text)
            elif isinstance(part, Chart):
                self.chart(part)
                if found := numbers(part):
                    charts.append(found)
            else:
                cells += len(part.columns) * len(part.kinds)
                if cells > MOST_CELLS:
                    raise DataError(
                        f"The tables have more than {MOST_CELLS:,} cells, which is too many for Word. Show a summary, "
                        "and save all the rows as Excel."
                    )
                self.table(part, report.title)
        for note in report.all_footnotes:
            paper.add_paragraph(note, "Caption")
        if charts:
            self.turn(False)
            paper.add_heading("Numbers in the charts", 1)
            for table, name in charts:
                table.title = name.partition(": ")[2]
                self.table(table, name, 2)
        return paper

    def _set_up(self):
        paper, style = self.paper, self.style
        say_who_made_it(paper.core_properties, self.report)
        if thumbnail := [key for key, one in paper.part.package.rels.items() if one.reltype.endswith("/thumbnail")]:
            paper.part.package.rels.pop(thumbnail[0])  # a picture of the empty document that this starts from
        settings = paper.settings.element
        settings.find(qn("w:zoom")).set(qn("w:percent"), "100")
        for setting in settings.iter(qn("w:compatSetting")):  # or Word says "Compatibility Mode"
            if setting.get(qn("w:name")) == "compatibilityMode":
                setting.set(qn("w:val"), "15")
        soft = SOFT[1:]
        for name, size, color, bold, before, after in (
            ("Normal", 10, INK[1:], False, 0, 8),
            ("Title", 20, INK[1:], True, 0, 4),
            ("Subtitle", 12, soft, False, 0, 12),
            ("Heading 1", 13, INK[1:], True, 14, 5),
            ("Heading 2", 11, INK[1:], True, 10, 4),
            ("Caption", 8.5, soft, False, 0, 4),
            ("Footer", 8, soft, False, 0, 0),
        ):
            one = paper.styles[name]
            fonts = one.element.get_or_add_rPr().get_or_add_rFonts()
            fonts.attrib.clear()  # it names the theme's fonts, and those win
            for script in ("ascii", "hAnsi", "cs", "eastAsia"):
                fonts.set(qn(f"w:{script}"), style.font)
            one.font.size, one.font.bold, one.font.italic = Pt(size), bold, False
            one.font.color.rgb = RGBColor.from_string(color.upper())
            for spacing in one.element.rPr.findall(qn("w:spacing")):
                one.element.rPr.remove(spacing)
            one.paragraph_format.space_before, one.paragraph_format.space_after = Pt(before), Pt(after)
            one.paragraph_format.line_spacing = 1.0 if name != "Normal" else 1.15
            for border in one.element.get_or_add_pPr().findall(qn("w:pBdr")):
                one.element.pPr.remove(border)
        paper.styles["Title"].paragraph_format.keep_with_next = True
        section = paper.sections[0]
        self._size(section)
        self._footer(section)

    def _size(self, section):
        short, long = paper_size(self.style)
        wide, tall = (long, short) if self.sideways else (short, long)
        section.orientation = WD_ORIENT.LANDSCAPE if self.sideways else WD_ORIENT.PORTRAIT
        section.page_width, section.page_height = Pt(wide), Pt(tall)
        section.left_margin = section.right_margin = section.top_margin = Pt(MARGIN)
        section.bottom_margin, section.footer_distance, section.header_distance = Pt(54), Pt(28), Pt(28)

    def _footer(self, section):
        section.footer.is_linked_to_previous = False
        line = section.footer.paragraphs[0]
        line.style = "Footer"
        for stop in self.paper.styles["Footer"].element.pPr.findall(qn("w:tabs")):
            stop.getparent().remove(stop)
        wide = paper_size(self.style)[1 if self.sideways else 0]
        line.paragraph_format.tab_stops.add_tab_stop(Pt(wide - 2 * MARGIN), WD_TAB_ALIGNMENT.RIGHT)
        title = self.report.title
        line.add_run(title if len(title) <= 80 else title[:79].rstrip() + "…")
        line.add_run("\tPage ")
        _field(line, "PAGE")
        line.add_run(" of ")
        _field(line, "NUMPAGES")

    def turn(self, sideways: bool):
        """What follows goes on pages that are turned this way."""
        if sideways != self.sideways:
            self.sideways = sideways
            section = self.paper.add_section(WD_SECTION.NEW_PAGE)
            self._size(section)
            self._footer(section)

    # --- Charts and tables --------------------------------------------------------

    def chart(self, chart: Chart):
        self.turn(False)
        if chart.title:
            self.paper.add_heading(chart.title, 1)
        drawn = self.paper.add_picture(io.BytesIO(picture(chart, self.style, "png")))
        room = paper_size(self.style)[0] - 2 * MARGIN
        drawn.height, drawn.width = int(drawn.height * Pt(room) / drawn.width), Pt(room)
        most = Pt(paper_size(self.style)[1] - 220)
        if drawn.height > most:
            drawn.width, drawn.height = int(drawn.width * most / drawn.height), most
        _describe(drawn, chart.description)
        if chart.note:
            self.paper.paragraphs[-1].paragraph_format.keep_with_next = True
            self.paper.add_paragraph(chart.note, "Caption")

    def table(self, table: Table, name: str, level: int = 1):
        size, widths, sideways = fit_page(table, self.style)
        self.turn(sideways)
        if table.title:
            self.paper.add_heading(table.title, level)
        self.paper.element.body.insert_element_before(self._grid(table, name, size, widths), "w:sectPr")
        self.paper.add_paragraph().paragraph_format.space_after = Pt(2)  # two tables in a row would become one

    def _grid(self, table: Table, name: str, size: int, widths: list[int]):
        """The table. It's written as text, because the library takes minutes for a long one."""
        twips = [round(width / 635) for width in widths]
        shown = [column.shown for column in table.columns]
        numeric = [column.numeric for column in table.columns]
        rows, count = [], len(table.columns)
        fill, ink = self.style.color[1:], readable_on(self.style.color)[1:]
        look = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>'
        covered: dict[int, tuple[int, int]] = {}  # the cells that go on from the line above: how wide, how many lines
        for line in table.headings():
            cells, starts, place = [], {at: (text, wide, tall) for text, at, wide, tall in line}, 0
            while place < count:
                if place in covered:
                    wide, left = covered.pop(place)
                    cells.append(_cell(twips[place : place + wide], "", size, look, merge="<w:vMerge/>"))
                    if left > 1:
                        covered[-place - 1] = (wide, left - 1)
                else:
                    text, wide, tall = starts[place]
                    side = "center" if wide > 1 else "right" if numeric[place] else "left"
                    merge = '<w:vMerge w:val="restart"/>' if tall > 1 else ""
                    cells.append(
                        _cell(twips[place : place + wide], text, size, look, side, merge, True, ink, at="bottom")
                    )
                    if tall > 1:
                        covered[-place - 1] = (wide, tall - 1)
                place += wide
            covered = {-key - 1: value for key, value in covered.items()}
            rows.append(f"<w:tr><w:trPr><w:cantSplit/><w:tblHeader/></w:trPr>{''.join(cells)}</w:tr>")
        runs = [_runs(table, shown, place) for place in range(table.groups)]
        for place, run in enumerate(runs):
            for start in [row for row, tall in enumerate(run) if tall > LONG_GROUP]:
                tall = run[start]
                run[start : start + tall] = [1] * tall
                shown[place][start : start + tall] = [shown[place][start]] * tall
        for row, kind in enumerate(table.kinds):
            cells, place = [], 0
            # A total stays on the page of the row before it.
            keep = row + 1 < len(table.kinds) and table.kinds[row + 1] != "data"
            line = "single" if kind != "total" else "total"
            while place < count:
                wide = _empty_after(table, shown, place, row) if place < table.groups else 1
                goes_on = place < table.groups and runs[place][row] == 0
                merge = ""
                if goes_on:
                    merge, wide = "<w:vMerge/>", 1
                elif place < table.groups and runs[place][row] > 1:
                    merge = '<w:vMerge w:val="restart"/>'
                last = place >= table.groups or row + 1 == len(table.kinds) or runs[place][row + 1] != 0
                look = self._borders(line, last)
                if kind == "subtotal" and not merge:
                    look += f'<w:shd w:val="clear" w:color="auto" w:fill="{SHADE}"/>'
                text = "" if goes_on else shown[place][row]
                side = "right" if numeric[place] else "left"
                bold = kind != "data" and not merge
                cells.append(_cell(twips[place : place + wide], text, size, look, side, merge, bold, keep=keep))
                place += wide
            rows.append(f"<w:tr><w:trPr><w:cantSplit/></w:trPr>{''.join(cells)}</w:tr>")
        if not table.kinds:
            rows.append(f"<w:tr>{_cell(twips, 'No rows', size, self._borders('single', True))}</w:tr>")
        pad = round(size * 0.6 * 20)
        return parse_xml(
            f"<w:tbl {nsdecls('w')}><w:tblPr>"
            f'<w:tblW w:w="{sum(twips)}" w:type="dxa"/><w:tblLayout w:type="fixed"/>'
            f'<w:tblCellMar><w:top w:w="{size * 4}" w:type="dxa"/><w:left w:w="{pad}" w:type="dxa"/>'
            f'<w:bottom w:w="{size * 4}" w:type="dxa"/><w:right w:w="{pad}" w:type="dxa"/></w:tblCellMar>'
            '<w:tblLook w:val="0020" w:firstRow="1" w:lastRow="0" w:firstColumn="0" w:lastColumn="0" w:noHBand="1" '
            f'w:noVBand="1"/><w:tblCaption w:val="{escape(table.title or name)}"/></w:tblPr>'
            f"<w:tblGrid>{''.join(f'<w:gridCol w:w="{one}"/>' for one in twips)}</w:tblGrid>{''.join(rows)}</w:tbl>"
        )

    def _borders(self, kind: str, last: bool) -> str:
        if kind == "total":
            color = self.style.color[1:]
            edges = [
                f'<w:{side} w:val="single" w:sz="12" w:space="0" w:color="{color}"/>' for side in ("top", "bottom")
            ]
            return f"<w:tcBorders>{''.join(edges)}</w:tcBorders>"
        if not last:
            return ""
        return f'<w:tcBorders><w:bottom w:val="single" w:sz="4" w:space="0" w:color="{LINE}"/></w:tcBorders>'


def _cell(widths, text, size, look, side="left", merge="", bold=False, color="", at="top", keep=False) -> str:
    """One cell. Word is strict about the order in here."""
    span = f'<w:gridSpan w:val="{len(widths)}"/>' if len(widths) > 1 else ""
    font = f"<w:rPr>{'<w:b/>' if bold else ''}{f'<w:color w:val="{color}"/>' if color else ''}"
    font += f'<w:sz w:val="{size * 2}"/><w:szCs w:val="{size * 2}"/></w:rPr>'
    pieces = [
        "<w:br/>" if one == "\n" else "<w:tab/>" if one == "\t" else f'<w:t xml:space="preserve">{escape(one)}</w:t>'
        for one in re.split(r"(\n|\t)", text.replace("\r\n", "\n").replace("\r", "\n"))
        if one
    ]
    run = f"<w:r>{font}{''.join(pieces)}</w:r>" if pieces else ""
    return (
        f'<w:tc><w:tcPr><w:tcW w:w="{sum(widths)}" w:type="dxa"/>{span}{merge}{look}<w:vAlign w:val="{at}"/></w:tcPr>'
        f'<w:p><w:pPr>{"<w:keepNext/>" if keep else ""}<w:spacing w:before="0" w:after="0" w:line="240" '
        f'w:lineRule="auto"/><w:jc w:val="{side}"/>{font}</w:pPr>{run}</w:p></w:tc>'
    )


def _field(paragraph, name: str):
    """A number that Word works out."""
    for kind in ("begin", None, "separate", "text", "end"):
        run = paragraph.add_run("1" if kind == "text" else "")
        if kind is None:
            code = OxmlElement("w:instrText")
            code.set(qn("xml:space"), "preserve")
            code.text = f" {name} "
            run._r.append(code)
        elif kind != "text":
            mark = OxmlElement("w:fldChar")
            mark.set(qn("w:fldCharType"), kind)
            run._r.append(mark)


def _describe(drawn, text: str):
    """What someone hears who can't see it."""
    drawn._inline.docPr.set("descr", text)
