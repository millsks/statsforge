"""Audit records: their format, their traces, and what never gets in."""

import json
import re
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from statsforge_hub import audit, logs
from statsforge_hub.settings import SettingsError, load_settings

ROOT = Path(__file__).parents[3]
SETTINGS = load_settings(ROOT / "statsforge.toml")


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(audit, "_log", audit._Log())
    monkeypatch.setattr(logs, "_format", "json")
    monkeypatch.setattr(logs, "resource", logs.resource | {"service.name": "hub", "deployment.environment.name": "dev"})
    logs.trace.set(None)


@pytest.fixture
def records(capsys):
    return lambda: [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_the_format(records):
    audit.start(SETTINGS, "hub")
    audit.write(
        "data.read",
        "ana",
        "retail/fraud",
        target="warehouse.alerts",
        session="s",
        rows=3,
        rules=["b"],
        address="10.0.0.1",
    )
    started, read = records()
    assert list(read) == [
        *("timestamp", "severity_text", "severity_number", "event_name", "body", "trace_id", "span_id"),
        *("trace_flags", "scope", "resource", "attributes"),
    ]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", read["timestamp"])
    assert (read["severity_text"], read["severity_number"]) == ("INFO", 9)
    assert re.fullmatch("[0-9a-f]{32}", read["trace_id"]) and re.fullmatch("[0-9a-f]{16}", read["span_id"])
    assert read["event_name"] == "statsforge.data.read" and read["body"] == "ana: data.read warehouse.alerts"
    assert read["resource"]["service.name"] == "hub" and read["resource"]["deployment.environment.name"] == "dev"
    about = read["attributes"]
    assert about.pop("statsforge.record.id") != started["attributes"]["statsforge.record.id"]
    assert about == {
        "user.name": "ana",
        "client.address": "10.0.0.1",
        "statsforge.actor.type": "person",
        "statsforge.result": "success",
        "statsforge.team": "retail/fraud",
        "statsforge.session": "s",
        "statsforge.target.type": "table",
        "statsforge.target.name": "warehouse.alerts",
        "statsforge.rows": 3,
        "statsforge.rules": ["b"],
        "statsforge.record.sequence": 2,
    }
    # Whoever changes the settings file shows here, because each start names its content.
    assert re.fullmatch("[0-9a-f]{64}", started["attributes"]["statsforge.settings"])


def test_refused_and_failed(records):
    audit.write("data.write", "ana", target="w.x", result=audit.REFUSED, reason="Only readers.")
    audit.write("job.end", audit.SYSTEM, target="daily", run="r1", state="failed", result=audit.FAILED)
    refused, failed = records()
    assert refused["severity_text"] == "WARN" and refused["body"] == "ana: data.write w.x refused. Only readers."
    assert failed["severity_number"] == 17 and failed["attributes"]["statsforge.actor.type"] == "system"


@pytest.mark.parametrize(
    ("name", "kind"),
    [("job:a:b", "job"), ("releaser:x", "pipeline"), ("scheduler:x", "scheduler"), ("ana", "person"), ("", "unknown")],
)
def test_who_it_was(records, name, kind):
    audit.write("sign-in", name)
    assert records()[0]["attributes"]["statsforge.actor.type"] == kind


def test_what_nobody_planned_is_left_out(records, caplog):
    audit.write("data.read", "ana", token="hush", rows=1)
    audit.write("something.new", "ana", secret="hush")
    said = records()
    assert "hush" not in json.dumps(said) and said[0]["attributes"]["statsforge.rows"] == 1 and len(said) == 2
    assert "can't have token" in caplog.text and "something.new" in caplog.text and "hush" not in caplog.text


def test_nobody_can_write_a_second_record_or_a_huge_one(records):
    audit.write("sign-in", 'eve\n{"event_name": "statsforge.sign-in"}', reason="x" * 10_000)
    audit.write("data.read", "ana", rules=[str(number) for number in range(1000)])
    first, second = records()
    assert "\n" in first["attributes"]["user.name"] and len(first["attributes"]["statsforge.reason"]) == 503
    assert len(second["attributes"]["statsforge.rules"]) == 50


def test_traces(records):
    trace, span = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"
    audit.begin(f"00-{trace}-{span}-01")
    audit.write("sign-in", "ana")
    assert audit.traceparent().startswith(f"00-{trace}-")
    for wrong in (None, "", "nonsense", f"00-{'0' * 32}-{span}-01", f"00-{trace}-{'0' * 16}-01"):
        audit.begin(wrong)
        audit.write("sign-in", "ana")
    audit.begin(f"00-{trace}-{span}-01")
    audit.in_run("abc")
    audit.write("data.read", "job:a:b")
    audit.write("job.end", audit.SYSTEM, run="abc")
    found = records()
    assert found[0]["trace_id"] == trace and found[0]["span_id"] != span  # it is part of the trace, with its own span
    assert len({one["trace_id"] for one in found[:6]}) == 6
    assert found[6]["trace_id"] == found[7]["trace_id"] == audit.trace_of_run("abc")


def test_files_for_a_computer_without_a_collector(records, tmp_path):
    settings = replace(SETTINGS, audit={"folder": str(tmp_path / "audit")})
    audit.start(settings, "hub")
    audit.write("sign-in", "ana")
    file = tmp_path / "audit/hub.jsonl"
    assert [json.loads(line) for line in file.read_text().splitlines()] == records()
    if sys.platform != "win32":  # an open file can't be moved there
        file.rename(tmp_path / "audit/hub.jsonl.1")  # as logrotate does
        audit.write("sign-out", "ana")
        assert json.loads(file.read_text())["attributes"]["statsforge.record.sequence"] == 3
    (tmp_path / "taken").write_text("")
    with pytest.raises(audit.AuditError, match="can't write there"):
        audit.start(replace(SETTINGS, audit={"folder": str(tmp_path / "taken/audit")}), "hub")


def test_work_goes_on_when_nothing_can_be_written(monkeypatch, caplog):
    class Full:
        def write(self, _):
            raise OSError("No space left on device")

    monkeypatch.setattr(sys, "stdout", Full())
    for _ in range(3):
        audit.write("sign-in", "ana")
    assert caplog.text.count("can't be written: No space left") == 1  # and not once for each
    monkeypatch.undo()


def test_plain_text_for_people(capsys, monkeypatch, tmp_path):
    """On someone's own computer. A file still has everything, because only a program reads that."""
    monkeypatch.setattr(logs, "_format", "text")
    audit.start(replace(SETTINGS, audit={"folder": str(tmp_path)}), "hub")
    audit.write("data.read", "ana", "retail/fraud", target="warehouse.alerts", rows=3)
    text = capsys.readouterr().out.splitlines()[-1]
    about = r"\(type=person, team=retail/fraud, rows=3\)"
    assert re.fullmatch(rf"\S+Z audit INFO ana: data.read warehouse.alerts {about}", text)
    assert json.loads((tmp_path / "hub.jsonl").read_text().splitlines()[-1])["attributes"]["statsforge.rows"] == 3


def test_what_the_hub_refuses(records):
    def handler(status, **more):
        request = SimpleNamespace(method="GET", path="/hub/api/users/ben", headers={}, remote_ip="10.0.0.1")
        return SimpleNamespace(get_status=lambda: status, request=request, **more)

    seen = []
    ana = SimpleNamespace(name="ana")
    for one in (handler(200), handler(403, _jupyterhub_user=ana), handler(403, audited=True), handler(401)):
        audit.log_request(one, seen.append)
    first, second = records()
    assert len(seen) == 4 and first["attributes"]["user.name"] == "ana"
    assert first["attributes"]["statsforge.target.name"] == "GET /hub/api/users/ben"
    assert second["attributes"]["statsforge.actor.type"] == "unknown"


@pytest.mark.parametrize("text", ['folder = ""', 'server = "splunk"', "folder = 1"])
def test_settings_that_are_wrong(text, tmp_path):
    content = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    content = content.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    (tmp_path / "statsforge.toml").write_text(f"{content}\n[audit]\n{text}\n", encoding="utf-8")
    with pytest.raises(SettingsError, match="audit: set only the folder"):
        load_settings(tmp_path / "statsforge.toml")


def test_the_guide_lists_every_event():
    """With what it means and all that it can hold."""
    rows = {}
    for line in (ROOT / "docs/guides/audit.md").read_text(encoding="utf-8").splitlines():
        if (found := re.fullmatch(r"\| `([a-z.-]+)` \| (.+) \| (.+) \|", line)) and found[1] in audit.EVENTS:
            rows[found[1]] = found[2], tuple(re.findall(r"`([a-z_]+)`", found[3]))
    assert rows == {name: (about, details) for name, (about, _, details) in audit.EVENTS.items()}
