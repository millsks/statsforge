"""Publish a form: a report that people run with their own choices, without seeing any code.

>>> from statsforge_sas import forms
>>> ask = {"region": forms.choice(["North", "South"]), "since": forms.date("today-30", max="today")}
>>> forms.publish("alerts-by-region", "team/alerts_by_region.py", ask=ask)

In the program:

>>> chosen = forms.chosen({"region": "North", "since": date(2026, 12, 1)})     # the usual ones, to try it yourself
>>> forms.show(report, "alerts.xlsx", "alerts.pdf")
"""

import base64
import gzip
import json
import os
from datetime import date as _date
from pathlib import Path
from urllib.parse import quote

from . import apps
from .apps import App
from .jobs import JobError, _ask, parameters
from .pages import _html, _outside

MOST_BYTES = 50 << 20


class FormError(JobError):
    """The form can't be published, or can't show this. The message says why."""


# --- What to ask ---------------------------------------------------------------------------


def _question(kind: str, label: str, help: str, optional: bool, **more) -> dict:
    found = {"type": kind, "label": label, "help": help, "optional": optional, **more}
    return {name: str(one) if isinstance(one, _date) else one for name, one in found.items() if one not in (None, "")}


def choice(options, default=None, *, many: bool = False, label: str = "", help: str = "", optional: bool = False):
    """One from a list, or several with ``many``. ``options`` can also be a dict of values with what people see."""
    if isinstance(options, dict):
        if not all(isinstance(one, str) for one in options):
            raise FormError("In a dict, the values are text. Use a list for numbers.")
    else:  # also from a column of a table, whose numbers are of NumPy's own kind
        options = [one.item() if hasattr(one, "item") else one for one in options]
    return _question("choice", label, help, optional, default=default, options=options, many=many)


def date(default=None, *, min=None, max=None, label: str = "", help: str = "", optional: bool = False):
    """A day. Give a date, or ``"today"``, ``"today-30"`` and so on, which move with the calendar."""
    return _question("date", label, help, optional, default=default, min=min, max=max)


def number(default=None, *, min=None, max=None, whole=False, label: str = "", help: str = "", optional: bool = False):
    """A number, and only a whole one with ``whole``."""
    return _question("number", label, help, optional, default=default, min=min, max=max, whole=whole)


def text(default=None, *, max_length: int = 100, label: str = "", help: str = "", optional: bool = False):
    """One line that people type. Prefer a choice where you can, because nobody can mistype that."""
    return _question("text", label, help, optional, default=default, max_length=max_length)


def yes_no(default: bool = False, *, label: str = "", help: str = ""):
    """A box to tick."""
    return _question("yes_no", label, help, False, default=default)


# --- For the program of a form -------------------------------------------------------------


def _form() -> dict:
    return json.loads(os.environ.get("STATSFORGE_FORM", "{}"))


def chosen(usual: dict | None = None) -> dict:
    """What the reader chose, with dates as dates. Anywhere else it gives back ``usual``, so that you can try it."""
    found = parameters(usual)
    for name in _form().get("dates", []):
        if isinstance(found.get(name), str):
            found[name] = _date.fromisoformat(found[name])
    return found


def reader() -> str:
    """Who is running it, by the name that they sign in with. In your own session, that's you."""
    return _form().get("reader") or os.environ.get("JUPYTERHUB_USER", "")


def show(what, *files: str | os.PathLike, title: str = ""):
    """Give the reader the result, and files to download.

    what: a ``Report``, a table, a chart from Plotly or Altair, a Panel layout, or the name of an .html file.
    files: names such as ``"sales.xlsx"``. If a file isn't there, and ``what`` is a report, it is saved with that name.

    In your own session it only gives back ``what``, so that you see it there.
    """
    from .report import Report

    if not os.environ.get("STATSFORGE_FORM"):
        return what
    page, found = _html(what, title or os.environ.get("STATSFORGE_JOB_NAME", "").replace("-", " ").capitalize())
    if outside := _outside(page):
        raise FormError(
            f"The result loads {outside[0]}, which readers' browsers will refuse. Put everything into the page itself."
        )
    ready = []
    for file in map(Path, files):
        if not file.exists():
            if not isinstance(what, Report):
                raise FormError(f"There is no file {str(file)!r}. Save it first. Only a Report can be saved by itself.")
            what.save(file)
        ready.append(file)
    if sum(file.stat().st_size for file in ready) > MOST_BYTES:
        raise FormError(f"The files are larger than {MOST_BYTES >> 20} MB together.")
    content = base64.b64encode(gzip.compress(page.encode(), mtime=0)).decode()
    _ask("POST", "own-form", json={"title": title or found, "content": content})
    for file in ready:
        about = {"name": file.name, "content": base64.b64encode(file.read_bytes()).decode()}
        _ask("POST", "own-form/files", json=about)
    return None


# --- For people who make forms -------------------------------------------------------------


class Form(App):
    """A form, as Statsforge has it. ``code`` is there if you looked at one."""

    def __repr__(self):
        asked = [f"  {one['name']}: {one['type']}{', optional' if one['optional'] else ''}" for one in self.ask]
        lines = [f"{self.title}: {self.address}", f"Opens for {self.opens_for}."]
        lines += ["Asks for:", *asked] if asked else ["Asks for nothing."]
        lines.append(f"{self.file}, by {self.author}, with the {self.pack} pack. Now: {self.state}")
        if self.release:
            lines.append(f"From the release {self.release}")
        if self.needs_approval_for:
            what = ", ".join(self.needs_approval_for)
            lines.append(f"Someone else has to approve it first, because it can see {what}.")
        return "\n".join([*lines, "", self.code] if self.code else lines)


def _path(name: str, more: str = "") -> str:
    return f"forms/{quote(name, safe='')}{more}"


def publish(
    name: str,
    file: str | os.PathLike,
    *,
    ask: dict[str, dict],
    title: str | None = None,
    share: bool | None = None,
    parameters: dict | None = None,
    time_zone: str = "",
    pack: str = "",
) -> Form:
    """Publish a form, or a new version of it at the same address. It keeps a copy of the file.

    file: a program or a notebook that reads ``forms.chosen()`` and ends with ``forms.show(...)``.
    ask: a name for each question, with ``forms.choice``, ``date``, ``number``, ``text`` or ``yes_no``.
    title: what people see. A new version keeps the earlier one.
    share: True opens it to people with your team's viewer claim too, and False closes it to them again. Without it,
        a new version keeps what the form had, and a new form is only for your team.
    parameters: more values for ``forms.chosen()``, which readers can't change.
    time_zone: where a day begins, for ``"today"``. Usually UTC.
    pack: the packages that it runs with, if not those of this session.
    """
    path = Path(file)
    if not path.is_file():
        raise FormError(f"There is no file {str(file)!r}.")
    code = path.read_bytes()
    if b"forms" not in code or b"show" not in code:
        raise FormError("Nothing would show. End the program with forms.show(...), with what people should see.")
    body = {"file": path.name, "code": base64.b64encode(code).decode(), "title": title, "share": share, "ask": ask}
    body |= {"parameters": parameters or {}, "time_zone": time_zone}
    body["pack"] = pack or os.environ.get("STATSFORGE_PACK", "")
    return Form(_ask("PUT", _path(name), json=body).json())


def look(name: str) -> Form:
    """A form with its code. Look at one before you approve it."""
    return Form(*apps.with_code(_ask("GET", _path(name)).json()))


def published():
    """Your team's forms, as a table."""
    return apps.as_table(_ask("GET", "forms").json()["forms"])


def share(name: str) -> Form:
    """Open a form to people outside your team who have its viewer claim."""
    return Form(_ask("PATCH", _path(name), json={"share": True}).json())


def unshare(name: str) -> Form:
    """Close a form again for everyone outside your team, with the results that they still have."""
    return Form(_ask("PATCH", _path(name), json={"share": False}).json())


def take_down(name: str) -> None:
    """Close a form for everyone, and stop its reports. One that comes from a release can be put back."""
    if release := _ask("DELETE", _path(name)).json()["release"]:
        print(f"It is down. It comes from the release {release}, and forms.put_back({name!r}) brings it back.")


def put_back(name: str) -> Form:
    """Open a form again that comes from a release, and that somebody took down."""
    return Form(_ask("POST", _path(name, "/put-back"), json={}).json())


def approve(form: Form) -> Form:
    """Allow a form that can see more than its author. Pass what ``look`` gave you, so it's what you looked at."""
    if not isinstance(form, Form) or not form.code:
        raise FormError("Look at it first: form = forms.look('its-name'), then forms.approve(form).")
    return Form(_ask("POST", _path(form.name, "/approve"), json={"code_hash": form.code_hash}).json())


def runs(name: str):
    """Who ran it and how that went, as a table. What they got is only for them."""
    import pandas as pd

    columns = ["id", "asked_by", "state", "reason", "created", "started", "ended"]
    found = pd.DataFrame(_ask("GET", _path(name, "/runs")).json()["runs"], columns=columns)
    return found.assign(**{one: pd.to_datetime(found[one]) for one in ("created", "started", "ended")})


def log(name: str, run: str = "") -> None:
    """Print what the program wrote the last time, or in one of its ``runs``, and why it ended."""
    found = _ask("GET", _path(name, "/log"), params={"run": run}).json()
    print(found["log"].rstrip("\n") if found["state"] else "It hasn't run yet.")
    if found["reason"]:
        print(f"[{found['state']}] {found['reason']}")
