"""How results were made. The data gateway records what is read and saved, and this adds what only a session knows.

>>> from statsforge_sas import history
>>> history("warehouse.large_alerts")
"""

import hashlib
import os
import re
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path

import requests

_PROGRAM = uuid.uuid4().hex  # this notebook or program, for as long as it runs
_said, _record = set(), None


def program() -> str:
    return _PROGRAM


def _in_session() -> bool:
    return all(os.environ.get(name) for name in ("STATSFORGE_TEAM", "JUPYTERHUB_API_URL", "JUPYTERHUB_API_TOKEN"))


def tell_hub(what: str, body: dict) -> dict | None:
    """Tell the hub, quickly or not at all. Nobody's work should stop because of a record of this kind."""
    if not _in_session():
        return None
    certificate = os.environ.get("JUPYTERHUB_SSL_CERTFILE"), os.environ.get("JUPYTERHUB_SSL_KEYFILE")
    try:
        answer = requests.post(
            f"{os.environ['JUPYTERHUB_API_URL']}/statsforge/{what}",
            json=body,
            headers={"Authorization": f"token {os.environ['JUPYTERHUB_API_TOKEN']}"},
            cert=certificate if all(certificate) else None,
            verify=os.environ.get("STATSFORGE_CA") or True,
            timeout=(3, 10),
        )
        return answer.json() if answer.ok else None
    except requests.RequestException, ValueError:
        return None


def _traced() -> bool:
    """Live apps and forms answer readers. What they show isn't a result that anyone traces later."""
    return not (os.environ.get("STATSFORGE_APP") or os.environ.get("STATSFORGE_FORM"))


def _tell(**body) -> str:
    global _record
    if not _traced():
        return ""
    if answer := tell_hub("history/reported", {"program": _PROGRAM, **body}):
        _record = answer.get("record")
    return _record if answer and _record else ""


def describe():
    """Say once which notebook or program this is, and which commit it's from. The hub already knows that for a job."""
    if "file" in _said or os.environ.get("STATSFORGE_JOB") or not _in_session():
        return
    _said.add("file")
    name = os.environ.get("JPY_SESSION_NAME") or (sys.argv[0] if sys.argv and sys.argv[0] != "-c" else "")
    if not name:
        return
    path = Path(name).absolute()
    _tell(file=_shorter(path), **_commit(path))


def _shorter(path: Path) -> str:
    """As people see it in JupyterLab, such as home/report.ipynb."""
    try:
        return path.relative_to(Path.home().parent).as_posix()
    except ValueError:
        return str(path)


def _commit(path: Path) -> dict:
    def git(*command) -> str:
        done = subprocess.run(["git", "-C", str(path.parent), *command], capture_output=True, text=True, timeout=5)  # noqa: S603, S607
        return done.stdout.strip() if done.returncode == 0 else ""

    try:
        if not (commit := git("rev-parse", "HEAD")):
            return {}
        source = re.sub(r"://[^/@]*@", "://", git("remote", "get-url", "origin"))
        return {"commit": commit, "source": source, "changed": "yes" if git("status", "--porcelain") else ""}
    except OSError, subprocess.SubprocessError:
        return {}


def report_read(name: str, fingerprint: str, rows: int | None = None):
    if name.startswith(".") or (name, fingerprint) in _said:
        return
    _said.add((name, fingerprint))
    describe()
    _tell(events=[{"kind": "read", "name": name, "fingerprint": fingerprint, "rows": rows}])


def report_saved(file: Path):
    if _in_session():
        describe()
        _tell(events=[{"kind": "report", "name": _shorter(Path(file).absolute()), "fingerprint": _content(file)}])


def page_published(name: str, fingerprint: str):
    if _in_session():
        describe()
        _tell(events=[{"kind": "report", "name": f"pages/{name}", "fingerprint": fingerprint}])


def _content(file) -> str:
    with open(file, "rb") as stream:
        return f"file:{hashlib.file_digest(stream, 'sha256').hexdigest()}"


def record() -> str:
    """The number of this run's record. A report keeps it in its properties, so that its record can be found."""
    if not _in_session() or not _traced():
        return ""
    describe()
    return os.environ.get("STATSFORGE_JOB") or _record or _tell()


def words() -> str:
    return f"Statsforge record {found}" if (found := record()) else ""


def html() -> str:
    return f'<meta name="keywords" content="{escape(found)}">\n' if (found := words()) else ""


# --- Looking ------------------------------------------------------------------------------


def _ask(**query) -> dict:
    from .jobs import JobError, ask_hub

    try:
        answer = ask_hub("GET", "history", params=query)
    except requests.RequestException:
        raise JobError("The hub isn't answering. Try again in a minute.") from None
    if not answer.ok:
        try:
            message = answer.json()["message"]
        except ValueError, KeyError:
            message = f"The hub answered {answer.status_code}."
        raise JobError(message)
    return answer.json()


def _when(moment: str) -> str:
    return datetime.fromisoformat(moment).astimezone().strftime("%Y-%m-%d %H:%M") if moment else ""


def _rows(event: dict) -> str:
    return "" if event["rows"] is None else f", {event['rows']:,} row{'' if event['rows'] == 1 else 's'}"


def _maker(by: dict) -> list[str]:
    if by["kind"] == "job":
        lines = [f"By the job {by['job']}, run {by['id']}, due {_when(by['due'])}"]
        code = f"Code: {by['file']}, from " + (by["release"] or "a job made by hand")
    else:
        lines = [f"By hand: {by['person']}" + (f", in {by['file']}" if by["file"] else "")]
        about = by["about"]
        code = ""
        if about.get("commit"):
            changed = ", with changes that aren't committed" if about.get("changed") else ""
            code = f"Code: commit {about['commit'][:7]}{changed}"
    packages = f"Packages: a lock file, {by['lock_hash'][:12]}" if by["lock_hash"] else f"Packages: {by['pack']}"
    return [*lines, *([code] if code else []), f"{packages}, on Statsforge {by['platform']}"]


@dataclass(frozen=True)
class History:
    """How something was made, the newest first, and what was made from it."""

    name: str
    made: list[dict]
    used: list[dict]

    def sources(self):
        """What it was made from, as a table. Each row is one thing that was read before it was saved."""
        import pandas as pd

        rows = [
            {
                "saved": _when(event["at"]),
                "record": event["record"],
                "from": read["name"],
                "read": _when(read["at"]),
                "rows": read["rows"],
                "saved again since": bool(read["saved_since"]),
                "reported by the session": read["reported"],
            }
            for event in self.made
            for read in event["read"]
        ]
        names = ["saved", "record", "from", "read", "rows", "saved again since", "reported by the session"]
        return pd.DataFrame(rows, columns=names)

    def uses(self):
        """What was made by someone or something that had read it, as a table."""
        import pandas as pd

        rows = [
            {
                "made": event["name"],
                "saved": _when(event["at"]),
                "record": event["record"],
                "by": event["by"].get("job") or event["by"].get("person", ""),
            }
            for event in self.used
        ]
        return pd.DataFrame(rows, columns=["made", "saved", "record", "by"])

    def tree(self, depth: int = 5) -> str:
        """Where it came from, all the way back, for the newest version of each table."""
        lines = [self.name]
        _branches(self.made[:1], lines, 1, depth, {self.name})
        return "\n".join(lines)

    def __repr__(self):
        lines = [self.name]
        if not self.made:
            lines.append(
                "Nothing is recorded about how it was made. It may be older than these records, or it was made"
            )
            lines.append("outside Statsforge.")
        for event in self.made[:1]:
            what = "Saved" if event["kind"] == "save" else "Report saved"
            how = {"append": " (rows added)", "replace": " (replaced)"}.get(event["asked"].get("mode", ""), "")
            lines += [f"{what} {_when(event['at'])}{_rows(event)}{how}", *_maker(event["by"]), "Made from:"]
            for read in event["read"]:
                notes = ["part of it"] if read["limited"] or read["asked"].get("filters") else []
                notes += ["saved again since"] if read["saved_since"] else []
                notes += ["reported by the session"] if read["reported"] else []
                lines.append(f"  {read['name']}{_rows(read)}{f' ({", ".join(notes)})' if notes else ''}")
            if not event["read"]:
                lines.append("  nothing that Statsforge knows of")
            if event["by"]["kind"] != "job":
                lines.append("Someone did this by hand, so the list is everything that the notebook had read before.")
        if len(self.made) > 1:
            lines.append(f"Saved {len(self.made) - 1} more times before. See sources().")
        if self.used:
            lines.append(f"Used for: {', '.join(event['name'] for event in self.used)}")
        return "\n".join(lines)


def _branches(made: list[dict], lines: list[str], level: int, depth: int, above: set[str]):
    for event in made:
        for read in event["read"]:
            again = read["name"] in above
            lines.append(f"{'  ' * level}{read['name']}, read {_when(read['at'])}{' (as above)' if again else ''}")
            if level < depth and not read["reported"] and not again:
                earlier = [one for one in _ask(table=read["name"])["made"] if one["at"] <= read["at"]]
                _branches(earlier[:1], lines, level + 1, depth, above | {read["name"]})


def history(of: str | os.PathLike) -> History:
    """How a table or a report was made, and what was made from it.

    >>> history("warehouse.large_alerts")   # a table
    >>> history("team/alerts.xlsx")         # a report, also if someone renamed or copied it
    >>> history("3f2a9c0d1e4b5a67")         # the number in a report's properties, or a job's run
    """
    if Path(of).is_file():
        found = _ask(file=_content(of))
    elif re.fullmatch(r"[0-9a-f]{16}", str(of)):
        found = _ask(record=str(of))
    else:
        found = _ask(table=str(of))
    return History(str(of), found["made"], found["used"])
