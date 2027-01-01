"""Records for security and audit: who did what, as one line of JSON each.

They go to the process's normal output, where a company's log collector finds them, and to a file if the settings name
a folder. Where logs are plain text, so are they, except in that file. Statsforge never connects to a logging system
itself, so it keeps working when that one is down.

The fields are those of OpenTelemetry's log data model, and what is our own starts with ``statsforge.``. EVENTS lists
the details that each event can have. Anything else is left out, so that no data, password or token gets into a record
by mistake. See docs/guides/audit.md.
"""

import hashlib
import itertools
import json
import logging
import re
import secrets
import sys
import threading
import uuid
from logging.handlers import WatchedFileHandler
from pathlib import Path

from . import logs

log = logging.getLogger("statsforge.audit")
SCOPE = {"name": "statsforge.audit", "version": "1"}  # collectors go by the name. Raise the version if a field changes.
SUCCESS, REFUSED, FAILED = "success", "refused", "failed"
SEVERITY = {SUCCESS: "INFO", REFUSED: "WARN", FAILED: "ERROR"}
LONGEST, MOST = 500, 50  # characters of a text, and entries of a list
# What the start of a name says. People can't sign in with one of these.
ACTORS = {"job:": "job", "scheduler:": "scheduler", "releaser:": "pipeline"}
SYSTEM = "statsforge"

# event: what it means, the kind of target, and the details it can have besides the caller's address
EVENTS = {
    "service.start": ("A part of Statsforge started, with these settings", "service", ("settings",)),
    "settings.change": ("New settings came into use without a restart", "file", ("settings", "changes", "changed")),
    "settings.refuse": ("A changed settings file wasn't used, and why", "file", ()),
    "sign-in": ("Someone signed in, or was turned away", "", ()),
    "sign-out": ("Someone signed out", "", ()),
    "session.start": ("Someone started a session, or was turned away", "pack", ("access",)),
    "session.stop": ("A session ended, and why if Statsforge stopped it", "session", ()),
    "request.refused": ("Someone asked for something that they may not do", "request", ("status", "claimed")),
    "data.read": ("Rows of a table were read", "table", ("rows", "rules", "status")),
    "data.totals": ("Totals of a table were read", "table", ("rows", "rules", "status")),
    "data.look": ("Someone tried to look at a library or the columns of a table", "table", ("status",)),
    "data.write": ("A table was saved", "table", ("rows", "mode", "status")),
    "data.compare": ("A repeated run compared a table, and saved nothing", "table", ("rows", "mode", "status")),
    "data.copy-delete": ("An old copy of what a job read was deleted", "copy", ()),
    "package.download": ("A package was fetched", "package", ("source", "kept_copy")),
    "package.publish": ("A team published a package", "package", ("source",)),
    "package.keep": ("A copy of a package was kept for old runs", "package", ("source",)),
    "package.copy-delete": ("A kept copy of a package was deleted", "package", ("source",)),
    "git.connect": ("Someone connected their Git account", "git-server", ("account",)),
    "git.disconnect": ("Someone disconnected their Git account", "git-server", ()),
    "git.fetch": ("Commits were fetched", "repository", ("server", "bytes")),
    "git.push": ("Commits were pushed", "repository", ("server", "bytes")),
    "job.save": ("A job was made or changed", "job", ("code",)),
    "job.approve": ("Someone approved a job that sees more than its author", "job", ()),
    "job.pause": ("A job was paused", "job", ()),
    "job.resume": ("A job was resumed", "job", ()),
    "job.delete": ("A job was deleted", "job", ()),
    "job.ask": ("Someone asked for a run now", "job", ("run",)),
    "job.repeat": ("Someone asked for an old run to be done again", "job", ("run", "repeats")),
    "job.start": ("A run started", "job", ("run", "pack")),
    "job.end": ("A run ended", "job", ("run", "state")),
    "job.alert": ("An alert was sent, or given up", "job", ("run", "kind", "channel")),
    "job.alert-test": ("Someone sent a test alert", "channel", ()),
    "catalog.describe": ("Someone described tables or columns", "table", ("changed",)),
    "program.add": ("SAS programs were added to a team's list, or scanned again", "program", ("added", "changed")),
    "program.change": ("A SAS program got another owner, state or replacement", "program", ("state",)),
    "program.check": ("Results were compared with SAS", "program", ("check", "cycle", "matches", "run", "state")),
    "program.ask": ("Someone asked to switch a program to its Python version", "program", ("state",)),
    "program.approve": ("Someone approved that switch", "program", ("state",)),
    "program.refuse": ("Someone didn't approve it", "program", ("state",)),
    "program.back": ("A program went back to its SAS version", "program", ("state",)),
    "program.drop": ("A SAS program isn't needed any more", "program", ("state",)),
    "program.retire": ("A SAS program was retired", "program", ("state",)),
    "page.publish": ("A page was published, or replaced", "page", ("version", "fingerprint", "run")),
    "page.share": ("A page was opened to people outside the team, or closed again", "page", ("shared",)),
    "page.view": ("Someone opened a page", "page", ("version",)),
    "page.take-down": ("A page was taken down", "page", ()),
    "app.publish": ("A live app was published, or a new version of it", "app", ("code",)),
    "app.share": ("An app was opened to people outside the team, or closed again", "app", ("shared",)),
    "app.approve": ("Someone allowed an app to see more than its author", "app", ()),
    "app.open": ("Someone opened an app", "app", ()),
    "app.start": ("An app started, for a reader or to stay on", "app", ("run", "pack")),
    "app.end": ("An app stopped. The reason says why", "app", ("run", "state")),
    "app.take-down": ("An app was taken down", "app", ()),
    "app.put-back": ("An app from a release was put back, after someone took it down", "app", ()),
    "form.publish": ("A form was published, or a new version of it", "form", ("code",)),
    "form.share": ("A form was opened to people outside the team, or closed again", "form", ("shared",)),
    "form.approve": ("Someone allowed a form to see more than its author", "form", ()),
    "form.open": ("Someone opened a form", "form", ()),
    "form.ask": ("Someone asked for its report, with these choices", "form", ("run", "choices")),
    "form.start": ("The report started", "form", ("run", "pack")),
    "form.end": ("The report ended", "form", ("run", "state")),
    "form.view": ("Someone opened their result", "form", ("run",)),
    "form.download": ("Someone downloaded a file from their result", "form", ("run", "file")),
    "form.take-down": ("A form was taken down", "form", ()),
    "form.put-back": ("A form from a release was put back, after someone took it down", "form", ()),
    "release.send": ("A pipeline sent a release", "release", ("commit",)),
    "release.use": ("A release came into use", "release", ("commit",)),
    "release.approve": ("Someone approved a release", "release", ("commit",)),
    "release.reject": ("Someone rejected a release", "release", ("commit",)),
    "release.rollback": ("An earlier release came back into use", "release", ("commit",)),
    "sbom.make": ("Someone made a list of packages", "sbom", ()),
}

TRACEPARENT = re.compile(r"[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}(-.*)?")


class AuditError(Exception):
    pass


# --- Traces, in the way of W3C and OpenTelemetry ----------------------------------------------


def begin(traceparent: str | None = None, run: str = ""):
    """At the start of a request. Goes on with the caller's trace, or starts one. A run always has its own."""
    found = TRACEPARENT.fullmatch(traceparent or "")
    trace = found[1] if found and int(found[1], 16) and int(found[2], 16) else secrets.token_hex(16)
    logs.trace.set((trace_of_run(run) if run else trace, secrets.token_hex(8)))


def in_run(run: str):
    """This request belongs to a job's run, whatever trace it came with."""
    logs.trace.set((trace_of_run(run), (logs.trace.get() or ("", secrets.token_hex(8)))[1]))


def trace_of_run(run: str) -> str:
    """The same for everyone who knows the run, so nobody has to pass it on, and its code can't change it."""
    return hashlib.sha256(f"statsforge run {run}".encode()).hexdigest()[:32]


def traceparent() -> str:
    """For a request to another part of Statsforge."""
    trace, span = logs.trace.get() or (secrets.token_hex(16), secrets.token_hex(8))
    return f"00-{trace}-{span}-01"


# --- Records ----------------------------------------------------------------------------------


class _Log:
    def __init__(self):
        self.file: WatchedFileHandler | None = None
        self._count, self._lock, self._broken = itertools.count(1), threading.Lock(), False

    def write(self, record: dict):
        # The number and the line belong together, or a line could seem lost that only came later.
        with self._lock:
            record["attributes"]["statsforge.record.sequence"] = next(self._count)
            line = json.dumps(record, ensure_ascii=False)
            whole = self._to(sys.stdout, line if logs.as_json() else _for_people(record))
            if self.file is not None:
                whole = self._to_file(line) and whole
            self._broken = self._broken and not whole

    def _to_file(self, line: str) -> bool:
        try:
            self.file.reopenIfNeeded()  # after something like logrotate has moved it
        except OSError as error:
            return self._problem(error)
        return self._to(self.file.stream, line)

    def _to(self, stream, line: str) -> bool:
        try:
            stream.write(f"{line}\n")
            stream.flush()
        except (AttributeError, OSError, ValueError) as error:
            return self._problem(error)
        return True

    def _problem(self, error: Exception) -> bool:
        """Work goes on. The missing numbers show later which records were lost."""
        if not self._broken:
            log.error("Audit records can't be written: %s", error)
        self._broken = True
        return False


_log = _Log()


def start(settings, service: str):
    """Once, when a process starts. A folder that can't be written to is a mistake that someone has to see."""
    if folder := settings.audit.get("folder"):
        try:
            Path(folder).mkdir(parents=True, exist_ok=True, mode=0o750)
            _log.file = WatchedFileHandler(Path(folder) / f"{service}.jsonl", encoding="utf-8")
        except OSError as error:
            raise AuditError(f"audit.folder: can't write there: {error}") from None
    write("service.start", SYSTEM, target=service, settings=settings.fingerprint)


def write(
    event: str,
    actor: str,
    team: str = "",
    *,
    target: str = "",
    session: str = "",
    result: str = SUCCESS,
    reason: str = "",
    run: str = "",
    address: str = "",
    **details,
):
    """``run`` puts the record in the trace of a job's run. It is also a detail where the event has one."""
    if event not in EVENTS:
        log.error("There is no audit event called %r, so it was written without its details", event)
    _, kind, known = EVENTS.get(event, ("", "", ()))
    if run and "run" in known:
        details["run"] = run
    if unknown := set(details) - set(known):
        log.error("The audit event %s can't have %s, so that was left out", event, ", ".join(sorted(unknown)))
    trace, span = logs.trace.get() or (secrets.token_hex(16), secrets.token_hex(8))
    about = {
        "user.name": actor,
        "client.address": address,
        "statsforge.actor.type": _type(actor),
        "statsforge.result": result,
        "statsforge.reason": reason,
        "statsforge.team": team,
        "statsforge.session": session,
        "statsforge.target.type": kind if target else "",
        "statsforge.target.name": target,
        **{f"statsforge.{name}": details[name] for name in known if name in details},
        "statsforge.record.id": str(uuid.uuid4()),
    }
    severity = SEVERITY[result]
    body = f"{actor or 'someone unknown'}: {event} {target}".rstrip()
    record = {
        "timestamp": logs.moment(),
        "severity_text": severity,
        "severity_number": logs.SEVERITY[severity],
        "event_name": f"statsforge.{event}",
        "body": _plain(body if result == SUCCESS else f"{body} {result}{f'. {reason}' if reason else ''}"),
        "trace_id": trace_of_run(run) if run else trace,
        "span_id": span,
        "trace_flags": "01",
        "scope": SCOPE,
        "resource": logs.resource,
        "attributes": {name: _plain(value) for name, value in about.items() if value not in (None, "", [], ())},
    }
    _log.write(record)


def log_request(handler, usual):
    """JupyterHub calls this at the end of every request. It sees what was refused anywhere in the hub."""
    usual(handler)
    status = handler.get_status()
    if status not in (401, 403) or getattr(handler, "audited", False):
        return
    if not getattr(handler, "traced", False):
        begin(handler.request.headers.get("traceparent"))
    user = getattr(handler, "_jupyterhub_user", None)
    write(
        "request.refused",
        getattr(user, "name", "") or "",
        getattr(handler, "asked_team", ""),
        target=f"{handler.request.method} {handler.request.path}",
        result=REFUSED,
        reason=getattr(handler, "why_refused", ""),
        address=handler.request.remote_ip or "",
        status=status,
        claimed=getattr(handler, "claimed", ""),
    )


def _for_people(record: dict) -> str:
    """For a log in plain text. What is in the sentence already isn't said twice."""
    said = ("user.name", "statsforge.target", "statsforge.result", "statsforge.reason", "statsforge.record", "client.")
    about = [f"{name.rpartition('.')[2]}={value}" for name, value in record["attributes"].items()]
    about = [text for text, name in zip(about, record["attributes"], strict=True) if not name.startswith(said)]
    return f"{record['timestamp']} audit {record['severity_text']} {record['body']} ({', '.join(about)})"


def _type(name: str) -> str:
    if not name:
        return "unknown"
    if name == SYSTEM:
        return "system"
    return next((kind for start, kind in ACTORS.items() if name.startswith(start)), "person")


def _plain(value):
    if isinstance(value, bool | int | float):
        return value
    if isinstance(value, list | tuple | set | frozenset):
        found = sorted(value) if isinstance(value, set | frozenset) else list(value)
        return [_plain(str(one)) for one in found[:MOST]]
    text = str(value)
    return text if len(text) <= LONGEST else f"{text[:LONGEST]}..."
