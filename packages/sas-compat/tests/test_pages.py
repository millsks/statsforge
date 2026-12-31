"""What a session sends when someone publishes a page."""

import base64
import gzip

import pandas as pd
import pytest
from statsforge_sas import pages
from statsforge_sas.report import Report, Style

DATA = pd.DataFrame({"region": ["EAST", "WEST"], "amount": [10, 25]})


@pytest.fixture
def hub(monkeypatch):
    asked = []

    class Answer:
        def json(self):
            body = asked[-1][2] or {}
            about = {"name": "sales", "title": body.get("title", "Sales"), "address": "http://x/hub/pages/a/b/sales"}
            return about | {"shared": body.get("share", False), "needs": ["app:all"]}

    def ask(method, path, json=None):
        asked.append((method, path, json))
        return Answer()

    monkeypatch.setattr(pages, "_ask", ask)
    monkeypatch.delenv("STATSFORGE_REPEAT", raising=False)
    return asked


def sent(hub) -> str:
    return gzip.decompress(base64.b64decode(hub[-1][2]["content"])).decode()


def test_a_report_a_table_and_a_file(hub, tmp_path):
    made = pages.publish("sales", Report("Sales, 2026", style=Style()).table(DATA), share=True)
    assert hub[-1][:2] == ("POST", "pages") and hub[-1][2]["title"] == "Sales, 2026" and hub[-1][2]["share"] is True
    assert "WEST" in sent(hub) and made.address in repr(made)
    assert "viewer claim, if they also have app:all" in repr(made)
    pages.publish("daily-sales", DATA)
    assert hub[-1][2]["title"] == "Daily sales" and "share" not in hub[-1][2]
    (tmp_path / "own.html").write_text("<p>Zürich</p>", encoding="utf-8")
    pages.publish("own", str(tmp_path / "own.html"), title="My page")
    assert sent(hub) == "<p>Zürich</p>" and hub[-1][2]["title"] == "My page"


def test_what_cannot_be_published(hub, tmp_path):
    for wrong, why in ((object(), "can't be published"), ("report.xlsx", "Only .html"), (Report("x"), "empty")):
        with pytest.raises(pages.PageError, match=why):
            pages.publish("sales", wrong)
    for loads in (
        '<script src="https://cdn.example.com/x.js">',
        '<link rel=stylesheet href="//a/b">',
        "<img src=x.png>",
    ):
        (tmp_path / "x.html").write_text(loads)
        with pytest.raises(pages.PageError, match="loads"):
            pages.publish("sales", tmp_path / "x.html")
    fine = '<a href="https://x">x</a><img src="data:image/png;base64,x"><link rel=icon href="https://x/i.png">'
    (tmp_path / "x.html").write_text(fine + '<script>let s = "<script src=https://x>"</script>')
    pages.publish("sales", tmp_path / "x.html")
    assert len(hub) == 1


def test_a_repeated_run_publishes_nothing(hub, monkeypatch):
    monkeypatch.setenv("STATSFORGE_REPEAT", "1")
    assert "not published" in repr(pages.publish("sales", DATA)) and hub == []


def test_sharing_and_taking_down(hub):
    assert pages.share("sales").shared and not pages.unshare("sales").shared
    pages.take_down("sales")
    assert [one[:2] for one in hub] == [("PATCH", "pages/sales")] * 2 + [("DELETE", "pages/sales")]
    with pytest.raises(pages.PageError):
        pages.take_down("../jobs/daily")
