"""Tasks that someone saved, to run again later or on another table.

Each is a small file in a ``saved-tasks`` folder: the person's own, or the team's. It holds the choices in the form
and never any code, so running a colleague's task can't run anything but the tasks that Statsforge has.
"""

import json
import os
import re
import tempfile
from pathlib import Path

from .database import DataError
from .tasks import TASKS

MOST_LETTERS = 80
MOST_BYTES = 100_000
ABOUT = ("library", "table", "task", "choices", "where")


class Taken(DataError):
    """There is one with this name already."""


def _folder(shared: bool) -> Path | None:
    if not shared:  # someone's files are the same in every team, but a library's name means something else in each
        return Path.home() / "saved-tasks" / os.environ.get("STATSFORGE_TEAM", "").replace("/", "--")
    team = os.environ.get("STATSFORGE_TEAM_FOLDER")
    return Path(team) / "saved-tasks" if team else None


def can_share() -> bool:
    """Readers can use the team's tasks but not change them."""
    folder = _folder(True)
    return folder is not None and os.access(folder if folder.is_dir() else folder.parent, os.W_OK)


def _file(name: str, shared: bool) -> Path:
    folder = _folder(shared)
    if folder is None:
        raise DataError("There is no team folder here, so this can't be shared.")
    if not name or len(name) > MOST_LETTERS or not name.isprintable():
        raise DataError(f"Give it a name of up to {MOST_LETTERS} letters.")
    plain = re.sub(r"[^\w\- ]", "_", name).strip()
    if not plain.strip("_"):
        raise DataError("The name needs a letter or a number.")
    return folder / f"{plain}.json"


def _checked(about: dict) -> dict:
    """What a task is made of. Whether its columns exist is for the table to say, when it runs."""
    kept = {one: about.get(one) for one in ABOUT}
    words = all(isinstance(kept[one], str) and kept[one] for one in ("library", "table", "task"))
    if not words or kept["task"] not in TASKS or not isinstance(kept["choices"], dict):
        raise DataError("This isn't a task that can be saved.")
    filters = kept["where"]
    if not isinstance(filters, list) or not all(
        isinstance(one, list) and len(one) == 3 and all(isinstance(part, str) for part in one) for one in filters
    ):
        raise DataError("The filters can't be saved.")
    joins = about.get("joins") or []  # files from before there were joins have none
    if not isinstance(joins, list) or not all(_is_join(one) for one in joins):
        raise DataError("The joined tables can't be saved.")
    return kept | {"joins": [{name: one[name] for name in ("library", "table", "on", "keep")} for one in joins]}


def _is_join(one) -> bool:
    words = isinstance(one, dict) and all(isinstance(one.get(name), str) for name in ("library", "table", "keep"))
    pairs = one.get("on") if words else None
    return isinstance(pairs, list) and all(
        isinstance(pair, list) and len(pair) == 2 and all(isinstance(name, str) for name in pair) for pair in pairs
    )


def saved() -> dict:
    """Every saved task, by name, and the files that can't be read."""
    found, broken = [], []
    for shared in (False, True):
        folder = _folder(shared)
        try:
            files = sorted(folder.glob("*.json")) if folder else []
        except OSError:
            continue
        for file in files:
            try:
                if file.stat().st_size > MOST_BYTES:
                    raise ValueError
                about = json.loads(file.read_text(encoding="utf-8"))
                name = str(about["name"])
                if _file(name, shared) != file:  # someone copied or renamed the file
                    name = file.stem
                found.append({"name": name, "shared": shared, **_checked(about)})
            except OSError, ValueError, KeyError, TypeError, AttributeError, DataError:
                broken.append(f"{'The team’s' if shared else 'Your'} file {file.name} in saved-tasks isn't a task.")
    return {"saved": sorted(found, key=lambda one: one["name"].lower()), "notes": broken}


def save(name: str, shared: bool, about: dict, replace: bool = False):
    file, kept = _file(name.strip(), shared), _checked(about)
    text = json.dumps({"name": name.strip(), **kept}, indent=2, ensure_ascii=False)
    if len(text.encode()) > MOST_BYTES:
        raise DataError("This is too large to save.")
    if file.exists() and not replace:
        raise Taken(
            f"{'Your team' if shared else 'You'} already {'has' if shared else 'have'} a task called {file.stem}."
        )
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        handle, new = tempfile.mkstemp(dir=file.parent, prefix=".", suffix=".tmp")
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text + "\n")
        os.chmod(new, 0o664 if shared else 0o644)  # the rest of the team can change a shared one
        os.replace(new, file)
    except OSError as error:
        place = "the team folder" if shared else "your files"
        raise DataError(f"The task can't be saved in {place}: {error.strerror}.") from error


def remove(name: str, shared: bool):
    try:
        _file(name, shared).unlink(missing_ok=True)
    except OSError as error:
        raise DataError(f"The task can't be deleted: {error.strerror}.") from error
