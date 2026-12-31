"""SBOMs, made by the real pixi-sbom, with pretend vulnerability databases."""

import asyncio
import http.server
import io
import json
import re
import shutil
import tarfile
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")

from statsforge_hub import history, inventory, sbom_api
from statsforge_hub.history import HistoryStore
from statsforge_hub.job_store import JobStore
from statsforge_hub.package_lists import packages_of, this_platform
from statsforge_hub.releases_api import SendRelease
from statsforge_hub.sbom import SbomError, Sboms
from statsforge_hub.settings import SettingsError, load_settings

ROOT = Path(__file__).parents[3]
FRAUD = "retail-banking/fraud-analytics"
CHANNEL = "https://conda.anaconda.org/conda-forge"
LOCK = f"""version: 6
environments:
  default:
    channels:
    - url: {CHANNEL}/
    packages:
      {this_platform()}:
      - conda: {CHANNEL}/noarch/urllib3-1.26.4-pyhd8ed1ab_0.conda
      - conda: {CHANNEL}/noarch/tzdata-2026a-h1_0.conda
      - pypi: https://files.pythonhosted.org/packages/xx/pillow-9.5.0-py3-none-any.whl
packages:
- conda: {CHANNEL}/noarch/urllib3-1.26.4-pyhd8ed1ab_0.conda
  sha256: {"a" * 64}
- conda: {CHANNEL}/noarch/tzdata-2026a-h1_0.conda
  sha256: {"b" * 64}
- pypi: https://files.pythonhosted.org/packages/xx/pillow-9.5.0-py3-none-any.whl
  name: pillow
  version: 9.5.0
  sha256: {"c" * 64}
""".encode()
INSTALLED = json.dumps(
    {
        "conda": [
            {
                **{"name": "urllib3", "version": "1.26.4", "build": "pyhd8ed1ab_0", "build_number": 0},
                **{"subdir": "noarch", "fn": "urllib3-1.26.4-pyhd8ed1ab_0.conda", "sha256": "1" * 64},
                **{"url": f"{CHANNEL}/noarch/urllib3-1.26.4-pyhd8ed1ab_0.conda", "channel": CHANNEL, "depends": []},
            }
        ],
        "pypi": [{"name": "pillow", "version": "9.5.0"}, {"name": "../../up", "version": "1"}],
    }
).encode()
KNOWN = {
    "pillow": {"id": "GHSA-aaaa-bbbb-cccc", "aliases": ["CVE-2023-4863"], "summary": "A picture can run code"},
    "urllib3": {"id": "GHSA-dddd-eeee-ffff", "aliases": ["CVE-2021-1111"], "summary": "Slow"},
}


class Databases(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _answer(self, content):
        content = json.dumps(content).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        results = []
        for query in asked["queries"]:
            name = re.search(r"pkg:pypi/([a-z0-9-]+)", query["package"]["purl"])
            known = KNOWN.get(name[1]) if name else None
            results.append({"vulns": [{"id": known["id"], "modified": "2026-01-01T00:00:00Z"}]} if known else {})
        self._answer({"results": results})

    def do_GET(self):
        if self.path == "/kev":
            entry = {"cveID": "CVE-2023-4863", "dateAdded": "2023-09-13", "dueDate": "2023-10-04"}
            entry |= {"vulnerabilityName": "x", "requiredAction": "Update", "knownRansomwareCampaignUse": "Unknown"}
            self._answer({"catalogVersion": "1", "count": 1, "vulnerabilities": [entry]})
        elif self.path == "/mapping":
            self._answer({"urllib3": "urllib3", "tzdata": None})
        else:
            name, known = next((n, one) for n, one in KNOWN.items() if self.path.endswith(one["id"]))
            package = {"ecosystem": "PyPI", "name": name}
            fixed = [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "10.0.1"}]}]
            more = {"modified": "2026-01-01T00:00:00Z", "affected": [{"package": package, "ranges": fixed}]}
            self._answer(known | more | {"database_specific": {"severity": "HIGH"}})

    def log_message(self, *_):
        pass


@contextmanager
def databases(port: int = 0):
    """The settings that lead to them."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Databases)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    there = f"http://127.0.0.1:{server.server_port}"
    yield {"releases": "warn", "osv_url": there, "kev_url": f"{there}/kev", "mapping_url": f"{there}/mapping"}
    server.shutdown()
    server.server_close()


@pytest.fixture
def options(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))  # pixi-sbom's saved answers go there
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    with databases() as found:
        yield found


def make(options, content, *more, **others):
    return asyncio.run(Sboms(options).make(content, *more, **others))


@pytest.mark.parametrize("content", [LOCK, INSTALLED])
def test_a_document_and_what_is_known_today(options, content):
    made = make(options, content, "fraud daily", "run 1")
    named = {one["name"]: one["version"] for one in made.document["components"]}
    assert named["pillow"] == "9.5.0" and named["urllib3"] == "1.26.4" and len(named) == 2 + (content == LOCK)
    assert made.document["metadata"]["component"]["name"] == "fraud daily" and not made.checked
    assert "vulnerabilities" not in made.document
    made = make(options, content, "fraud daily", check=True)
    first, second = made.findings
    assert (first["package"], first["id"], first["exploited"]) == ("pillow", "CVE-2023-4863", True)
    assert (second["package"], second["exploited"], second["severity"]) == ("urllib3", False, "high")
    assert made.not_covered == (content == LOCK)  # tzdata isn't a Python package
    assert first["advice"]


def test_the_other_format(options):
    assert make(options, LOCK, "x", kind="spdx").document["spdxVersion"] == "SPDX-2.3"
    with pytest.raises(SbomError, match="Only cyclonedx"):
        make(options, LOCK, "x", kind="spdx", check=True)


@pytest.mark.parametrize(
    ("content", "more", "message"),
    [
        (b"nothing", {}, "can't be read|can be read"),
        (b"{}", {}, "can be read"),
        (LOCK, {"environment": "other"}, "no environment 'other'. It has default"),
        (LOCK.replace(this_platform().encode(), b"plan-9"), {}, "has nothing for"),
        (LOCK, {"kind": "excel"}, "cyclonedx or spdx"),
    ],
)
def test_what_is_refused(options, content, more, message):
    with pytest.raises(SbomError, match=message):
        make(options, content, "x", **more)


def test_a_database_that_is_away(options):
    with pytest.raises(SbomError, match="cannot query OSV"):
        make(options | {"osv_url": "http://127.0.0.1:9"}, LOCK, "x", check=True)
    assert make(options | {"osv_url": "http://127.0.0.1:9"}, LOCK, "x").document["components"]


def test_the_program_gets_no_secrets(options, tmp_path, monkeypatch):
    program = tmp_path / "pixi-sbom"
    program.write_text(f"#!/bin/sh\nenv > {tmp_path}/seen\nexit 3\n")
    program.chmod(0o755)
    monkeypatch.setattr("statsforge_hub.sbom.program", lambda: str(program))
    monkeypatch.setenv("CONFIGPROXY_AUTH_TOKEN", "hush")
    with pytest.raises(SbomError, match="ended with 3"):
        make(options, LOCK, "x")
    assert "hush" not in (tmp_path / "seen").read_text()


def bundle(**files) -> bytes:
    sink = io.BytesIO()
    with tarfile.open(fileobj=sink, mode="w:gz") as archive:
        for name, content in files.items():
            about = tarfile.TarInfo(name)
            about.size = len(content)
            archive.addfile(about, io.BytesIO(content))
    return sink.getvalue()


def test_what_a_release_brings(options, tmp_path):
    sent = bundle(**{"models/pixi.lock": LOCK})
    jobs = {"a": {"project": "models"}, "b": {"project": "models"}, "c": {"project": ""}}
    (warning,), problems = asyncio.run(sbom_api.look_at_release(Sboms(options), sent, jobs))
    assert warning.startswith("pillow 9.5.0 has a vulnerability that is known to be exploited: CVE-2023-4863.")
    assert not problems
    for saved in tmp_path.glob("statsforge-sbom-cache-*"):
        shutil.rmtree(saved)
    away = Sboms(options | {"osv_url": "http://127.0.0.1:9", "kev_url": "http://127.0.0.1:9"})
    warnings, (problem,) = asyncio.run(sbom_api.look_at_release(away, sent, jobs))
    assert not warnings and problem.startswith("models/pixi.lock couldn't be checked")
    assert asyncio.run(sbom_api.look_at_release(away, sent, {"c": {"project": ""}})) == ([], [])


@pytest.mark.parametrize(("mode", "warned", "refused"), [("off", 0, 0), ("warn", 1, 0), ("refuse", 1, 1)])
def test_what_happens_to_a_release(options, mode, warned, refused):
    handler = SimpleNamespace(sboms=Sboms(options))
    handler.scheduler = SimpleNamespace(settings=SimpleNamespace(vulnerabilities=options | {"releases": mode}))
    found = SimpleNamespace(jobs={"a": {"project": "models"}}, about={})
    why = asyncio.run(SendRelease.look_at_packages(handler, bundle(**{"models/pixi.lock": LOCK}), found))
    assert len(found.about.get("warnings", [])) == warned and len(why) == refused


def test_packages_for_the_whole_repository():
    assert sbom_api.locks_in(bundle(**{"pixi.lock": LOCK}), [".", ""]) == {".": LOCK}


def test_names_and_versions():
    assert [(one["name"], one["version"]) for one in packages_of(LOCK)] == [
        ("tzdata", "2026a"),
        ("urllib3", "1.26.4"),
        ("pillow", "9.5.0"),
    ]
    assert {one["name"] for one in packages_of(INSTALLED)} == {"urllib3", "pillow", "../../up"}


@pytest.fixture
def stores(tmp_path):
    settings = load_settings(ROOT / "statsforge.toml")
    address = f"sqlite:///{tmp_path}/hub.sqlite"
    found = HistoryStore(address, settings), JobStore(address)
    yield settings, *found
    for one in found:
        one.engine.dispose()


def ran(store, name, job, content):
    empty = dict.fromkeys(("release", "commit", "source", "code_hash", "lock_hash", "pack", "image", "platform"), "")
    about = {"id": name, "team": FRAUD, "person": "job:x", "kind": "job", "job": job, "file": "", "about": "{}"}
    store.add(empty | about, [])
    store.used_packages(name, content)


def test_who_used_a_package(stores, options, capsys):
    settings, store, jobs = stores
    for number in range(3):
        ran(store, f"{number}", "daily", LOCK)
    ran(store, "3", "weekly", INSTALLED)
    ran(store, "4", "odd", b"nothing useful")
    store.used_packages("3", LOCK)  # too late, because the job's own code runs by now
    assert store.packages_of(store.maker("3")["packages"]) == INSTALLED and store.maker("4")["packages"] == ""
    assert {(one["job"], one["runs"]) for one in store.who_used("pillow")} == {("daily", 3), ("weekly", 1)}
    assert store.who_used("tzdata", "2026a")[0]["job"] == "daily" and store.who_used("tzdata", "1") == []
    with store.engine.connect() as connection:
        assert len(connection.execute(history.PACKAGE_SETS.select()).all()) == 2

    out = io.StringIO()
    assert inventory.uses(store, "pillow==9.5.0", out) == 0 and out.getvalue().count("\n") == 3
    found = inventory.Inventory(settings, store, jobs, 90)
    found._pack = lambda pack: b""
    out = io.StringIO()
    assert inventory.check(found, Sboms(options), False, out) == inventory.EXPLOITED, found.problems
    (line,) = out.getvalue().splitlines()[1:]
    assert line.startswith("yes\tcritical\tpillow\t9.5.0\tCVE-2023-4863\t" + FRAUD) and "daily" in line
    out = io.StringIO()
    inventory.check(found, Sboms(options), True, out)
    assert "urllib3" in out.getvalue()
    sink = io.BytesIO()
    assert inventory.write_sboms(found, Sboms(options), "cyclonedx", sink) == 0
    with tarfile.open(fileobj=io.BytesIO(sink.getvalue())) as archive:
        names = archive.getnames()
    assert len(names) == 2 and all(name.startswith(f"runs/{FRAUD}/") and name.endswith(".cdx.json") for name in names)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('releases = "stop"', "off, warn or refuse"),
        ('osv = "x"', "unknown setting osv"),
        ('kev_url = "here"', "use a full address"),
    ],
)
def test_settings_that_are_wrong(text, message, tmp_path):
    content = (ROOT / "statsforge.toml").read_text()
    content = content.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    (tmp_path / "statsforge.toml").write_text(f"{content}\n[vulnerabilities]\n{text}\n")
    with pytest.raises(SettingsError, match=message):
        load_settings(tmp_path / "statsforge.toml")
