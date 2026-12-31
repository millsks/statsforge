"""How every part of Statsforge writes its log: as plain text for a person, or as one line of JSON for a collector.

The settings decide, and by default only a copy on someone's own computer uses text. Both kinds of JSON, these lines and
the audit records, have the fields of OpenTelemetry's log data model. See docs/guides/logs.md.

    python -m statsforge_hub.logs proxy configurable-http-proxy ...

runs a program that can only write text, and passes on what it says in the same format. Sessions have a formatter of
their own, in ``statsforge_session.logs``, because this package isn't there.
"""

import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import time
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version

TEXT, JSON = "text", "json"
AS_TEXT = "%(asctime)s %(name)s %(levelname)s %(message)s"
# OpenTelemetry's numbers.
SEVERITY = {"DEBUG": 5, "INFO": 9, "WARN": 13, "ERROR": 17, "FATAL": 21}
OURS = {"WARNING": "WARN", "CRITICAL": "FATAL", "NOTSET": "INFO"}
COLOR = re.compile(r"\x1b\[[0-9;]*m")
PROXY_LINE = re.compile(r"\S+ \[ConfigProxy\] (\w+): (.*)")

trace: ContextVar[tuple[str, str] | None] = ContextVar("statsforge_trace", default=None)
_host = socket.gethostname()
try:
    _version = version("statsforge-hub")
except PackageNotFoundError:  # going back to an earlier version runs this code with that one's Python
    _version = ""
resource = {
    "service.namespace": "statsforge",
    "service.name": "",
    "service.version": _version,
    "service.instance.id": f"{_host}-{os.getpid()}-{int(time.time())}",
    "deployment.environment.name": "",
    "host.name": _host,
}
_format = TEXT


def as_json() -> bool:
    return _format == JSON


def moment(seconds: float | None = None) -> str:
    when = datetime.now(UTC) if seconds is None else datetime.fromtimestamp(seconds, UTC)
    return f"{when.replace(tzinfo=None).isoformat(timespec='milliseconds')}Z"


def line(severity: str, body: str, scope: str, attributes: dict, seconds: float | None = None) -> str:
    found, ids = trace.get(), {}
    if found:
        ids = {"trace_id": found[0], "span_id": found[1], "trace_flags": "01"}
    record = {
        "timestamp": moment(seconds),
        "severity_text": severity,
        "severity_number": SEVERITY[severity],
        "body": body,
        **ids,
        "scope": {"name": scope},
        "resource": resource,
        "attributes": attributes,
    }
    return json.dumps(record, ensure_ascii=False)


class JsonFormatter(logging.Formatter):
    def __init__(self, *_, **__):
        """JupyterHub gives the format of its text, which doesn't matter here."""
        super().__init__()

    def format(self, record: logging.LogRecord) -> str:
        severity = OURS.get(record.levelname, record.levelname)
        try:
            body = record.getMessage()
        except TypeError, ValueError:  # a mistake in some package's own message
            body = str(record.msg)
        about = {"code.file.path": record.pathname, "code.line.number": record.lineno}
        if record.exc_info and record.exc_info[0]:
            kind, error, _ = record.exc_info
            about |= {"exception.type": kind.__qualname__, "exception.message": str(error)}
            about["exception.stacktrace"] = "".join(traceback.format_exception(*record.exc_info))
        severity = severity if severity in SEVERITY else "INFO"
        return line(severity, COLOR.sub("", body), record.name, about, record.created)


def setup(settings, service: str):
    """Once, before anything is logged. Returns nothing, and works for every logger that has no handler of its own."""
    global _format
    _format = settings.logs["format"]
    resource.update({"service.name": service, "deployment.environment.name": settings.hub["environment"]})
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter() if as_json() else logging.Formatter(AS_TEXT))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    if as_json():
        logging.captureWarnings(True)
        sys.excepthook = _last_words


def _last_words(kind, error, where):
    if issubclass(kind, KeyboardInterrupt):
        return
    logging.getLogger("statsforge").critical("Statsforge stopped: %s", error, exc_info=(kind, error, where))


def say(message: str):
    """Something that a person at the keyboard reads, and that belongs in the log otherwise."""
    if as_json():
        logging.getLogger("statsforge").info(message)
    else:
        print(message, flush=True)


def stop(message: str):
    """End with this as the reason."""
    if as_json():
        logging.getLogger("statsforge").critical(message)
        raise SystemExit(1)
    raise SystemExit(message)


# --- Programs that can only write text --------------------------------------------------------


def translate(text: str, before: str = "INFO") -> tuple[str, str]:
    """The severity and message of a line from the proxy. A longer message keeps the severity that it began with."""
    text = COLOR.sub("", text).rstrip()
    found = PROXY_LINE.fullmatch(text)
    if not found:
        return before, text
    severity = found[1].upper()
    return severity if severity in SEVERITY else "INFO", found[2]


def run(service: str, command: list[str]) -> int:
    process = subprocess.Popen(  # noqa: S603
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, bufsize=0
    )
    for name in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(name, lambda number, _: process.send_signal(number))
    severity = "INFO"
    for raw in process.stdout:
        severity, body = translate(raw.decode(errors="replace"), severity)
        if body:
            print(line(severity, body, f"statsforge.{service}", {}), flush=True)
    code = process.wait()
    return code if code >= 0 else 128 - code


def main(arguments: list[str]) -> int:
    from .settings import load_settings

    service, *command = arguments
    settings = load_settings(os.environ["STATSFORGE_SETTINGS"])
    setup(settings, service)
    if not as_json():
        os.execvp(command[0], command)  # noqa: S606
    return run(service, command)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
