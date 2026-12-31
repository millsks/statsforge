"""Logs as JSON for collectors, and as text for people."""

import json
import logging
import os
import signal
import subprocess
import sys
import textwrap
import time
import warnings
from dataclasses import replace
from pathlib import Path

import pytest
from statsforge_hub import logs
from statsforge_hub.settings import SettingsError, load_settings

ROOT = Path(__file__).parents[3]
SETTINGS = load_settings(ROOT / "statsforge.toml")


@pytest.fixture
def setup(monkeypatch):
    """Put everything back that a process sets up once."""
    root, hook = logging.getLogger(), sys.excepthook
    handlers, level = root.handlers[:], root.level
    monkeypatch.setattr(logs, "_format", "text")
    monkeypatch.setattr(logs, "resource", dict(logs.resource))
    logs.trace.set(None)
    yield lambda kind: logs.setup(replace(SETTINGS, logs={"format": kind}), "hub")
    root.handlers[:], sys.excepthook = handlers, hook
    root.setLevel(level)
    logging.captureWarnings(False)


def test_json(setup, capsys):
    setup("json")
    logging.getLogger("statsforge.x").warning("%s left\n\x1b[31mnow\x1b[0m", 3)
    logs.trace.set(("a" * 32, "b" * 16))
    try:
        raise ValueError("no such thing")
    except ValueError:
        logging.getLogger("other.package").exception("It broke")
    warnings.warn("old", DeprecationWarning, stacklevel=1)
    first, second, *_ = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert (first["severity_text"], first["severity_number"], first["body"]) == ("WARN", 13, "3 left\nnow")
    assert first["scope"]["name"] == "statsforge.x" and "trace_id" not in first
    assert first["resource"]["service.name"] == "hub" and first["resource"]["deployment.environment.name"] == "dev"
    assert first["attributes"]["code.file.path"].endswith("test_logs.py")
    assert second["severity_text"] == "ERROR" and second["trace_id"] == "a" * 32
    assert second["attributes"]["exception.type"] == "ValueError"
    assert "no such thing" in second["attributes"]["exception.stacktrace"]


def test_text(setup, capsys):
    setup("text")
    logging.getLogger("statsforge.x").warning("three left")
    said = capsys.readouterr().err
    assert said.endswith("statsforge.x WARNING three left\n") and not said.startswith("{")


def test_the_end_of_a_process(setup, capsys):
    setup("text")
    with pytest.raises(SystemExit, match="No database"):
        logs.stop("No database")
    setup("json")
    with pytest.raises(SystemExit) as ended:
        logs.stop("No database")
    assert ended.value.code == 1
    sys.excepthook(ValueError, ValueError("oh"), None)
    first, second = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert first["severity_text"] == second["severity_text"] == "FATAL" and first["body"] == "No database"


def test_a_message_that_its_author_got_wrong(setup, capsys):
    setup("json")
    logging.getLogger("x").info("%d items", "three")
    assert json.loads(capsys.readouterr().err)["body"] == "%d items"


def test_who_gets_which():
    """Text only where sessions are ordinary processes on someone's own computer."""
    from statsforge_hub.settings import _logs

    assert _logs({}, {}) == {"format": "text"} and _logs({}, {"spawner": "local"}) == {"format": "text"}
    assert _logs({}, {"spawner": "kubernetes"}) == {"format": "json"}
    assert _logs({"format": "text"}, {"spawner": "kubernetes"}) == {"format": "text"}
    for wrong in ({"format": "xml"}, {"level": "debug"}):
        with pytest.raises(SettingsError, match="text or json"):
            _logs(wrong, {})


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (
            "2026-12-31T14:11:02.481Z [ConfigProxy] \x1b[32minfo\x1b[39m: Added /\n",
            ("INFO", "Added /"),
        ),
        ("2026-12-31T14:11:02.481Z [ConfigProxy] \x1b[31merror\x1b[39m: 503 GET /", ("ERROR", "503 GET /")),
        ("    at Object.x (y.js:1:2)", ("WARN", "    at Object.x (y.js:1:2)")),
    ],
)
def test_lines_of_the_proxy(text, found):
    assert logs.translate(text, "WARN") == found


@pytest.mark.skipif(sys.platform == "win32", reason="The proxy doesn't run there")
def test_a_program_that_writes_text(tmp_path):
    """It gets the signals, its own end is the end of all, and nothing it says is lost."""
    program = tmp_path / "program.py"
    program.write_text(
        textwrap.dedent("""
        import signal, sys, time
        def end(*_):
            print("2026 [ConfigProxy] warn: Terminated", flush=True)
            sys.exit(7)
        signal.signal(signal.SIGTERM, end)
        print("2026 [ConfigProxy] info: ready", flush=True)
        print("odd", file=sys.stderr, flush=True)
        time.sleep(60)
        """)
    )
    settings = tmp_path / "statsforge.toml"
    content = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    content = content.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    settings.write_text(f'{content}\n[logs]\nformat = "json"\n', encoding="utf-8")
    line = [sys.executable, "-m", "statsforge_hub.logs", "proxy", sys.executable, str(program)]
    process = subprocess.Popen(line, stdout=subprocess.PIPE, env=os.environ | {"STATSFORGE_SETTINGS": str(settings)})
    said = [json.loads(process.stdout.readline()) for _ in range(2)]
    process.send_signal(signal.SIGTERM)
    said.append(json.loads(process.stdout.readline()))
    assert process.wait(10) == 7
    assert [one["body"] for one in said] == ["ready", "odd", "Terminated"]
    assert [one["severity_text"] for one in said] == ["INFO", "INFO", "WARN"]
    assert said[0]["resource"]["service.name"] == "proxy" and said[0]["scope"]["name"] == "statsforge.proxy"
    settings.write_text(f'{content}\n[logs]\nformat = "text"\n', encoding="utf-8")
    process = subprocess.Popen(line, stdout=subprocess.PIPE, env=os.environ | {"STATSFORGE_SETTINGS": str(settings)})
    assert process.stdout.readline() == b"2026 [ConfigProxy] info: ready\n"
    time.sleep(0.1)
    process.terminate()
    assert process.wait(10) == 7


def test_sessions_use_the_same_fields(setup, monkeypatch):
    """Their package can't use the hub's, so this keeps the two alike."""
    session = pytest.importorskip("statsforge_session.logs")
    for name, value in {"JUPYTERHUB_USER": "ana", "STATSFORGE_TEAM": "a/b", "STATSFORGE_ENVIRONMENT": "dev"}.items():
        monkeypatch.setenv(name, value)
    setup("json")
    record = logging.LogRecord("x", logging.CRITICAL, "file.py", 3, "hello %s", ("you",), None)
    theirs, ours = (json.loads(kind().format(record)) for kind in (session.JsonFormatter, logs.JsonFormatter))
    assert list(theirs) == list(ours) and theirs["resource"].keys() == ours["resource"].keys()
    assert theirs["attributes"].pop("user.name") == "ana" and theirs["attributes"].pop("statsforge.team") == "a/b"
    for one in (theirs, ours):
        one.pop("resource")
    assert theirs == ours
    # Kernels and whatever else writes to a session's output.
    formatter, already = session.JsonFormatter(), b'{"timestamp": "x"}\n'
    assert session.translate(already, formatter) == already and session.translate(b"\n", formatter) == b""
    kernel = json.loads(session.translate(b"[IPKernelApp] WARNING | Kernel is running\n", formatter))
    assert (kernel["scope"]["name"], kernel["severity_text"], kernel["body"]) == (
        *("IPKernelApp", "WARN"),
        "Kernel is running",
    )
    other = json.loads(session.translate(b"\xffhi\n", formatter))
    assert (
        other["severity_text"] == "INFO"
        and other["body"].endswith("hi")
        and "code.file.path" not in other["attributes"]
    )
    command = ["jupyterhub-singleuser", "--x"]
    assert session.command(command, {}) == session.command(command, {"STATSFORGE_LOGS": "text"}) == command
    assert session.command(command, {"STATSFORGE_LOGS": "json"})[1:] == ["-m", "statsforge_session.logs", *command]
