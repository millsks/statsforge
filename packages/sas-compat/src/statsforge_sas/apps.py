"""Publish a live app: a Panel program that answers people in the browser. It runs as your team, and only reads.

>>> from statsforge_sas import apps
>>> apps.publish("explore-alerts", "team/explore_alerts.py", title="Explore alerts")
>>> apps.share("explore-alerts")                  # also for people with your team's viewer claim
>>> apps.log("explore-alerts")                    # if it doesn't work
>>> apps.take_down("explore-alerts")
"""

import base64
import importlib.util
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from .jobs import JobError, _ask, _cells


class AppError(JobError):
    """The app can't be published like this. The message says why."""


@dataclass(frozen=True)
class App:
    """An app, as Statsforge has it. ``code`` is there if you looked at one."""

    about: dict
    code: str = ""

    def __getattr__(self, name):
        try:
            return self.__dict__["about"][name]
        except KeyError:
            raise AttributeError(name) from None

    @property
    def opens_for(self) -> str:
        if not self.enabled:
            return "nobody, because it was taken down"
        who = "your team, and people with its viewer claim" if self.shared else "your team"
        return f"{who}, if they also have {', '.join(self.needs)}" if self.needs else who

    def __repr__(self):
        lines = [f"{self.title}: {self.address}", f"Opens for {self.opens_for}."]
        lines.append(f"{self.file}, by {self.author}, with the {self.pack} pack. Now: {self.state}")
        if self.release:
            lines.append(f"From the release {self.release}")
        if self.always_on:
            lines.append("Always on, if your administrator allows it")
        if self.needs_approval_for:
            lines.append(
                f"Someone else has to approve it first, because it can see {', '.join(self.needs_approval_for)}."
            )
        return "\n".join([*lines, "", self.code] if self.code else lines)


def _path(name: str, more: str = "") -> str:
    return f"apps/{quote(name, safe='')}{more}"


def publish(
    name: str,
    file: str | os.PathLike,
    *,
    title: str | None = None,
    share: bool | None = None,
    parameters: dict | None = None,
    always_on: bool = False,
    pack: str = "",
) -> App:
    """Publish an app, or a new version of it at the same address. It keeps a copy of the file.

    file: a program or a notebook that marks what people see with Panel's ``.servable()``.
    title: what people see. A new version keeps the earlier one.
    share: True opens it to people with your team's viewer claim too, and False closes it to them again. Without it,
        a new version keeps what the app had, and a new app is only for your team.
    parameters: what ``jobs.parameters()`` gives the app.
    always_on: keep it running without readers, if an administrator allows that. Then nobody waits for it to start.
    pack: the packages that it runs with, if not those of this session. They need Panel.
    """
    path = Path(file)
    if not path.is_file():
        raise AppError(f"There is no file {str(file)!r}.")
    if not pack and importlib.util.find_spec("panel") is None:
        raise AppError("Apps need Panel, and this pack has none. Name one that does, such as pack='visualization'.")
    code = path.read_bytes()
    if b"servable" not in code:
        raise AppError("Nothing would show. Mark what people should see, such as with layout.servable().")
    body = {"file": path.name, "code": base64.b64encode(code).decode(), "title": title, "share": share}
    body |= {"parameters": parameters or {}, "always_on": always_on}
    body["pack"] = pack or os.environ.get("STATSFORGE_PACK", "")
    return App(_ask("PUT", _path(name), json=body).json())


def look(name: str) -> App:
    """An app with its code. Look at one before you approve it."""
    return App(*with_code(_ask("GET", _path(name)).json()))


def with_code(about: dict) -> tuple[dict, str]:
    """What the hub says about an app or a form, and its code in a way that people can read."""
    code = base64.b64decode(about.pop("code")).decode("utf-8", "replace")
    return about, _cells(code) if about["file"].endswith(".ipynb") else code


def published():
    """Your team's apps, as a table."""
    return as_table(_ask("GET", "apps").json()["apps"])


def as_table(rows: list[dict]):
    import pandas as pd

    columns = [
        "name",
        "title",
        "state",
        "enabled",
        "shared",
        "needs",
        "needs_approval_for",
        "author",
        "changed",
        "address",
    ]
    found = pd.DataFrame([{column: row[column] for column in columns} for row in rows], columns=columns)
    lists = {column: found[column].map(", ".join) for column in ("needs", "needs_approval_for")}
    return found.assign(changed=pd.to_datetime(found["changed"]), **lists)


def share(name: str) -> App:
    """Open an app to people outside your team who have its viewer claim."""
    return App(_ask("PATCH", _path(name), json={"share": True}).json())


def unshare(name: str) -> App:
    """Close an app again for everyone outside your team. Those who use it now lose it within a minute."""
    return App(_ask("PATCH", _path(name), json={"share": False}).json())


def take_down(name: str) -> None:
    """Stop an app, and close it for everyone. One that comes from a release can be put back."""
    if release := _ask("DELETE", _path(name)).json()["release"]:
        print(f"It is down. It comes from the release {release}, and apps.put_back({name!r}) brings it back.")


def put_back(name: str) -> App:
    """Open an app again that comes from a release, and that somebody took down."""
    return App(_ask("POST", _path(name, "/put-back"), json={}).json())


def approve(app: App) -> App:
    """Allow an app that can see more than its author. Pass what ``look`` gave you, so it's what you looked at."""
    if not isinstance(app, App) or not app.code:
        raise AppError("Look at it first: app = apps.look('its-name'), then apps.approve(app).")
    return App(_ask("POST", _path(app.name, "/approve"), json={"code_hash": app.code_hash}).json())


def log(name: str) -> None:
    """Print what the app wrote the last time it ran, and why it ended if it did."""
    found = _ask("GET", _path(name, "/log")).json()
    print(found["log"].rstrip("\n") if found["state"] else "The app hasn't run yet.")
    if found["reason"]:
        print(f"[{found['state']}] {found['reason']}")
