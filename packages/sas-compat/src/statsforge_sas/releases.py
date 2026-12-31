"""What the team's pipeline delivered, as files that people can open.

The hub keeps every release. Each session has its own copy of the ones in use, in ``releases`` beside ``home`` and
``team``. It is only for reading. Jobs get theirs straight from the hub, so nothing that happens to a copy changes them.
"""

import base64
import io
import os
import shutil
import tarfile
import threading
import time
from pathlib import Path

import requests

from .jobs import ask_hub

EVERY = 60  # seconds between looks for a new one
VERSIONS = ".versions"  # where the files are; the name of a release is a link to one of them


def unpack(bundle: bytes, folder: Path):
    folder.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as archive:
        archive.extractall(folder, filter="data")


def start(server):
    """Keep the folder up to date for as long as the session runs, if the team has releases."""
    if folder := os.environ.get("STATSFORGE_RELEASES"):
        threading.Thread(target=_keep_up, args=(Path(folder), server.log), daemon=True).start()


def _keep_up(folder: Path, log):
    while True:
        try:
            update(folder)
        except requests.RequestException:
            pass  # the hub is restarting
        except Exception as error:
            log.warning("The releases folder may be out of date: %s", error)
        time.sleep(EVERY)


def update(folder: Path):
    """Make the folder show the releases in use now, and nothing else."""
    answer = ask_hub("GET", "releases")
    answer.raise_for_status()
    live = {one["name"]: one for one in answer.json()["releases"] if one["state"] == "live"}
    folder.mkdir(parents=True, exist_ok=True)
    for name, release in live.items():
        if _shown(folder / name) != release["id"]:
            _show(folder, name, release["id"])
    for link in folder.iterdir():
        if link.is_symlink() and link.name not in live:
            link.unlink()
    in_use = {_shown(link) for link in folder.iterdir() if link.is_symlink()}
    versions = folder / VERSIONS
    old = [one for one in versions.glob("*") if one.name not in in_use]
    # A notebook that is open keeps working in the version before this one.
    for one in sorted(old, key=lambda path: path.stat().st_mtime)[: -len(live) or None]:
        _delete(one)


def _shown(link: Path) -> str:
    return Path(os.readlink(link)).name if link.is_symlink() else ""


def _show(folder: Path, name: str, release: str):
    """Prepare all of it to one side, then switch over in one step."""
    answer = ask_hub("GET", f"releases/{release}")
    answer.raise_for_status()
    place = folder / VERSIONS / release
    if not place.exists():
        unfinished = place.with_name(f"{release}.part")
        _delete(unfinished)
        unpack(base64.b64decode(answer.json()["bundle"]), unfinished)
        unfinished.rename(place)
        _write_protect(place)
    os.utime(place)
    link = folder / f".{name}.new"
    link.unlink(missing_ok=True)
    link.symlink_to(Path(VERSIONS) / release)
    link.replace(folder / name)


def _write_protect(place: Path):
    for path in (place, *place.rglob("*")):
        path.chmod(path.stat().st_mode & ~0o222)


def _delete(place: Path):
    if place.exists():
        for path in (place, *place.rglob("*")):
            if path.is_dir():
                path.chmod(0o700)
        shutil.rmtree(place)
