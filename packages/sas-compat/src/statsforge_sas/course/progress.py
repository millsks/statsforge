"""Where the course is in someone's files, and what they have finished."""

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path


def folder() -> Path:
    return Path.home() / "statsforge-course"


def _file() -> Path:
    return folder() / "progress.json"


def done() -> set[str]:
    try:
        return set(json.loads(_file().read_text(encoding="utf-8"))["finished"])
    except OSError, ValueError, KeyError, TypeError:
        return set()


def finished(number: str):
    """Remember it. A full disk or a damaged file shouldn't spoil a right answer."""
    now = done()
    if number in now:
        return
    text = json.dumps({"finished": sorted(now | {number}), "changed": datetime.now(UTC).isoformat(timespec="seconds")})
    try:
        folder().mkdir(parents=True, exist_ok=True)
        handle, new = tempfile.mkstemp(dir=folder(), prefix=".", suffix=".tmp")
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(new, _file())
    except OSError:
        return
