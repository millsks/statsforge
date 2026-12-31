"""Reports as Excel workbooks, with real numbers and dates that people can keep working with."""

import io
import math
import re
from datetime import date, datetime, time, timedelta

import xlsxwriter

from . import records
from .database import DataError
from .formats import ValueFormat, _parse
from .report import Column, Table, _text
from .report_chart import INK, Chart, picture

MOST_ROWS, MOST_COLUMNS, LONGEST = 1_048_576, 16_384, 32_767
EXACT = 10**15  # Excel keeps 15 digits, so longer whole numbers such as account numbers go in as text
_MARKS = {"": "/", "B": " ", "C": ":", "D": "-", "N": "", "P": ".", "S": "/"}


def number_format(name) -> str | None:
    """Excel's code for a SAS format, or None if Excel has no equal."""
    if name is None or isinstance(name, ValueFormat):
        return None
    kind, width, decimals = _parse(name)
    after = "." + "0" * decimals if decimals else ""
    if kind in ("", "F"):
        return f"0{after}"
    if kind in ("COMMA", "COMMAX"):
        return f"#,##0{after}"
    if kind in ("DOLLAR", "DOLLARX"):
        return f'"$"#,##0{after};-"$"#,##0{after}'
    if kind == "NEGPAREN":
        return f"#,##0{after}_);(#,##0{after})"
    if kind == "PERCENT":
        return f"0{after}%_);(0{after}%)"
    if kind == "PERCENTN":
        return f"0{after}%"
    if kind == "Z" and not decimals:
        return "0" * (width or 1)
    if kind == "PVALUE":
        least = f"0.{'0' * ((decimals or 4) - 1)}1"
        return f'[<{least}]"<{least[1:]}";0.{"0" * (decimals or 4)}'
    if kind == "BEST":
        return "General"
    known = {
        ("DATE", 7): "ddmmmyy",
        ("DATE", 9): "ddmmmyyyy",
        ("DATE", 11): "dd-mmm-yyyy",
        ("DTDATE", 9): "ddmmmyyyy",
        ("MONYY", 5): "mmmyy",
        ("MONYY", 7): "mmmyyyy",
        ("YEAR", 4): "yyyy",
        ("WORDDATE", 18): "mmmm d, yyyy",
        ("WORDDATE", 12): "mmm d, yyyy",
        ("WORDDATX", 18): "d mmmm yyyy",
        ("WEEKDATE", 29): "dddd, mmmm d, yyyy",
        ("E8601DA", 10): "yyyy-mm-dd",
        ("DATETIME", 16): "ddmmmyy:hh:mm:ss",
        ("DATETIME", 18): "ddmmmyy:hh:mm:ss",
        ("DATETIME", 19): "ddmmmyyyy:hh:mm:ss",
        ("DATETIME", 20): "ddmmmyyyy:hh:mm:ss",
        ("E8601DT", 19): 'yyyy-mm-dd"T"hh:mm:ss',
        ("TIME", 8): "[h]:mm:ss",
        ("TOD", 8): "hh:mm:ss",
    }
    usual = {"DATE": 7, "DTDATE": 7, "MONYY": 5, "YEAR": 4, "WORDDATE": 18, "WORDDATX": 18, "WEEKDATE": 29}
    usual |= {"E8601DA": 10, "DATETIME": 16, "E8601DT": 19, "TIME": 8, "TOD": 8}
    if not decimals and (found := known.get((kind, width or usual.get(kind)))):
        return found
    if found := re.fullmatch(r"(MMDDYY|DDMMYY|YYMMDD)([BCDNPS]?)", kind):
        mark = "-" if kind == "YYMMDD" else _MARKS[found[2]]
        size = (width or 8) - 2 * len(mark)
        if size in (4, 6, 8) and not (size == 4 and not found[2]):
            year = "yyyy" if size == 8 else "yy"
            parts = {"MMDDYY": ("mm", "dd", year), "DDMMYY": ("dd", "mm", year), "YYMMDD": (year, "mm", "dd")}
            return f'"{mark}"'.join(parts[found[1]]) if mark else "".join(parts[found[1]])
    return None


class _Book:
    def __init__(self, report, file):
        self.report, self.style = report, report.style
        # Without these, text such as "=1+1" would become a formula, and an address would become a link.
        options = {"strings_to_formulas": False, "strings_to_urls": False, "strings_to_numbers": False}
        self.book = xlsxwriter.Workbook(file, options)
        self.book.set_properties({"title": report.title, "subject": report.subtitle, "comments": records.words()})
        self._looks, self._names = {}, set()
        self.charts: list[tuple[Chart, int]] = []  # with the row on the last sheet where its numbers start

    def look(self, **options):
        key = tuple(sorted(options.items()))
        if key not in self._looks:
            self._looks[key] = self.book.add_format(
                {"font_name": self.style.font, "font_size": 10, "valign": "top"} | options
            )
        return self._looks[key]

    def name(self, wanted: str) -> str:
        """A name that Excel accepts, and that no other sheet has."""
        plain = re.sub(r"[\[\]:*?/\\\x00-\x1f]", " ", wanted).strip(" '")[:31].strip(" '") or "Report"
        plain = "History sheet" if plain.lower() == "history" else plain
        found, number = plain, 2
        while found.lower() in self._names:
            found, number = f"{plain[: 31 - len(str(number)) - 1]} {number}", number + 1
        self._names.add(found.lower())
        return found


def write(report, file):
    book = _Book(report, file)
    sheets: dict[str, list] = {}
    for name, part in report.parts:
        sheets.setdefault(name, []).append(part)
    try:
        charts = any(isinstance(part, Chart) and part.table() for _, part in report.parts)
        numbers = book.name("Chart data") if charts else ""
        for name, parts in sheets.items():
            _sheet(book, book.name(name or report.title), parts, numbers)
        if charts:
            _numbers_sheet(book, numbers)
    finally:
        book.book.close()


def _sheet(book: _Book, name: str, parts: list, numbers: str):
    report, style = book.report, book.style
    sheet = book.book.add_worksheet(name)
    sheet.hide_gridlines(2)
    row, widths = 0, {}
    if style.logo:
        sheet.set_row(0, 48)
        options = {"description": style.logo_text, "object_position": 1}
        size = _picture_size(style.logo)
        if size:
            options |= dict.fromkeys(("x_scale", "y_scale"), min(1, 56 / size[1], 240 / size[0]))
        sheet.insert_image(0, 0, style.logo, options)
        row = 1
    sheet.set_row(row, 24)  # said outright, so that charts below are placed right
    _text_cell(sheet, row, 0, report.title, book.look(bold=True, font_size=16))
    row += 1
    if report.subtitle:
        _text_cell(sheet, row, 0, report.subtitle, book.look(font_size=12, font_color="#48545b"))
        row += 1
    row += 1
    tables = [part for part in parts if isinstance(part, Table)]
    wide = max((len(table.columns) for table in tables), default=1)
    drawn = any(isinstance(part, Chart) for part in parts)
    for part in parts:
        if isinstance(part, Chart):
            row = _place_chart(book, sheet, part, row, numbers)
            continue
        if not isinstance(part, Table):
            _text_cell(sheet, row, 0, part.text, book.look())
            row += 2
            continue
        if part.title and part.title != report.title:
            _text_cell(sheet, row, 0, part.title, book.look(bold=True, font_size=12))
            row += 1
        first = row
        row = _table(book, sheet, part, row, widths)
        if len(tables) == 1 and not drawn:
            sheet.freeze_panes(first + part.depth, sum(column.names_row for column in part.columns))
            sheet.repeat_rows(first, first + part.depth - 1)
            if part.depth == 1 and "total" not in part.kinds and part.kinds:  # sorting would move a total
                sheet.autofilter(first, 0, row - 1, len(part.columns) - 1)
        row += 1
    for note in report.all_footnotes:
        _text_cell(sheet, row, 0, note, book.look(font_size=9, font_color="#48545b"))
        row += 1
    for place, width in widths.items():
        sheet.set_column(place, place, min(60, width + 2))
    if wide > 6:
        sheet.set_landscape()
    sheet.fit_to_pages(1, 0)
    sheet.set_footer("&L&F&RPage &P of &N")


def _place_chart(book, sheet, chart: Chart, row: int, numbers: str) -> int:
    if chart.title:
        sheet.set_row(row, 18)
        _text_cell(sheet, row, 0, chart.title, book.look(bold=True, font_size=12))
        row += 1
    if getattr(chart, "draw", None):
        return _place_picture(book, sheet, chart, row)
    start = book.charts[-1][1] + _size(book.charts[-1][0]) if book.charts else 2
    book.charts.append((chart, start))
    high = min(900, 26 * len(chart.groups) * (1 if chart.stacked else len(chart.series)) + 110)
    size = {"width": 720, "height": max(360, high) if chart.kind == "bar" else 360}
    drawn = _draw(book, chart, start + 2, numbers)
    drawn.set_size(size)
    sheet.insert_chart(row, 0, drawn, {"description": chart.description, "object_position": 2})
    row += size["height"] // 20 + 1
    if chart.note:
        _text_cell(sheet, row, 0, chart.note, book.look(font_size=9, font_color="#48545b"))
        row += 1
    return row + 1


def _code(kind, shown: str) -> str | None:
    """Excel's code for one cell. It has none for a narrow BEST, so that shows as many decimals as SAS would."""
    code = number_format(kind)
    if code == "General" and (_parse(kind)[1] or 12) < 12 and re.fullmatch(r"-?\d*\.\d+", shown):
        return "0." + "0" * len(shown.partition(".")[2])
    return code


def _place_picture(book, sheet, chart: Chart, row: int) -> int:
    """A chart that Excel doesn't have. Its numbers still go on the sheet for them."""
    if chart.table():
        start = book.charts[-1][1] + _size(book.charts[-1][0]) if book.charts else 2
        book.charts.append((chart, start))
    wide, tall = chart.size
    data = io.BytesIO(picture(chart, book.style, "png"))
    width = min(720, 90 * wide)
    scale = width / (wide * 96)
    options = {"image_data": data, "description": chart.description, "x_scale": scale, "y_scale": scale}
    sheet.insert_image(row, 0, "chart.png", options | {"object_position": 2})
    row += int(width * tall / wide) // 20 + 2
    if chart.note:
        _text_cell(sheet, row, 0, chart.note, book.look(font_size=9, font_color="#48545b"))
        row += 1
    return row + 1


def _size(chart: Chart) -> int:
    """How many rows the chart's numbers take on their sheet: a title, a heading, the rows and a gap."""
    return len(chart.table().kinds) + 3


def _numbers_sheet(book, name: str):
    sheet, widths = book.book.add_worksheet(name), {}
    sheet.hide_gridlines(2)
    _text_cell(
        sheet,
        0,
        0,
        "The charts are drawn from these numbers. Change one, and its chart changes, unless the chart is a picture.",
        book.look(),
    )
    for number, (chart, start) in enumerate(book.charts, start=1):
        _text_cell(sheet, start, 0, chart.title or f"Chart {number}", book.look(bold=True, font_size=12))
        _table(book, sheet, chart.table(), start + 1, widths)
    for place, width in widths.items():
        sheet.set_column(place, place, min(60, width + 2))


def _draw(book, chart: Chart, first: int, numbers: str):
    """One of Excel's own charts. ``first`` is the row where its numbers start."""
    options = {"type": chart.kind} | ({"subtype": "stacked"} if chart.stacked else {})
    made, colors = book.book.add_chart(options), chart.colors(book.style)
    font, last = {"name": book.style.font, "size": 9, "color": INK}, first + len(chart.groups) - 1
    code = number_format(chart.y_format) or "General"
    offset = 1 if chart.kind == "scatter" and len(chart.series) > 1 else 0
    for place, (one, color) in enumerate(zip(chart.series, colors, strict=False)):
        about: dict = {"name": one.name}
        if chart.kind == "scatter":
            last = first + len(one.values) - 1
            if not one.values:
                continue
            about["categories"] = [numbers, first, offset, last, offset]
            about["values"] = [numbers, first, offset + 1, last, offset + 1]
            about["marker"] = {"type": "circle", "size": 6, "fill": {"color": color}, "border": {"color": "white"}}
            first = last + 1
        else:
            about["categories"] = [numbers, first, 0, last, 0]
            about["values"] = [numbers, first, place + 1, last, place + 1]
            if chart.kind == "line":
                about["line"] = {"color": color, "width": 2}
                if len(chart.groups) <= 40:
                    fill = {"color": color}
                    about["marker"] = {"type": "circle", "size": 5, "fill": fill, "border": fill}
            elif chart.kind == "pie":
                about["points"] = [{"fill": {"color": each}, "border": {"color": "white"}} for each in colors]
                about["data_labels"] = {"percentage": True, "num_format": "0%", "font": font, "position": "outside_end"}
            else:
                about["fill"], about["border"] = {"color": color}, {"color": "white"}
                about["gap"], about["overlap"] = 40, 100 if chart.stacked else 0
                if len(chart.series) == 1 and len(chart.groups) <= 12:
                    about["data_labels"] = {"value": True, "num_format": code, "font": font}
        made.add_series(about)
    made.set_title({"none": True})
    made.set_chartarea({"border": {"none": True}})
    made.show_blanks_as("gap")
    several = len(chart.series) > 1 or chart.kind == "pie"
    made.set_legend(
        {"position": "right" if chart.kind == "pie" else "top", "font": font} if several else {"none": True}
    )
    if chart.kind != "pie":
        name_font = font | {"bold": False}
        along = {"name": chart.x_name, "name_font": name_font, "num_font": font, "label_position": "low"}
        up = {"name": chart.y_name, "name_font": name_font, "num_font": font, "num_format": code}
        up |= {
            "major_gridlines": {"visible": True, "line": {"color": "#d5d8d6", "width": 0.75}},
            "line": {"none": True},
        }
        if chart.kind in ("column", "bar"):  # a bar that doesn't start at zero misleads
            present = [value for one in chart.series for value in one.values if value is not None]
            up |= ({"min": 0} if min(present) >= 0 else {}) | (
                {"max": 0} if max(present) <= 0 and min(present) < 0 else {}
            )
        if chart.over_time:
            along |= {"date_axis": True, "num_format": "mmm yyyy" if _long(chart) else "d mmm yyyy"}
        if chart.kind == "scatter":
            along |= {"num_format": number_format(chart.x_format) or "General"}
        if chart.kind == "bar":  # the first group goes at the top, and the numbers stay at the bottom
            made.set_x_axis(up | {"label_position": "high"})
            made.set_y_axis(along | {"reverse": True})
        else:
            made.set_x_axis(along)
            made.set_y_axis(up)
    return made


def _long(chart: Chart) -> bool:
    return (chart.groups[-1] - chart.groups[0]).days > 120


def _table(book, sheet, table: Table, row: int, widths: dict) -> int:
    if row + table.depth + len(table.kinds) > MOST_ROWS or len(table.columns) > MOST_COLUMNS:
        raise DataError(f"An Excel sheet holds {MOST_ROWS:,} rows and {MOST_COLUMNS:,} columns. This table has more.")
    numbers = [column.numeric for column in table.columns]
    colors = {"bg_color": book.style.color, "font_color": book.style.on_color, "bold": True, "text_wrap": True}
    colors |= {"valign": "bottom", "border": 1, "border_color": "#d5d8d6"}
    for line, cells in enumerate(table.headings()):
        for text, place, wide, tall in cells:
            side = "center" if wide > 1 else "right" if numbers[place] else "left"
            look = book.look(**colors, align=side, **({"indent": 1} if side == "left" else {}))
            if wide > 1 or tall > 1:
                sheet.merge_range(row + line, place, row + line + tall - 1, place + wide - 1, "", look)
            _text_cell(sheet, row + line, place, text, look)
            if wide == 1:
                longest = max(map(len, text.split()), default=0)
                widths[place] = max(widths.get(place, 6), longest, min(len(text), 18))
    row += table.depth
    for place, column in enumerate(table.columns):
        shown = column.shown
        kinds = column.row_formats or [column.format] * len(column.values)
        codes = [_code(kind, text) for kind, text in zip(kinds, shown, strict=True)]
        before = None
        for line, (value, kind) in enumerate(zip(column.values, table.kinds, strict=True)):
            options = {"align": "right"} if numbers[place] else {"align": "left", "indent": 1}
            if kind != "data":
                options |= (
                    {"bold": True, "bg_color": "#f5f4f0"}
                    if kind == "subtotal"
                    else {"bold": True, "top": 2, "bottom": 1}
                )
            elif place < table.groups and before == [other.values[line] for other in table.columns[: place + 1]]:
                options["font_color"] = "#6b757b"  # repeated, so that people can sort and filter
            before = [other.values[line] for other in table.columns[: place + 1]] if kind == "data" else None
            _cell(book, sheet, row + line, place, value, shown[line], codes[line], options)
        # Long text doesn't make a column wider than the screen, and very long tables aren't all measured.
        longest = max((len(text) for text in (*shown[:2000], *shown[-5:])), default=0)
        widths[place] = max(widths.get(place, 6), min(longest, 60))
    return row + len(table.kinds)


def _cell(book, sheet, row, place, value, shown, code, options):
    """A number or a date stays one, as long as Excel can show it the same way."""
    if value is None or shown == "":
        sheet.write_blank(row, place, None, book.look(**options))
    elif isinstance(value, bool):
        _text_cell(sheet, row, place, shown, book.look(**options))
    elif isinstance(value, (int, float)):
        if not math.isfinite(value) or (code is None and shown != Column([], [value]).shown[0]) or _too_long(value):
            _text_cell(sheet, row, place, shown, book.look(**options))
        elif code and "y" in code or code and "h" in code:  # SAS's own number for a date
            _text_cell(sheet, row, place, shown, book.look(**options))
        else:
            sheet.write_number(row, place, value, book.look(num_format=code or "General", **options))
    elif isinstance(value, (date, datetime, time, timedelta)) and _fits(value):
        usual = {date: "yyyy-mm-dd", datetime: "yyyy-mm-dd hh:mm:ss", time: "hh:mm:ss", timedelta: "[h]:mm:ss"}
        # A format that Excel can't match, such as a quarter, goes in as text.
        if code is None and shown != _text(value):
            _text_cell(sheet, row, place, shown, book.look(**options))
        else:
            kind = next(kind for kind in (datetime, date, time, timedelta) if isinstance(value, kind))
            sheet.write_datetime(row, place, value, book.look(num_format=code or usual[kind], **options))
    else:
        _text_cell(sheet, row, place, shown, book.look(**options))


def _too_long(value) -> bool:
    return float(value).is_integer() and EXACT <= abs(value) < 10**19


def _fits(value) -> bool:
    """Excel counts days from 1900, and has February 29 in that year by mistake."""
    if isinstance(value, datetime):
        return value.tzinfo is None and value >= datetime(1900, 3, 1)
    if isinstance(value, date):
        return value >= date(1900, 3, 1)
    return not isinstance(value, timedelta) or value >= timedelta(0)


def _text_cell(sheet, row, place, text, look):
    if len(text) > LONGEST:
        raise DataError(f"A cell in Excel holds {LONGEST:,} characters, and one text has {len(text):,}.")
    sheet.write_string(row, place, text, look)


def _picture_size(file) -> tuple[int, int] | None:
    with open(file, "rb") as stream:
        data = stream.read()
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20]), int.from_bytes(data[20:24])
    place = 2
    while place + 9 < len(data) and data[place] == 0xFF:  # look through the parts of a JPEG for its size
        kind, length = data[place + 1], int.from_bytes(data[place + 2 : place + 4])
        if kind in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(data[place + 7 : place + 9]), int.from_bytes(data[place + 5 : place + 7])
        place += 2 + length
    return None
