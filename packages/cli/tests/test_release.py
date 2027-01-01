"""`statsforge release`, with a real repository and a stand-in for the hub."""

import base64
import importlib.util
import io
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
from statsforge import job, release
from statsforge.main import main

spec = importlib.util.spec_from_file_location("job_tests", Path(__file__).with_name("test_job.py"))
others = importlib.util.module_from_spec(spec)
spec.loader.exec_module(others)

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs Git")

MANIFEST = 'name = "reports"\n[jobs.load]\nfile = "load.py"\n[environments.uat.jobs.load]\nretries = 1\n'
ABOUT = {"added": ["load"], "changed": [], "same": [], "removed": []}
LIVE = {"id": "ab1", "release": "reports 1 (abc)", "state": "live", "about": ABOUT}


@pytest.fixture
def repository(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(job.time, "sleep", lambda seconds: None)
    folder = tmp_path / "work" / "reports"
    folder.mkdir(parents=True)
    (folder / release.MANIFEST).write_text(MANIFEST)
    (folder / "load.py").write_text("print(1)")
    (folder.parent / "elsewhere.txt").write_text("not part of it")

    def git(*command):
        subprocess.run(["git", "-C", str(folder.parent), *command], check=True, capture_output=True)

    git("init", "-q")
    for name, value in (("user.name", "Ana"), ("user.email", "ana@example.com"), ("commit.gpgsign", "false")):
        git("config", name, value)
    git("remote", "add", "origin", "https://token:s3cret@git.example.com/team/reports.git")
    git("add", ".")
    git("commit", "-qm", "first")
    return folder


def push(hub, folder, *more):
    signed = ["--url", hub.url, "--client-id", "ci", "--secret-file", str(folder.parent.parent / "secret")]
    (folder.parent.parent / "secret").write_text("x")
    return main(["release", "push", "retail/fraud", str(folder), "--to", "uat", *signed, *more])


def test_it_sends_exactly_the_commit(repository, capsys):
    hub = others.Hub((201, LIVE))
    assert push(hub, repository, "--label", "v1") == 0
    said = capsys.readouterr().out
    assert "Sent reports 1 (abc) to uat" in said and "added: load" in said and "It is in use." in said
    method, path, _, body = hub.got[0]
    sent = json.loads(body)
    assert (method, path) == ("POST", "/hub/api/statsforge/teams/retail/fraud/releases")
    assert (sent["environment"], sent["version"], sent["author"]) == ("uat", "v1", "ana@example.com")
    assert len(sent["commit"]) == 40 and sent["source"] == "https://git.example.com/team/reports.git"
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(sent["bundle"]))) as archive:
        names = {Path(name).as_posix() for name in archive.getnames()} - {"."}
    assert names == {release.MANIFEST, "load.py"}


def test_files_that_are_not_committed_stop_it(repository, capsys):
    hub = others.Hub((201, LIVE))
    (repository / "load.py").write_text("print(2)")
    assert push(hub, repository) == job.REFUSED and hub.got == []
    assert "aren't committed" in capsys.readouterr().err


def test_waiting_for_someone_to_approve_it(repository, capsys):
    waits = LIVE | {"state": "waiting"}
    assert push(others.Hub((201, waits)), repository) == 0
    assert "Someone has to approve it" in capsys.readouterr().out
    hub = others.Hub((201, waits), (200, waits), (200, LIVE))
    assert push(hub, repository, "--wait", "1") == 0 and hub.got[-1][1].endswith("/releases/ab1")
    rejected = LIVE | {"state": "rejected"}
    assert push(others.Hub((201, waits), (200, rejected)), repository, "--wait", "1") == job.FAILED
    assert push(others.Hub((201, waits)), repository, "--wait", "0.0000001") == job.TOO_LONG


def test_it_can_only_say_what_would_change(repository, capsys):
    hub = others.Hub((200, {"state": "checked", "about": ABOUT, "name": "reports"}))
    assert push(hub, repository, "--check") == 0 and json.loads(hub.got[0][3])["check"] is True
    assert "This would change in uat" in capsys.readouterr().out


def test_statsforge_says_no(repository, capsys):
    hub = others.Hub((409, {"message": "This is 'prod', and the release is meant for 'uat'."}))
    assert push(hub, repository) == job.REFUSED and "This is 'prod'" in capsys.readouterr().err


def test_a_check_for_pull_requests_needs_nothing_else(repository, capsys):
    file = repository / release.MANIFEST
    assert main(["release", "check", str(repository)]) == 0 and "1 job: load" in capsys.readouterr().out
    for text, message in (
        ("name = 1", "needs a name"),
        ("name = ", "statsforge-jobs.toml:"),
        (MANIFEST.replace("load.py", "gone.py"), "no file 'gone.py'"),
        (MANIFEST.replace("uat.jobs.load", "uat.jobs.lode"), "changes lode"),
        (MANIFEST + '[apps.load]\nfile = "load.py"\n', "can't be a job and an app"),
        (MANIFEST + '[apps.explore]\nfile = "gone.py"\n', "explore: there is no file 'gone.py'"),
        (MANIFEST + "[environments.uat.apps.explore]\nshare = true\n", "changes explore, which isn't an app"),
    ):
        file.write_text(text)
        assert main(["release", "check", str(repository)]) == job.REFUSED
        assert message in capsys.readouterr().err


def test_a_repository_can_hold_apps_alone(repository, capsys):
    (repository / release.MANIFEST).write_text('name = "reports"\n[apps.explore]\nfile = "load.py"\n')
    assert main(["release", "check", str(repository)]) == 0
    assert capsys.readouterr().out.strip() == "statsforge-jobs.toml has 1 app: explore"


def test_going_back(repository, capsys):
    hub = others.Hub((200, LIVE))
    signed = ["--url", hub.url, "--client-id", "ci", "--secret-file", str(repository / "load.py")]
    assert main(["release", "rollback", "retail/fraud", "reports", "--number", "3", *signed]) == 0
    assert hub.got[0][1].endswith("/releases/reports/rollback") and json.loads(hub.got[0][3]) == {"number": 3}
    assert "In use now: reports 1 (abc)" in capsys.readouterr().out
