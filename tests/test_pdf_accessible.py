"""PDF reports follow the standard for accessible PDF files, PDF/UA-1, as far as a program can tell."""

import runpy
import shutil
import subprocess
from pathlib import Path

import pandas as pd
import pytest
from statsforge_sas.report import Report, Style

ROOT = Path(__file__).parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("verapdf"), reason="run this with: pixi run check-pdf")


@pytest.fixture(autouse=True)
def no_team(monkeypatch):
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER", raising=False)


def passes(file) -> bool:
    done = subprocess.run(["verapdf", "-f", "ua1", "--format", "text", str(file)], capture_output=True, text=True)
    lines = [line for line in done.stdout.splitlines() if line.startswith(("PASS", "FAIL"))]
    assert len(lines) == 1, done.stdout + done.stderr
    return lines[0].startswith("PASS")


def test_the_check_can_fail(tmp_path):
    from weasyprint import HTML

    HTML(string="<p>No title, and no tags").write_pdf(tmp_path / "bad.pdf")
    assert not passes(tmp_path / "bad.pdf")


def test_the_example(tmp_path):
    example = runpy.run_path(str(ROOT / "examples" / "reports" / "customer_report.py"))
    assert passes(example["make_report"](example["make_data"]()).save(tmp_path / "report.pdf"))


def test_everything_else_a_report_can_hold(tmp_path):
    logo = str(ROOT / "images/png/statsforge-mark.png")
    report = Report("All of it", "A subtitle", ["A note."], Style(logo=logo, logo_text="Statsforge", paper="A4"))
    rows = [(a, b, c) for a in "AB" for b in "CDE" for c in range(30)]
    long = pd.DataFrame(rows, columns=["one", "two", "three"]).assign(amount=range(180))
    report.text("Some words.")
    report.summary(long, rows=["one", "two", "three"], values={"amount": "sum"}, subtotals=True, title="Long")
    report.table(pd.DataFrame({f"column {n}": [123456.78] * 3 for n in range(12)}))
    report.table(long.head(0), title="Empty")
    for kind, x in (("column", "one"), ("bar", "two"), ("line", "three"), ("pie", "one"), ("scatter", "three")):
        report.chart(long, kind, x=x, y="amount")
    assert passes(report.save(tmp_path / "report.pdf"))
