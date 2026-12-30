"""Reports as PDF."""

import sys

import pandas as pd
import pytest
from pypdf import PdfReader
from statsforge_sas.database import DataError
from statsforge_sas.report import Report, Style


@pytest.fixture(autouse=True)
def no_team(monkeypatch):
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER", raising=False)


def saved(report, folder):
    return PdfReader(report.save(folder / "report.pdf"))


def text(page):
    return page.extract_text()


def sideways(page):
    return page.mediabox.width > page.mediabox.height


@pytest.fixture
def long():
    return pd.DataFrame({"group": ["Alpha"] * 70 + ["Beta"] * 50, "n": range(120), "amount": range(120)})


def test_a_report(long, tmp_path):
    report = Report("Sales", "Early 2026", ["Made up"])
    report.table(long.head(3), title="Rows", formats={"amount": "dollar8.2"}).text("Some words")
    file = saved(report, tmp_path)
    shown = text(file.pages[0])
    assert all(
        word in shown for word in ("Sales", "Early 2026", "Rows", "$2.00", "Some words", "Made up", "Page 1 of 1")
    )
    assert file.metadata.title == "Sales"
    assert file.trailer["/Root"]["/MarkInfo"]["/Marked"] and file.trailer["/Root"]["/Lang"] == "en"


@pytest.mark.parametrize(("paper", "size"), [("Letter", (612, 792)), ("a4", (595, 842))])
def test_paper(paper, size, long, tmp_path):
    box = saved(Report("Sales", style=Style(paper=paper)).table(long.head(3)), tmp_path).pages[0].mediabox
    assert (round(box.width), round(box.height)) == size


def test_paper_that_nobody_has():
    with pytest.raises(ValueError, match="Letter or A4"):
        Style(paper="legal")


def test_each_page_says_which_group_it_is_in(long, tmp_path):
    report = Report("Sales").summary(long, rows=["group", "n"], values={"amount": "sum"}, subtotals=True)
    pages = saved(report, tmp_path).pages
    assert len(pages) > 2
    starts = []
    for page in pages:
        lines = [line for line in text(page).splitlines() if line.strip()]
        assert "Sum" in text(page)  # the headings
        starts.append(next(line.split()[0] for line in lines if line.startswith(("Alpha", "Beta"))))
    assert starts[0] == starts[1] == "Alpha" and starts[-1] == "Beta"
    assert sum(text(page).count("Alpha total") for page in pages) == 1


def test_a_wide_table_gets_a_page_turned_sideways(long, tmp_path):
    report = Report("Sales").table(long.head(3), title="Narrow")
    report.table(pd.DataFrame({f"column {n}": [123456.78] for n in range(12)}), title="Wide")
    pages = saved(report, tmp_path).pages
    assert [sideways(page) for page in pages] == [False, True]
    assert "column 11" in text(pages[1])


def test_a_table_that_is_too_wide(tmp_path):
    report = Report("Sales").table(pd.DataFrame({f"column {n}": [123456.78] for n in range(40)}))
    with pytest.raises(DataError, match="has 40 columns, which is too wide for a page"):
        report.save(tmp_path / "report.pdf")


def test_too_many_cells(tmp_path):
    report = Report("Sales").table(pd.DataFrame({"n": range(20_001)}))
    with pytest.raises(DataError, match="more than 20,000 cells"):
        report.save(tmp_path / "report.pdf")
    assert not list(tmp_path.iterdir())


def test_the_numbers_in_charts_are_at_the_end(long, tmp_path):
    report = Report("Sales").chart(long, "column", x="group", y="amount", title="By group").text("Last words")
    shown = "".join(map(text, saved(report, tmp_path).pages))
    assert shown.index("Last words") < shown.index("Numbers in the charts") < shown.rindex("Beta")


def test_odd_titles_are_only_text(long, tmp_path):
    title = 'A "title" \\ with </style> <b>marks</b>;}'
    page = saved(Report(title).table(long.head(3)), tmp_path).pages[0]
    assert text(page).count(title) == 2  # at the top and at the bottom


def test_without_pango(long, tmp_path, monkeypatch):
    class Missing:
        def find_spec(self, name, *_):
            if name == "weasyprint":
                raise OSError("cannot load library 'libpango'")

    for name in [name for name in sys.modules if name.partition(".")[0] == "weasyprint"]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "meta_path", [Missing(), *sys.meta_path])
    with pytest.raises(DataError, match="PDF needs Pango"):
        Report("Sales").table(long.head(3)).save(tmp_path / "report.pdf")


def test_an_empty_table_says_so(long, tmp_path):
    report = Report("Sales").table(long.head(0))
    assert "No rows" in text(saved(report, tmp_path).pages[0])
    assert "No rows" in report.save(tmp_path / "report.html").read_text(encoding="utf-8")
