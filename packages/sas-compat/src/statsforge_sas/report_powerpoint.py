"""Reports as PowerPoint slides, with tables and charts that people can change.

There is a title slide, then a slide for each table, chart and run of text. A long table goes on to the next slides.
"""

import copy
import io
import math
import zipfile
from datetime import datetime
from pathlib import Path

import xlsxwriter
from lxml import etree
from pptx import Presentation
from pptx.chart.data import CategoryChartData, XyChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import (
    XL_CHART_TYPE,
    XL_LABEL_POSITION,
    XL_LEGEND_POSITION,
    XL_MARKER_STYLE,
    XL_TICK_LABEL_POSITION,
)
from pptx.enum.dml import MSO_THEME_COLOR
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

from .database import DataError
from .report import Column, Style, Table, Text, readable_on
from .report_chart import INK, Chart
from .report_excel import _long, number_format
from .report_html import _empty_after, _runs

MOST_SLIDES = 10  # for one table
SIZES = (14, 12, 11, 10)  # of the text in a table, in points. Smaller can't be read in a room.
PLAIN_TABLE = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"  # PowerPoint's "No Style, No Grid"
LINE = "d5d8d6"
TITLES = (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE)
CONTENT = (PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.TABLE, PP_PLACEHOLDER.CHART)
SHAPES = [getattr(XL_MARKER_STYLE, name) for name in "CIRCLE SQUARE TRIANGLE DIAMOND X STAR PLUS DASH".split()]
SMALL = (PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER)


def write(report, file):
    deck = _Deck(report)
    deck.title_slide()
    waiting: list[str] = []
    for _, part in report.parts:
        if isinstance(part, Text):
            waiting.append(part.text)
            continue
        deck.text(waiting)
        waiting = []
        (deck.table if isinstance(part, Table) else deck.chart)(part)
    deck.text(waiting)
    for slide in deck.slides.slides:  # so that a screen reader says the footer and the slide's number last
        for holder in [one for one in slide.placeholders if one.placeholder_format.type in SMALL]:
            slide.shapes._spTree.append(holder._element)
    deck.slides.core_properties.title = report.title[:255]
    deck.slides.core_properties.subject = report.subtitle[:255]
    deck.slides.core_properties.author = ""
    deck.slides.save(file)


class _Deck:
    def __init__(self, report):
        self.report, self.style = report, report.style
        self.own = bool(self.style.template)
        self.slides = _open(self.style.template) if self.own else _usual(self.style)
        layouts = [layout for master in self.slides.slide_masters for layout in master.slide_layouts]
        self.first = _pick(layouts, self.style.title_layout, _for_titles, "title_layout")
        self.main = _pick(layouts, self.style.content_layout, _for_content, "content_layout")
        self.area = _area(self.slides, self.main, layouts)
        accent = _theme_color(self.main, "accent1") if self.own else self.style.color
        self.on_color = RGBColor.from_string(readable_on(accent)[1:])

    # --- Slides -------------------------------------------------------------------

    def slide(self, title: str, layout=None):
        layout = layout or self.main
        made = self.slides.slides.add_slide(layout)
        for holder in list(made.placeholders):
            if holder.placeholder_format.type in TITLES:
                holder.text_frame.text = title
            elif holder.placeholder_format.type != PP_PLACEHOLDER.SUBTITLE:
                holder._element.getparent().remove(holder._element)  # or it would say "Click to add text"
        for holder in layout.placeholders:  # the library leaves these out
            kind, words = (
                holder.placeholder_format.type,
                holder.text_frame.text.strip() if holder.has_text_frame else "",
            )
            # A footer often says who may see the slides, so it's kept when the template has words in it.
            footer = kind == PP_PLACEHOLDER.FOOTER and words and not words.startswith("<")
            if kind == PP_PLACEHOLDER.SLIDE_NUMBER or footer:
                made.shapes._spTree.append(copy.deepcopy(holder._element))
        return made

    def title_slide(self):
        made = self.slide(self.report.title, self.first)
        subtitles = [one for one in made.placeholders if one.placeholder_format.type == PP_PLACEHOLDER.SUBTITLE]
        for place, holder in enumerate(subtitles):
            if place == 0 and self.report.subtitle:
                holder.text_frame.text = self.report.subtitle
            else:
                holder._element.getparent().remove(holder._element)
        if self.style.logo and not self.own:
            picture = made.shapes.add_picture(self.style.logo, Emu(0), Emu(0))
            scale = min(Pt(170) / picture.width, Pt(52) / picture.height)
            picture.width, picture.height = int(picture.width * scale), int(picture.height * scale)
            picture.left, picture.top = Pt(48), Pt(40)
            _describe(picture, self.style.logo_text)

    def notes(self, slide, more: str = "") -> int:
        """Footnotes at the bottom of the slide. Returns the height that they take."""
        lines = [line for line in (more, *self.report.all_footnotes) if line]
        if not lines:
            return 0
        left, top, width, height = self.area
        rows = sum(_lines(line, 10, width) for line in lines)
        tall = Pt(rows * 12.5 + 8)
        box = slide.shapes.add_textbox(left, top + height - tall, width, tall)
        self.write(box.text_frame, lines, 10)
        return tall

    def write(self, frame, lines, size, **options):
        frame.word_wrap, frame.auto_size = True, MSO_AUTO_SIZE.NONE
        frame.margin_left = frame.margin_right = 0
        for place, line in enumerate(lines):
            paragraph = frame.paragraphs[0] if place == 0 else frame.add_paragraph()
            paragraph.space_after = Pt(options.get("after", 0))
            run = paragraph.add_run()
            run.text = line
            run.font.size = Pt(size)

    def text(self, paragraphs: list[str]):
        _, _, width, height = self.area
        most = int(height / Pt(18 * 1.3)) - 1
        pages, used = [[]], 0
        for paragraph in paragraphs:
            for piece in _split(paragraph, 18, width, most):
                rows = _lines(piece, 18, width) + 0.5
                if pages[-1] and used + rows > most:
                    pages.append([])
                    used = 0
                pages[-1].append(piece)
                used += rows
        for page in pages if paragraphs else ():
            made = self.slide(self.report.title)
            self.write(made.shapes.add_textbox(*self.area).text_frame, page, 18, after=9)

    # --- Tables -------------------------------------------------------------------

    def table(self, table: Table):
        title = table.title or self.report.title
        room = self.area[3] - self._notes_height()
        size, widths = _fit(table, self.area[2])
        pages = _pages(table, size, widths, room)
        if len(pages) > MOST_SLIDES:
            raise DataError(
                f"The table {title!r} has {len(table.kinds):,} rows and would need {len(pages)} slides. The most is "
                f"{MOST_SLIDES}. Show a summary or the largest rows, and save the whole table as Excel."
            )
        for number, rows in enumerate(pages, start=1):
            made = self.slide(f"{title} ({number} of {len(pages)})" if len(pages) > 1 else title)
            self._grid(made, _part(table, rows), size, widths, title)
            self.notes(made)

    def _notes_height(self) -> int:
        lines = self.report.all_footnotes
        return Pt(sum(_lines(line, 10, self.area[2]) for line in lines) * 12.5 + 16) if lines else 0

    def _grid(self, slide, table: Table, size, widths, title):
        left, top, _, _ = self.area
        rows = table.depth + len(table.kinds)
        frame = slide.shapes.add_table(rows, len(table.columns), left, top, sum(widths), Pt(1) * rows)
        _describe(frame, f"Table: {title}")
        grid = frame.table
        grid.first_row, grid.horz_banding = True, False
        frame._element.find(f".//{qn('a:tableStyleId')}").text = PLAIN_TABLE
        for place, width in enumerate(widths):
            grid.columns[place].width = width
        shown, numbers = [column.shown for column in table.columns], [column.numeric for column in table.columns]
        for line, cells in enumerate(table.headings()):
            for text, place, wide, tall in cells:
                cell = grid.cell(line, place)
                if wide > 1 or tall > 1:
                    cell.merge(grid.cell(line + tall - 1, place + wide - 1))
                side = PP_ALIGN.CENTER if wide > 1 else PP_ALIGN.RIGHT if numbers[place] else PP_ALIGN.LEFT
                self._cell(cell, text, size, side, heading=True)
            for place in range(len(table.columns)):
                self._fill(grid.cell(line, place))
        runs = [_runs(table, shown, place) for place in range(table.groups)]
        for row, kind in enumerate(table.kinds):
            line = row + table.depth
            for place, column in enumerate(table.columns):
                cell = grid.cell(line, place)
                if cell.is_spanned:
                    continue
                if place < table.groups and runs[place][row] == 0:
                    continue
                tall = runs[place][row] if place < table.groups else 1
                wide = _empty_after(table, shown, place, row) if place < table.groups else 1
                if tall > 1 or wide > 1:
                    cell.merge(grid.cell(line + tall - 1, place + wide - 1))
                side = PP_ALIGN.RIGHT if column.numeric else PP_ALIGN.LEFT
                self._cell(cell, shown[place][row], size, side, bold=kind != "data")
            for place in range(len(table.columns)):
                heavy = kind == "total"
                _border(grid.cell(line, place), "lnT", 1.5 if heavy else 0)
                _border(grid.cell(line, place), "lnB", 1.5 if heavy else 0.75, dark=heavy)
        for line, height in enumerate([*_heading_heights(table, size, widths), *_heights(table, shown, size, widths)]):
            grid.rows[line].height = height
        for cell in grid.iter_cells():  # an empty cell would be as tall as the usual text
            for paragraph in cell.text_frame.paragraphs:
                end = paragraph._p.find(qn("a:endParaRPr"))
                end = etree.SubElement(paragraph._p, qn("a:endParaRPr")) if end is None else end
                end.set("sz", str(size * 100))

    def _fill(self, cell):
        cell.fill.solid()
        if self.own:
            cell.fill.fore_color.theme_color = MSO_THEME_COLOR.ACCENT_1
        else:
            cell.fill.fore_color.rgb = RGBColor.from_string(self.style.color[1:])

    def _cell(self, cell, text, size, side, heading=False, bold=False):
        cell.margin_left = cell.margin_right = Pt(size * 0.6)
        cell.margin_top = cell.margin_bottom = Pt(size * 0.25)
        cell.vertical_anchor = MSO_ANCHOR.BOTTOM if heading else MSO_ANCHOR.TOP
        paragraph = cell.text_frame.paragraphs[0]
        paragraph.alignment = side
        if not text:
            return
        run = paragraph.add_run()
        run.text = text
        run.font.size, run.font.bold = Pt(size), heading or bold
        if heading:
            run.font.color.rgb = self.on_color

    # --- Charts -------------------------------------------------------------------

    def chart(self, chart: Chart):
        made = self.slide(chart.title or self.report.title)
        below = self.notes(made, chart.note)
        left, top, width, height = self.area
        kind, data = _chart_data(chart)
        frame = made.shapes.add_chart(kind, left, top, width, height - below, data)
        _describe(frame, chart.description)
        drawn = frame.chart
        _keep_text(drawn)
        self._look(chart, drawn)
        for number in drawn._chartSpace.iter(qn("c:axId"), qn("c:crossAx")):  # the library makes some negative
            number.set("val", number.get("val").lstrip("-"))

    def _look(self, chart: Chart, drawn):
        drawn.has_title = False
        drawn.font.size = Pt(12)
        several = len(chart.series) > 1 or chart.kind == "pie"
        drawn.has_legend = several
        stacked = chart.stacked and len(chart.series) > 1
        if several:
            drawn.legend.position = XL_LEGEND_POSITION.RIGHT if chart.kind == "pie" else XL_LEGEND_POSITION.TOP
            drawn.legend.include_in_layout = False
        plot, code = drawn.plots[0], number_format(chart.y_format) or "General"
        plot.vary_by_categories = chart.kind == "pie"
        if chart.kind in ("column", "bar"):
            plot.gap_width, plot.overlap = 40, 100 if stacked else 0
        few = chart.kind in ("column", "bar") and len(chart.series) == 1 and len(chart.groups) <= 12
        if few or chart.kind == "pie":
            plot.has_data_labels = True
            labels = plot.data_labels
            labels.number_format, labels.number_format_is_linked = "0%" if chart.kind == "pie" else code, False
            labels.show_value, labels.show_percentage = chart.kind != "pie", chart.kind == "pie"
            labels.position = XL_LABEL_POSITION.OUTSIDE_END
        self._paint(chart, drawn)
        if chart.kind == "pie":
            return
        along, up = drawn.category_axis, drawn.value_axis
        for axis, name in ((along, chart.x_name), (up, chart.y_name)):
            axis.has_title = True
            axis.axis_title.text_frame.text = name
            axis.axis_title.text_frame.paragraphs[0].runs[0].font.bold = False
            axis.axis_title.text_frame.paragraphs[0].runs[0].font.size = Pt(12)
        along.has_major_gridlines = False
        along.tick_label_position = XL_TICK_LABEL_POSITION.LOW
        up.has_major_gridlines = True
        up.major_gridlines.format.line.color.rgb = RGBColor.from_string(LINE)
        up.format.line.fill.background()
        up.tick_labels.number_format, up.tick_labels.number_format_is_linked = code, False
        if chart.over_time:
            along.tick_labels.number_format = "mmm yyyy" if _long(chart) else "d mmm yyyy"
            along.tick_labels.number_format_is_linked = False
            monthly = all(day.day == 1 for day in chart.groups)
            unit = etree.Element(qn("c:baseTimeUnit"), val="months" if monthly else "days")
            days = (chart.groups[-1] - chart.groups[0]).days
            every = (
                (max(1, math.ceil(days / 30.4 / 11)), "months")
                if _long(chart) or monthly
                else (max(1, days // 7), "days")
            )
            step = etree.Element(qn("c:majorUnit"), val=str(every[0]))
            for old in along._element.findall(qn("c:baseTimeUnit")):  # PowerPoint can't open a chart that has two
                along._element.remove(old)
            along._element.find(qn("c:lblOffset")).addnext(unit)
            unit.addnext(step)
            step.addnext(etree.Element(qn("c:majorTimeUnit"), val=every[1]))
        if chart.kind == "scatter":
            along.tick_labels.number_format = number_format(chart.x_format) or "General"
            along.tick_labels.number_format_is_linked = False
        if chart.kind in ("column", "bar"):  # a bar that doesn't start at zero misleads
            present = [value for one in chart.series for value in one.values if value is not None]
            if min(present) >= 0:
                up.minimum_scale = 0
            elif max(present) <= 0:
                up.maximum_scale = 0
        if chart.kind == "bar":  # the first group goes at the top, and the numbers stay at the bottom
            along.reverse_order = True
            up.tick_label_position = XL_TICK_LABEL_POSITION.HIGH

    def _paint(self, chart: Chart, drawn):
        """The report's own colors. With a template, PowerPoint picks the template's."""
        colors = chart.colors(self.style)
        for number, one in enumerate(drawn.plots[0].series):
            theme = MSO_THEME_COLOR.ACCENT_1 + number % 6 if number < 6 else None
            if chart.kind == "pie":
                for place in range(len(chart.groups)) if not self.own else ():
                    fill = one.points[place].format.fill
                    fill.solid()
                    fill.fore_color.rgb = RGBColor.from_string(colors[place][1:])
                continue
            fills = []
            if chart.kind in ("column", "bar"):
                fills.append(one.format.fill)
            else:
                if len(chart.groups) <= 40 or chart.kind == "scatter":
                    one.marker.style, one.marker.size = SHAPES[number], 7
                    fills += [one.marker.format.fill, one.marker.format.line.fill]
                if chart.kind == "line":
                    one.smooth = False
                    one.format.line.width = Pt(2.25)
                    fills.append(one.format.line.fill)
                else:
                    one.format.line.fill.background()
            for fill in fills:
                if self.own and theme is None:
                    continue  # a template has six colors, and PowerPoint makes shades of them for the rest
                fill.solid()
                if self.own:
                    fill.fore_color.theme_color = MSO_THEME_COLOR(theme)
                else:
                    fill.fore_color.rgb = RGBColor.from_string(colors[number][1:])


# --- Templates -------------------------------------------------------------------------


def _open(file):
    """A template without its sample slides."""
    try:
        data = Path(file).read_bytes()
        if Path(file).suffix.lower() == ".potx":
            data = _as_deck(data)
        deck = Presentation(io.BytesIO(data))
    except FileNotFoundError:
        raise DataError(f"There is no template at {file}.") from None
    except (ValueError, KeyError, zipfile.BadZipFile, etree.XMLSyntaxError) as error:
        raise DataError(
            f"{Path(file).name} isn't a PowerPoint file that can be read. It may have a password."
        ) from error
    slides = deck.slides._sldIdLst
    for slide in list(slides):
        deck.part.drop_rel(slide.rId)
        slides.remove(slide)
    # A list of sections would still name the slides that are gone, and PowerPoint would call the file damaged.
    for extra in deck.part._element.findall(f".//{qn('p:ext')}"):
        if any(etree.QName(inside).localname == "sectionLst" for inside in extra):
            extra.getparent().remove(extra)
    return deck


def _as_deck(data: bytes) -> bytes:
    """A .potx file is the same as a .pptx file, apart from one line that says what it is."""
    made = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(made, "w", zipfile.ZIP_DEFLATED) as new:
        for item in old.infolist():
            content = old.read(item)
            if item.filename == "[Content_Types].xml":
                content = content.replace(b"presentationml.template.main+xml", b"presentationml.presentation.main+xml")
            new.writestr(item, content)
    return made.getvalue()


def _usual(style: Style):
    """A plain widescreen deck in the style's font and color."""
    deck = Presentation()
    old, deck.slide_width, deck.slide_height = deck.slide_width, Pt(960), Pt(540)
    deck.part._element.find(qn("p:sldSz")).attrib.pop("type", None)  # it said that slides are 4 by 3
    across, down = deck.slide_width / old, Pt(540) / 6858000
    master = deck.slide_master
    for shape in [*master.shapes, *(shape for layout in master.slide_layouts for shape in layout.shapes)]:
        if shape._element.find(f".//{qn('a:xfrm')}") is not None:
            box = (shape.left * across, shape.top * down, shape.width * across, shape.height * down)
            shape.left, shape.top, shape.width, shape.height = map(int, box)
    for shape in master.placeholders:
        if shape.placeholder_format.type == PP_PLACEHOLDER.TITLE:
            shape.left, shape.top, shape.width, shape.height = Pt(48), Pt(24), Pt(864), Pt(60)
        elif shape.placeholder_format.type == PP_PLACEHOLDER.BODY:
            shape.left, shape.top, shape.width, shape.height = Pt(48), Pt(98), Pt(864), Pt(392)
    looks = master._element.find(qn("p:txStyles"))
    title = looks.find(f"{qn('p:titleStyle')}/{qn('a:lvl1pPr')}")
    title.set("algn", "l")
    title.find(qn("a:defRPr")).set("sz", "2800")
    title.find(qn("a:defRPr")).set("b", "1")
    first = next(layout for layout in master.slide_layouts if layout._element.get("type") == "title")
    for shape in first.placeholders:
        if shape.placeholder_format.type == PP_PLACEHOLDER.CENTER_TITLE:
            shape.left, shape.top, shape.width, shape.height = Pt(48), Pt(170), Pt(864), Pt(110)
        elif shape.placeholder_format.type == PP_PLACEHOLDER.SUBTITLE:
            shape.left, shape.top, shape.width, shape.height = Pt(48), Pt(288), Pt(864), Pt(80)
            for level in shape._element.iter(qn("a:lvl1pPr")):
                level.set("algn", "l")
    for shape in (*master.placeholders, *first.placeholders):  # so that text lines up with tables
        if shape.placeholder_format.type not in SMALL:
            shape._element.find(f".//{qn('a:bodyPr')}").set("lIns", "0")
    _change_theme(master, style)
    return deck


def _theme(master):
    return master.part.part_related_by(RELATIONSHIP_TYPE.THEME)


def _change_theme(master, style: Style):
    part = _theme(master)
    root = etree.fromstring(part.blob)
    for font in root.iterfind(f".//{qn('a:fontScheme')}/*/{qn('a:latin')}"):
        font.set("typeface", style.font)
    for name, color in (("accent1", style.color), ("dk1", INK), ("tx2", INK)):
        found = root.find(f".//{qn('a:clrScheme')}/{qn(f'a:{name}')}")
        if found is not None:
            for inside in list(found):
                found.remove(inside)
            etree.SubElement(found, qn("a:srgbClr")).set("val", color[1:])
    part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _theme_color(layout, name: str) -> str:
    root = etree.fromstring(_theme(layout.slide_master).blob)
    found = root.find(f".//{qn('a:clrScheme')}/{qn(f'a:{name}')}")
    inside = found[0] if found is not None and len(found) else None
    value = inside.get("lastClr") or inside.get("val") if inside is not None else None
    return f"#{value}" if value and len(value) == 6 else "#1f3440"


def _kinds(layout) -> list:
    return [holder.placeholder_format.type for holder in layout.placeholders]


def _for_titles(layout) -> int | None:
    """How well a layout suits a title slide. Smaller is better, and None is not at all."""
    kinds = _kinds(layout)
    if not set(kinds) & set(TITLES):
        return None
    if layout._element.get("type") == "title":
        return 0
    if PP_PLACEHOLDER.CENTER_TITLE in kinds:
        return 1
    return 2 if PP_PLACEHOLDER.SUBTITLE in kinds else 10 + len(kinds)


def _for_content(layout) -> int | None:
    kinds = _kinds(layout)
    if PP_PLACEHOLDER.TITLE not in kinds:
        return None
    if layout._element.get("type") == "titleOnly":
        return 0
    others = [kind for kind in kinds if kind not in (*TITLES, *SMALL)]
    # One place for content is as good, since it says where the table goes.
    return {0: 1, 1: 2 if others and others[0] in CONTENT else 5}.get(len(others), 5 + len(others))


def _pick(layouts, name: str, suits, setting: str):
    if name:
        if found := next((layout for layout in layouts if layout.name.strip().lower() == name.strip().lower()), None):
            if set(_kinds(found)) & set(TITLES):
                return found
            raise DataError(f"The layout {found.name!r} has no place for a title. Choose another {setting}.")
        raise DataError(f"The template has no layout called {name!r}. It has {', '.join(one.name for one in layouts)}.")
    ranked = [(rank, place) for place, layout in enumerate(layouts) if (rank := suits(layout)) is not None]
    if not ranked:
        raise DataError(
            f"No layout in the template has a place for a title. Set {setting} to the name of one that has."
        )
    return layouts[min(ranked)[1]]


def _box(shape) -> tuple[int, int, int, int]:
    return shape.left or 0, shape.top or 0, shape.width or 0, shape.height or 0


def _area(deck, layout, layouts) -> tuple[int, int, int, int]:
    """Where a table or chart goes: left, top, width and height."""
    wide, tall = deck.slide_width, deck.slide_height
    title = next(_box(holder) for holder in layout.placeholders if holder.placeholder_format.type in TITLES)
    same = [
        one for one in layouts if one.slide_master is layout.slide_master or one.slide_master == layout.slide_master
    ]
    choices = [layout, *(one for one in same if one._element.get("type") == "obj")]
    for one in choices:  # the template's own place for content, if it's big enough and below the title
        for holder in one.placeholders:
            if holder.placeholder_format.type in (PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.BODY):
                box = _box(holder)
                if box[2] > wide * 0.6 and box[3] > tall * 0.4 and box[1] >= title[1]:
                    return box
    bottom = min(
        [
            _box(holder)[1]
            for holder in layout.placeholders
            if holder.placeholder_format.type in SMALL and _box(holder)[1] > tall / 2
        ],
        default=int(tall * 0.94),
    )
    top = title[1] + title[3] + Pt(6)
    if bottom - top < tall * 0.35 or title[2] < wide * 0.5:  # an unusual layout
        return int(wide * 0.06), int(tall * 0.24), int(wide * 0.88), int(tall * 0.66)
    return title[0], top, title[2], bottom - top - Pt(6)


# --- Fitting tables ----------------------------------------------------------------------

_NARROW, _WIDE = set("ijltfrI.,:;'|!()[]- "), set("mwMWGOQ%@")


def _length(text: str, size: float, bold: bool = False) -> float:
    """Roughly how long a line of text is, in points. A little too long is better than too short."""
    parts = sum(0.33 if one in _NARROW else 0.92 if one in _WIDE else 0.7 if one.isupper() else 0.57 for one in text)
    return parts * size * (1.08 if bold else 1)


def _lines(text: str, size: float, width: int, bold: bool = False) -> int:
    """How many lines a text takes, broken between words."""
    room, count, used = width / 12700, 1, 0.0
    space = _length(" ", size, bold)
    for word in text.split(" "):
        long = _length(word, size, bold)
        if used and used + space + long > room:
            count, used = count + 1, 0.0
        if long > room:  # broken inside the word
            count += int(long // room)
            long %= room
        used += long + (space if used else 0)
    return count


def _split(text: str, size: float, width: int, most: int) -> list[str]:
    """Pieces of a paragraph that each fit on a slide."""
    pieces, words = [], []
    for word in text.split(" "):
        if words and _lines(" ".join([*words, word]), size, width) > most:
            pieces.append(" ".join(words))
            words = []
        words.append(word)
    return [*pieces, " ".join(words)]


def _fit(table: Table, width: int) -> tuple[int, list[int]]:
    """The largest text that fits, and how wide each column is."""
    shown = [column.shown for column in table.columns]
    for size in SIZES:
        wants, needs = [], []
        for place, column in enumerate(table.columns):
            heading = [cells for line in table.headings() for cells in line if cells[1] == place and cells[2] == 1]
            words = [word for text, *_ in heading for word in text.split()]
            texts = shown[place] or [""]
            pad = size * 1.3 + 2
            least = max((_length(word, size, True) for word in words), default=0)
            full = max(_length(text, size, True) for text in texts)
            # Numbers are never broken. Text may be, between words.
            tight = (
                full if column.numeric else max(_length(word, size, True) for text in texts for word in text.split(" "))
            )
            needs.append(max(least, tight) + pad)
            wants.append(max(least, min(full, 260 if not column.numeric else full)) + pad)
        room = width / 12700
        if sum(wants) <= room:
            # A small table isn't stretched all the way, because numbers far apart are hard to follow.
            stretch = min(room / sum(wants), 1.6)
            return size, [int(want * stretch * 12700) for want in wants]
        if sum(needs) <= room:
            share = (room - sum(needs)) / (sum(wants) - sum(needs))
            return size, [int((need + (want - need) * share) * 12700) for need, want in zip(needs, wants, strict=True)]
    raise DataError(
        f"The table {table.title or 'without a title'!r} has {len(table.columns)} columns, which is too wide for a "
        "slide. Show fewer columns, or save it as Excel."
    )


def _heading_heights(table: Table, size, widths) -> list[int]:
    found = [1] * table.depth
    for line, cells in enumerate(table.headings()):
        for text, place, wide, tall in cells:
            if tall == 1:
                room = sum(widths[place : place + wide]) - Pt(size * 1.3)
                found[line] = max(found[line], _lines(text, size, room, True))
    return [Pt(count * size * 1.2 + size * 0.5 + 1) for count in found]


def _heights(table: Table, shown, size, widths) -> list[int]:
    found = []
    for row, kind in enumerate(table.kinds):
        counts = [
            _lines(shown[place][row], size, widths[place] - Pt(size * 1.3), kind != "data")
            for place in range(len(table.columns))
            if kind == "data" or place >= table.groups  # the name of a total covers empty cells
        ]
        found.append(Pt(max(counts, default=1) * size * 1.2 + size * 0.5 + 1))
    return found


def _pages(table: Table, size, widths, room: int) -> list[range]:
    """The rows on each slide."""
    if not table.kinds:
        return [range(0)]
    room -= sum(_heading_heights(table, size, widths))
    heights = _heights(table, [column.shown for column in table.columns], size, widths)
    pages, start, used = [], 0, 0
    for row, height in enumerate(heights):
        if row > start and used + height > room:
            end = row
            # A total needs at least one of its rows above it.
            while end - 1 > start and table.kinds[end] != "data":
                end -= 1
            pages.append(range(start, end))
            start, used = end, sum(heights[end:row])
        used += height
    return [*pages, range(start, len(heights))]


def _part(table: Table, rows: range) -> Table:
    columns = [
        Column(one.headings, [one.values[row] for row in rows], one.format, one.names_row) for one in table.columns
    ]
    return Table(columns, [table.kinds[row] for row in rows], table.title, table.groups)


def _border(cell, side: str, width: float, dark: bool = False):
    holder = cell._tc.get_or_add_tcPr()
    for old in holder.findall(qn(f"a:{side}")):
        holder.remove(old)
    if not width:
        return
    line = etree.Element(qn(f"a:{side}"), w=str(int(width * 12700)))
    fill = etree.SubElement(line, qn("a:solidFill"))
    if dark:
        etree.SubElement(fill, qn("a:schemeClr")).set("val", "tx1")
    else:
        etree.SubElement(fill, qn("a:srgbClr")).set("val", LINE)
    # The order matters to PowerPoint: borders come first, and top comes before bottom.
    place = sum(1 for one in holder if etree.QName(one).localname in ("lnL", "lnR", "lnT"))
    holder.insert(0 if side == "lnT" else place, line)


def _describe(shape, text: str):
    """What someone hears who can't see it."""
    shape._element.xpath(".//p:cNvPr")[0].set("descr", text)


# --- Charts --------------------------------------------------------------------------------


def _chart_data(chart: Chart):
    if chart.kind == "scatter":
        data = XyChartData(number_format=number_format(chart.y_format) or "General")
        for one in chart.series:
            series = data.add_series(one.name)
            for x, y in zip(one.places, one.values, strict=True):
                series.add_data_point(x, y)
        return XL_CHART_TYPE.XY_SCATTER, data
    data = CategoryChartData(number_format=number_format(chart.y_format) or "General")
    data.categories = [one.date() if isinstance(one, datetime) else one for one in chart.groups]
    for one in chart.series:
        data.add_series(one.name, one.values)
    few, stacked = len(chart.groups) <= 40, chart.stacked and len(chart.series) > 1
    kinds = {
        "column": XL_CHART_TYPE.COLUMN_STACKED if stacked else XL_CHART_TYPE.COLUMN_CLUSTERED,
        "bar": XL_CHART_TYPE.BAR_STACKED if stacked else XL_CHART_TYPE.BAR_CLUSTERED,
        "line": XL_CHART_TYPE.LINE_MARKERS if few else XL_CHART_TYPE.LINE,
        "pie": XL_CHART_TYPE.PIE,
    }
    return kinds[chart.kind], data


def _keep_text(drawn):
    """Write the numbers behind a chart again, because the library turns text such as ``=1+1`` into a formula.

    The chart itself says which cell each value is in, so the new sheet is laid out the same way.
    """
    file = io.BytesIO()
    options = {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False, "strings_to_numbers": False}
    book = xlsxwriter.Workbook(file, options)
    sheet, days = book.add_worksheet("Sheet1"), book.add_format({"num_format": "yyyy-mm-dd"})
    for place in drawn._chartSpace.iter(qn("c:strRef"), qn("c:numRef")):
        first = place.find(qn("c:f")).text.partition("!")[2].partition(":")[0]
        row, column = xlsxwriter.utility.xl_cell_to_rowcol(first)
        text = place.tag == qn("c:strRef")
        cache = place.find(qn("c:strCache" if text else "c:numCache"))
        dates = place.getparent().tag == qn("c:cat")
        for point in cache.iter(qn("c:pt")):
            where, value = (row + int(point.get("idx")), column), point.find(qn("c:v")).text or ""
            if text:
                sheet.write_string(*where, value)
            else:
                sheet.write_number(*where, float(value), days if dates else None)
    book.close()
    drawn.part.chart_workbook.update_from_xlsx_blob(file.getvalue())
