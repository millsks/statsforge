"""Reports as HTML: one file that needs nothing else, and works with a screen reader."""

import base64
from dataclasses import replace
from html import escape
from pathlib import Path

from . import records
from .report import Table
from .report_chart import MOST_LISTED, Chart, picture

CSS = """
.sf-report{{color:#1c2830;background:#fff;font:15px/1.45 "{font}",Arial,sans-serif;padding:24px}}
.sf-report{{max-width:1200px;margin:auto}}
.sf-report .sf-logo{{max-height:56px;max-width:240px;margin-bottom:12px}}
.sf-report .sf-title+.sf-subtitle{{margin-top:-10px}}
.sf-report .sf-title{{font-size:26px;line-height:1.2;margin:0 0 14px;font-weight:700;color:inherit}}
.sf-report .sf-subtitle{{font-size:17px;margin:0 0 18px;color:#48545b}}
.sf-report .sf-text{{max-width:75ch;margin:0 0 16px}}
.sf-report .sf-scroll{{overflow-x:auto;margin:0 0 26px}}
.sf-report table{{border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums;margin:0;border:0}}
.sf-report caption{{text-align:left;font-weight:700;font-size:18px;padding:0 0 8px;color:inherit;caption-side:top}}
.sf-report th,.sf-report td{{padding:6px 12px;text-align:left;vertical-align:top;border:0}}
.sf-report th,.sf-report td{{border-bottom:1px solid #d5d8d6;background:#fff}}
.sf-report th,.sf-report td{{color:#1c2830;white-space:normal;max-width:none}}
.sf-report thead th{{background:{color};color:{on_color};border-bottom:1px solid {on_color};vertical-align:bottom}}
.sf-report thead th.sf-wide{{text-align:center}}
.sf-report .sf-number{{text-align:right;white-space:nowrap}}
.sf-report tbody th{{font-weight:400}}
.sf-report .sf-short{{white-space:nowrap}}
.sf-report .sf-subtotal>*{{font-weight:700;background:#f5f4f0}}
.sf-report .sf-total>*{{font-weight:700;border-top:2px solid {color};border-bottom:2px solid {color}}}
.sf-report .sf-heading{{font-size:18px;line-height:1.3;margin:0 0 6px;font-weight:700;color:inherit}}
.sf-report .sf-chart{{margin:0 0 26px;max-width:800px}}
.sf-report .sf-chart img{{display:block;width:100%;height:auto;background:#fff}}
.sf-report summary{{cursor:pointer;font-size:14px;margin:4px 0 8px}}
.sf-report .sf-notes{{font-size:13px;color:#48545b;margin:0 0 4px}}
@media print{{
.sf-report{{padding:0}}
.sf-report .sf-scroll{{overflow:visible}}
.sf-report thead{{display:table-header-group}}
.sf-report tr{{break-inside:avoid}}
.sf-report *{{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
}}
"""


def page(report) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        f"<title>{escape(report.title)}</title>\n{records.html()}</head>\n"
        f'<body style="margin:0;background:#fff">\n<main>\n{_body(report, None, 1)}</main>\n</body>\n</html>\n'
    )


def notebook(report, rows: int) -> str:
    return _body(report, rows, 2)


def _body(report, most: int | None, level: int) -> str:
    style = report.style
    made = [f"<style>{CSS.format(font=style.font, color=style.color, on_color=style.on_color)}</style>"]
    made.append('<div class="sf-report">')
    if style.logo:
        kind = "png" if style.logo.lower().endswith(".png") else "jpeg"
        data = base64.b64encode(Path(style.logo).read_bytes()).decode()
        made.append(f'<img class="sf-logo" src="data:image/{kind};base64,{data}" alt="{escape(style.logo_text)}">')
    made.append(f'<h{level} class="sf-title">{escape(report.title)}</h{level}>')
    if report.subtitle:
        made.append(f'<p class="sf-subtitle">{escape(report.subtitle)}</p>')
    for _, part in report.parts:
        if isinstance(part, Table):
            made += _table(part, most, report.title)
        elif isinstance(part, Chart):
            made += _chart(part, style, most, level + 1)
        else:
            made.append(f'<p class="sf-text">{escape(part.text)}</p>')
    made += [f'<p class="sf-notes">{escape(note)}</p>' for note in report.all_footnotes]
    return "\n".join([*made, "</div>\n"])


def figure(chart: Chart, style, level: int) -> list[str]:
    """The heading, picture and note of a chart."""
    drawn = base64.b64encode(picture(chart, style)).decode()
    made = []
    if chart.title:
        made.append(f'<h{level} class="sf-heading">{escape(chart.title)}</h{level}>')
    made.append(f'<img src="data:image/svg+xml;base64,{drawn}" alt="{escape(chart.description)}">')
    if chart.note:
        made.append(f'<p class="sf-notes">{escape(chart.note)}</p>')
    return made


def numbers(chart: Chart) -> tuple[Table, str] | None:
    """The numbers in a chart as a table, and a name for it. None if there are too many to read."""
    table = chart.table()
    if table is None:
        return None
    if chart.kind == "scatter" and len(table.kinds) > MOST_LISTED:
        return None
    return replace(table, title=""), f"Numbers in the chart{f': {chart.title}' if chart.title else ''}"


def _chart(chart: Chart, style, most: int | None, level: int) -> list[str]:
    made = ['<div class="sf-chart">', *figure(chart, style, level)]
    if found := numbers(chart):
        made += ["<details><summary>Show the numbers</summary>", *_table(found[0], most, found[1]), "</details>"]
    return [*made, "</div>"]


def _table(table: Table, most: int | None, title: str, name: str = "", tops=()) -> list[str]:
    """``name`` is for finding the rows later, and ``tops`` are the rows that say again which group they're in."""
    rows = len(table.kinds) if most is None else min(most, len(table.kinds))
    named = f"<caption>{escape(table.title)}</caption>" if table.title else ""
    region = f' role="region" tabindex="0" aria-label="{escape(table.title or title)}"'
    made = [f'<div class="sf-scroll"{region}><table>{named}', "<thead>"]
    numbers = [column.numeric for column in table.columns]
    for line in table.headings():
        cells = []
        for text, place, wide, tall in line:
            spans = (f' colspan="{wide}"' if wide > 1 else "") + (f' rowspan="{tall}"' if tall > 1 else "")
            look = "sf-wide" if wide > 1 else "sf-number" if numbers[place] else ""
            scope = "colgroup" if wide > 1 else "col"
            cells.append(f'<th scope="{scope}"{spans}{_class(look)}>{escape(text)}</th>')
        made.append(f"<tr>{''.join(cells)}</tr>")
    made.append("</thead><tbody>")
    shown = [column.shown for column in table.columns]
    runs = [_runs(table, shown, place) for place in range(table.groups)]
    for place, run in enumerate(runs):
        for row in sorted(tops):
            if not run[row]:
                start = next(before for before in range(row, -1, -1) if run[before])
                run[row], run[start] = start + run[start] - row, row - start
                shown[place][row] = shown[place][start]
    for row in range(rows):
        cells, place = [], 0
        while place < len(table.columns):
            column, text = table.columns[place], escape(shown[place][row])
            if place < table.groups:
                height = runs[place][row]
                if height:
                    height = min(height, rows - row)
                    # The name of a total covers the empty cells after it.
                    wide = _empty_after(table, shown, place, row)
                    spans = (f' rowspan="{height}"' if height > 1 else "") + (f' colspan="{wide}"' if wide > 1 else "")
                    cells.append(f'<th scope="{"rowgroup" if height > 1 else "row"}"{spans}{_short(text)}>{text}</th>')
                    place += wide
                    continue
            elif column.names_row:
                cells.append(f'<th scope="row"{_short(text)}>{text}</th>')
            else:
                cells.append(f"<td{_class('sf-number' if numbers[place] else '')}>{text}</td>")
            place += 1
        kind = table.kinds[row]
        found = f' id="{name}-{row}"' if name else ""
        made.append(f"<tr{found}{_class('' if kind == 'data' else f'sf-{kind}')}>{''.join(cells)}</tr>")
    if not table.kinds:
        made.append(f'<tr><td colspan="{len(table.columns)}">No rows</td></tr>')
    made.append("</tbody></table>")
    if rows < len(table.kinds):
        made.append(
            f'<p class="sf-notes">The first {rows} of {len(table.kinds):,} rows. A saved report has them all.</p>'
        )
    return [*made, "</div>"]


def _short(text: str) -> str:
    return _class("sf-short" if len(text) <= 40 else "")


def _class(name: str) -> str:
    return f' class="{name}"' if name else ""


def _runs(table, shown, place) -> list[int]:
    """How many rows each cell covers. 0 is covered by the one above."""
    found, start = [1] * len(table.kinds), 0
    for row in range(1, len(found)):
        same = table.kinds[row] == table.kinds[row - 1] == "data" and all(
            shown[before][row] == shown[before][row - 1] for before in range(place + 1)
        )
        # The line with a group's total belongs to the groups around it.
        inside = table.kinds[row] == "subtotal" and place < _names_at(table, shown, row)
        if same or inside:
            found[row] = 0
            found[start] += 1
        else:
            start = row
    return found


def _names_at(table, shown, row) -> int:
    """The column that holds the name of a total."""
    names = [place for place in range(table.groups + 1) if shown[place][row]]
    return names[-1] if names else 0


def _empty_after(table, shown, place, row) -> int:
    if table.kinds[row] == "data" or place != _names_at(table, shown, row):
        return 1
    return table.groups + 1 - place
