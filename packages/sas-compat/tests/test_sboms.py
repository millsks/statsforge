"""What a session says about its own packages, and what people see of an SBOM."""

import base64
import json
import sys

import pytest
from statsforge_sas import sboms
from statsforge_sas.installed import installed
from statsforge_sas.jobs import JobError

FOUND = [
    {"package": "pillow", "version": "9.5.0", "id": "CVE-1", "exploited": True, "severity": "critical"},
    {"package": "urllib3", "version": "1.26.4", "id": "CVE-2", "exploited": False, "severity": "high"},
]
DOCUMENT = {"components": [{"name": "pillow", "version": "9.5.0", "purl": "pkg:pypi/pillow@9.5.0"}]}


def test_what_is_installed(tmp_path, monkeypatch):
    """Conda's own records, and whatever someone added in another way."""
    record = {"name": "pandas", "version": "1", "build": "x", "url": "https://me:hush@example.com/pandas-1-x.conda"}
    record |= {"files": ["lib/site-packages/pandas-1.dist-info/METADATA", "bin/secret-tool"]}
    (tmp_path / "conda-meta").mkdir()
    (tmp_path / "conda-meta/pandas-1-x.json").write_text(json.dumps(record))
    places = tmp_path / "lib/site-packages", tmp_path / "home"
    for place, name in zip(places, ("pandas", "cowsay"), strict=True):
        (place / f"{name}-1.dist-info").mkdir(parents=True)
        (place / f"{name}-1.dist-info/METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1\n")
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(sys, "path", [str(place) for place in places])
    found = json.loads(installed())
    assert found["pypi"] == [{"name": "cowsay", "version": "1"}]
    assert found["conda"][0]["url"] == "https://example.com/pandas-1-x.conda" and "files" not in found["conda"][0]
    assert installed() == installed()


@pytest.fixture
def hub(monkeypatch):
    asked = []

    class Answer:
        def json(self):
            checked = asked[-1]["check"]
            findings = [one | {"about": "", "advice": "Upgrade"} for one in FOUND] if checked else []
            return {"document": DOCUMENT, "findings": findings, "checked": checked, "not_covered": 3, "about": "it"}

    def ask(method, path, json):
        asked.append(json)
        return Answer()

    monkeypatch.setattr(sboms, "_ask", ask)
    return asked


def test_what_people_see(hub, tmp_path):
    made = sboms.sbom(run="0123", check=True)
    assert hub[-1]["run"] == "0123"
    assert "exploited: 1" in repr(made) and "pillow 9.5.0: CVE-1. Upgrade" in repr(made) and "CVE-2" not in repr(made)
    assert "3 packages, such as C libraries" in repr(made)
    assert list(made.packages["package"]) == ["pillow"] and len(made.vulnerabilities) == 2
    assert json.loads(made.save(tmp_path / "x.cdx.json").read_text()) == DOCUMENT
    assert '.save("sbom.cdx.json")' in repr(made) and ".packages" in repr(made)
    shown = made._repr_html_()
    assert "<td>pillow</td><td>9.5.0</td><td>pkg:pypi/pillow@9.5.0</td>" in shown
    made.document["components"].append({"name": "<b>x"})
    assert "<b>x" not in made._repr_html_() and "&lt;b&gt;x" in made._repr_html_()
    made.document["components"].pop()
    with pytest.raises(JobError, match="wasn't checked"):
        _ = sboms.sbom(run="0123").vulnerabilities


def test_what_is_sent(hub, tmp_path, monkeypatch):
    (tmp_path / "projects/churn").mkdir(parents=True)
    (tmp_path / "projects/churn/pixi.lock").write_text("version: 6")
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    sboms.sbom(project="churn")
    assert base64.b64decode(hub[-1]["lock"]) == b"version: 6" and hub[-1]["name"] == "churn"
    sboms.sbom()
    assert set(json.loads(base64.b64decode(hub[-1]["installed"]))) == {"conda", "pypi"}
    with pytest.raises(FileNotFoundError, match="no pixi.lock"):
        sboms.sbom(project="other")
    with pytest.raises(ValueError, match="Name a run, a release or a project"):
        sboms.sbom(run="1", project="churn")
