"""Reports as PDF, for printing and for keeping. The page comes from the HTML report, with tags for screen readers."""

import base64
from dataclasses import replace
from html import escape
from pathlib import Path

from .database import DataError
from .report import Table, Text
from .report_chart import Chart
from .report_fit import fit
from .report_html import CSS, _table, figure, numbers

MOST_CELLS = 20_000  # about 60 pages. More takes minutes and gigabytes.
PAPER = {"letter": (612, 792), "a4": (595, 842)}  # points
MARGIN = 48
SIZES = (10, 9, 8, 7)  # of the text in a table, in points

PRINT = """
@page{{size:{paper};margin:48pt 48pt 54pt;
@bottom-left{{content:"{title}";font:8pt "{font}",Arial,sans-serif;color:#48545b;width:75%;text-align:left}}
@bottom-right{{content:"Page " counter(page) " of " counter(pages);font:8pt "{font}",Arial,sans-serif;color:#48545b}}}}
@page sideways{{size:{paper} landscape}}
.sf-report{{font-size:10pt;max-width:none;padding:0}}
.sf-report .sf-title{{font-size:20pt}}
.sf-report .sf-subtitle{{font-size:12pt}}
.sf-report .sf-heading,.sf-report caption{{font-size:13pt;break-after:avoid}}
.sf-report caption{{bookmark-level:2;bookmark-label:content(text)}}
.sf-report .sf-notes{{font-size:8.5pt}}
.sf-report table{{font-size:inherit}}
.sf-report th,.sf-report td{{padding:.25em .6em}}
.sf-report .sf-short{{white-space:normal}}
.sf-report .sf-chart{{break-inside:avoid;max-width:none}}
.sf-report .sf-appendix{{margin-top:22pt}}
.sf-report .sf-subtotal,.sf-report .sf-total{{break-before:avoid}}
.sf-sideways{{page:sideways}}
"""


def write(report, file):
    try:
        from weasyprint import HTML
    except OSError as error:  # its parts that aren't Python are missing
        raise DataError(
            "PDF needs Pango, which comes with WeasyPrint from conda-forge. Add it with: pixi add weasyprint"
        ) from error
    made = HTML(string=_page(report, {})).render(pdf_variant="pdf/ua-1")
    # Where a page starts in the middle of a group, say again which group it is. The rows stay where they are.
    tops: dict[str, set[int]] = {}
    for page in made.pages[1:]:
        found = [name.rpartition("-") for name in page.anchors if name.startswith("rows")]
        for name in {name for name, *_ in found}:
            tops.setdefault(name, set()).add(min(int(row) for which, _, row in found if which == name))
    if tops:
        made = HTML(string=_page(report, tops)).render(pdf_variant="pdf/ua-1")
    made.write_pdf(file, pdf_variant="pdf/ua-1")


def _page(report, tops: dict[str, set[int]]) -> str:
    style = report.style
    # The title goes in quotes in the style sheet, for the bottom of each page.
    title = "".join(f"\\{ord(one):x} " if one in '\\"<\r\n' else one for one in report.title)
    looks = CSS.format(font=style.font, color=style.color, on_color=style.on_color)
    looks += PRINT.format(font=style.font, paper=style.paper.lower(), title=title)
    made, charts = [], []
    if style.logo:
        kind = "png" if style.logo.lower().endswith(".png") else "jpeg"
        data = base64.b64encode(Path(style.logo).read_bytes()).decode()
        made.append(f'<img class="sf-logo" src="data:image/{kind};base64,{data}" alt="{escape(style.logo_text)}">')
    made.append(f'<h1 class="sf-title">{escape(report.title)}</h1>')
    if report.subtitle:
        made.append(f'<p class="sf-subtitle">{escape(report.subtitle)}</p>')
    cells = 0
    for number, (_, part) in enumerate(report.parts):
        if isinstance(part, Text):
            made.append(f'<p class="sf-text">{escape(part.text)}</p>')
            continue
        if isinstance(part, Chart):
            made += ['<div class="sf-chart">', *figure(part, style, 2), "</div>"]
            if found := numbers(part):
                charts.append(found)
            continue
        cells += len(part.columns) * len(part.kinds)
        if cells > MOST_CELLS:
            raise DataError(
                f"The tables have more than {MOST_CELLS:,} cells, which is too many for a PDF. Show a summary, and "
                "save all the rows as Excel."
            )
        name = f"rows{number}" if part.groups else ""
        made += _fitted(part, report.title, style.paper, name, tops.get(name, ()))
    made += [f'<p class="sf-notes">{escape(note)}</p>' for note in report.all_footnotes]
    if charts:  # for people who can't see them, and for people who want to know exactly
        made.append('<h2 class="sf-heading sf-appendix">Numbers in the charts</h2>')
        for table, title in charts:
            made += _fitted(replace(table, title=title.partition(": ")[2]), title, style.paper)
    return (
        f'<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<title>{escape(report.title)}</title>\n'
        f'<style>{looks}</style>\n</head>\n<body style="margin:0">\n<div class="sf-report">\n{"\n".join(made)}\n'
        "</div>\n</body>\n</html>\n"
    )


def _fitted(table: Table, title: str, paper: str, name: str = "", tops=()) -> list[str]:
    """The table with text that's small enough for the page, which is turned sideways if that helps."""
    short, long = PAPER[paper.lower()]
    for sideways, side, sizes in (("", short, SIZES[:2]), (" sf-sideways", long, SIZES)):
        if found := fit(table, (side - 2 * MARGIN) * 12700, sizes):
            start = f'<div class="sf-fitted{sideways}" style="font-size:{found[0]}pt">'
            return [start, *_table(table, None, title, name, tops), "</div>"]
    raise DataError(
        f"The table {table.title or 'without a title'!r} has {len(table.columns)} columns, which is too wide for a "
        "page. Show fewer columns, or save it as Excel."
    )
