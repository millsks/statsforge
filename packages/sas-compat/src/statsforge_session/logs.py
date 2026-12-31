"""The log of a session as one line of JSON each, with the same fields as the hub's. It uses only Python itself."""

import json
import logging
import os
import re
import socket
import sys
import time
import traceback
from datetime import UTC, datetime
from importlib import metadata

FORMAT = "STATSFORGE_LOGS"  # json or text, from the hub
SEVERITY = {"DEBUG": ("DEBUG", 5), "INFO": ("INFO", 9), "WARNING": ("WARN", 13), "ERROR": ("ERROR", 17)}
SEVERITY["CRITICAL"] = "FATAL", 21
COLOR = re.compile(r"\x1b\[[0-9;]*m")


def command(given: list[str], environment) -> list[str]:
    """What to run in place of ``jupyterhub-singleuser``, to have its log like the hub's."""
    return [sys.executable, "-m", __name__, *given] if environment.get(FORMAT) == "json" else given


def main(arguments: list[str]):
    """Start JupyterLab with another formatter for it and its add-ons. They write before they have read any setting."""
    from jupyterhub.singleuser import main as start
    from traitlets.config import Application

    usual = Application.get_default_logging_config

    def ours(self):
        config = usual(self)
        config["formatters"]["console"]["class"] = "statsforge_session.logs.JsonFormatter"
        return config

    Application.get_default_logging_config = ours
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.WARNING, handlers=[handler])  # for everything that isn't one of those
    logging.captureWarnings(True)
    sys.argv = arguments
    start()


class JsonFormatter(logging.Formatter):
    def __init__(self, *_, **__):
        super().__init__()
        host, given = socket.gethostname(), os.environ
        self.resource = {
            "service.namespace": "statsforge",
            "service.name": "session",
            "service.version": metadata.version("statsforge-sas"),
            "service.instance.id": f"{host}-{os.getpid()}-{int(time.time())}",
            "deployment.environment.name": given.get("STATSFORGE_ENVIRONMENT", ""),
            "host.name": host,
        }
        names = {"user.name": "JUPYTERHUB_USER", "statsforge.team": "STATSFORGE_TEAM"}
        names["statsforge.session"] = "JUPYTERHUB_SERVER_NAME"
        self.about = {name: given[variable] for name, variable in names.items() if given.get(variable)}

    def format(self, record: logging.LogRecord) -> str:
        text, number = SEVERITY.get(record.levelname, SEVERITY["INFO"])
        try:
            body = record.getMessage()
        except TypeError, ValueError:  # a mistake in some package's own message
            body = str(record.msg)
        about = self.about | {"code.file.path": record.pathname, "code.line.number": record.lineno}
        if record.exc_info and record.exc_info[0]:
            kind, error, _ = record.exc_info
            about |= {"exception.type": kind.__qualname__, "exception.message": str(error)}
            about["exception.stacktrace"] = "".join(traceback.format_exception(*record.exc_info))
        when = datetime.fromtimestamp(record.created, UTC).replace(tzinfo=None)
        line = {
            "timestamp": f"{when.isoformat(timespec='milliseconds')}Z",
            "severity_text": text,
            "severity_number": number,
            "body": COLOR.sub("", body),
            "scope": {"name": record.name},
            "resource": self.resource,
            "attributes": about,
        }
        return json.dumps(line, ensure_ascii=False)


if __name__ == "__main__":
    main(sys.argv[1:])
