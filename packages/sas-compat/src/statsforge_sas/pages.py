"""Publish a finished page for people who don't write code. It keeps its address, so publishing again refreshes it.

>>> from statsforge_sas import pages
>>> pages.publish("daily-sales", report)          # opens for your team
>>> pages.share("daily-sales")                    # and for people with your team's viewer claim
>>> pages.published()
>>> pages.take_down("daily-sales")
"""

import base64
import gzip
import hashlib
import io
import os
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from . import records
from .jobs import _ask


class PageError(ValueError):
    """The page wouldn't work for readers. The message says why."""


@dataclass(frozen=True)
class Published:
    name: str
    title: str
    address: str
    shared: bool
    needs: tuple[str, ...] = ()

    @property
    def opens_for(self) -> str:
        who = "your team, and people with its viewer claim" if self.shared else "your team"
        return f"{who}, if they also have {', '.join(self.needs)}" if self.needs else who

    def __repr__(self):
        if not self.address:
            return f"{self.title}: not published, because this run only repeats an earlier one"
        return f"{self.title}: {self.address}\nOpens for {self.opens_for}."


def publish(name: str, what, *, title: str = "", share: bool | None = None) -> Published:
    """Publish a page, or replace the one with this name.

    what: a ``Report``, a table, a chart from Plotly or Altair, a Panel layout, or the name of an .html file.
    title: what people see. A report has its own, and the name is used for anything else.
    share: True opens it to people with your team's viewer claim too, and False closes it to them again. Without it,
        a page keeps what it had, and a new one is only for your team.
    """
    page, found = _html(what, title or name.replace("-", " ").capitalize())
    title = title or found
    if outside := _outside(page):
        raise PageError(
            f"The page loads {outside[0]}, which readers' browsers will refuse. Put everything into the page itself. "
            "The guide to published pages shows how for each kind of chart."
        )
    if os.environ.get("STATSFORGE_REPEAT"):
        return Published(name, title, "", False)
    content = page.encode()
    body = {"name": name, "title": title, "content": base64.b64encode(gzip.compress(content, mtime=0)).decode()}
    answer = _ask("POST", "pages", json=body | ({} if share is None else {"share": share})).json()
    records.page_published(name, f"file:{hashlib.sha256(content).hexdigest()}")
    return _published(answer)


def share(name: str) -> Published:
    """Open a page to people outside your team who have its viewer claim. You need to do this once."""
    return _published(_ask("PATCH", f"pages/{_checked(name)}", json={"share": True}).json())


def unshare(name: str) -> Published:
    """Close a page again for everyone outside your team."""
    return _published(_ask("PATCH", f"pages/{_checked(name)}", json={"share": False}).json())


def take_down(name: str):
    """Remove a page at once. Whoever has it open can still see it until they close it."""
    _ask("DELETE", f"pages/{_checked(name)}")


def published():
    """Your team's pages, as a table."""
    import pandas as pd

    rows = _ask("GET", "pages").json()["pages"]
    columns = ["name", "title", "shared", "needs", "published_by", "job", "updated", "address"]
    found = pd.DataFrame([{column: row[column] for column in columns} for row in rows], columns=columns)
    return found.assign(updated=pd.to_datetime(found["updated"]), needs=found["needs"].map(", ".join))


def _published(answer: dict) -> Published:
    return Published(answer["name"], answer["title"], answer["address"], answer["shared"], tuple(answer["needs"]))


def _checked(name: str) -> str:
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
        raise PageError(f"There is no page called {name!r}. pages.published() lists them.")
    return name


def _html(what, title: str) -> tuple[str, str]:
    """The page, and its title."""
    import pandas as pd

    from .report import Report

    if isinstance(what, pd.DataFrame):
        what = Report(title).table(what)
    if isinstance(what, Report):
        from .report_html import page

        if not what.parts:
            raise PageError("The report is empty. Add a table first.")
        return page(what), what.title
    if isinstance(what, str | os.PathLike):
        file = Path(what)
        if file.suffix.lower() not in (".html", ".htm"):
            raise PageError("Only .html files can be published. Save a report as .html, or publish the report itself.")
        return file.read_text(encoding="utf-8"), title
    kind = type(what).__module__.partition(".")[0]
    if kind == "plotly":
        return what.to_html(full_html=True, include_plotlyjs=True), title
    if kind == "altair":
        return what.to_html(inline=True), title
    if kind in ("panel", "holoviews", "hvplot", "bokeh"):
        import panel
        from bokeh.resources import INLINE

        made = io.StringIO()
        panel.panel(what).save(made, title=title, resources=INLINE, embed=True)
        return made.getvalue(), title
    raise PageError(
        f"A {type(what).__name__} can't be published. Use a Report, a table, a chart from Plotly or Altair, "
        "a Panel layout, or the name of an .html file."
    )


class _Loads(HTMLParser):
    """Finds what a page would load from somewhere else. Links that people click aren't a problem."""

    WHERE = {"script": "src", "img": "src", "iframe": "src", "link": "href", "source": "src", "embed": "src"}

    def __init__(self):
        super().__init__()
        self.found = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        address = attributes.get(self.WHERE.get(tag, "")) or ""
        if tag == "link" and "stylesheet" not in (attributes.get("rel") or "").lower():
            return  # an icon, for example, which the page works without
        if address and not address.startswith(("data:", "blob:", "#")):
            self.found.append(address[:200])


def _outside(page: str) -> list[str]:
    parser = _Loads()
    parser.feed(page)
    return parser.found
