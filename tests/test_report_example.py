"""The example report runs, and its numbers are right."""

import re
import runpy
from pathlib import Path

import openpyxl
import pytest
from docx import Document
from pptx import Presentation
from pypdf import PdfReader

ROOT = Path(__file__).parents[1]


@pytest.fixture(autouse=True)
def no_team(monkeypatch):
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER", raising=False)


def test_the_example_report(tmp_path):
    example = runpy.run_path(str(ROOT / "examples" / "reports" / "customer_report.py"))
    data = example["make_data"]()
    report = example["make_report"](data)
    book = openpyxl.load_workbook(report.save(tmp_path / "report.xlsx"))
    assert book.sheetnames == ["By region", "By credit score", "By month", "Chart data"]
    last = [[cell.value for cell in row] for row in book["By region"].iter_rows() if row[0].value == "Total"][0]
    assert last[2:] == pytest.approx([data["amount"].sum(), data["amount"].mean(), (data["amount"] > 850).sum()])
    bands = [cell.value for cell in book["By credit score"]["A"]]
    assert [name for name in bands if name in {"Refused", "Unknown", "Below 600", "600 to 719", "720 and above"}] == [
        *["Refused", "Unknown", "Below 600", "600 to 719", "720 and above"]
    ]
    assert "Below 600" in PdfReader(report.save(tmp_path / "report.pdf")).pages[0].extract_text()
    assert [len(table.rows) for table in Document(report.save(tmp_path / "report.docx")).tables] == [14, 8, 13]
    slides = Presentation(report.save(tmp_path / "report.pptx")).slides
    assert [slide.shapes.title.text_frame.text for slide in slides][-1] == "By month"
    assert "Southern" in report.save(tmp_path / "report.html").read_text(encoding="utf-8")


def test_the_guides_code_runs(tmp_path, monkeypatch):
    data = runpy.run_path(str(ROOT / "examples" / "reports" / "customer_report.py"))["make_data"]()
    data["flagged"], data["opened"] = 0, data["posted"]
    monkeypatch.chdir(tmp_path)
    (tmp_path / "our-logo.png").write_bytes((ROOT / "images/png/statsforge-mark.png").read_bytes())
    monkeypatch.setenv("STATSFORGE_TEAM_FOLDER", str(tmp_path / "team"))
    names = {"table": data}
    code = re.findall(r"```python\n(.*?)```", (ROOT / "docs/guides/reports.md").read_text(encoding="utf-8"), re.S)
    assert len(code) == 7
    deck = Presentation()
    for layout, name in zip(
        deck.slide_layouts, ("Cover", "Content", "Section", "Two", "Both", "Title Only"), strict=False
    ):
        layout.name = name
    deck.save(tmp_path / "our-template.pptx")
    for block in code:
        exec(block, names)  # noqa: S102
    assert {"activity.xlsx", "activity.html", "activity.pdf", "activity.pptx"} <= {
        file.name for file in tmp_path.iterdir()
    }
