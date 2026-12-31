"""The folder with the team's releases, as a session keeps it."""

import base64
import io
import json
import os
import sys
import tarfile

import pytest
from statsforge_sas import job_runner, jobs, releases

if sys.platform == "win32":
    pytest.skip("sessions don't run on Windows", allow_module_level=True)


def bundle(**files):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, text in files.items():
            member = tarfile.TarInfo(name.replace("__", "/").replace("_py", ".py"))
            member.size = len(text)
            archive.addfile(member, io.BytesIO(text.encode()))
    return stream.getvalue()


class Answer:
    def __init__(self, content):
        self.content = content

    def raise_for_status(self):
        pass

    def json(self):
        return self.content


@pytest.fixture
def hub(monkeypatch):
    """Change what is in use with ``hub[id] = name, state, files``."""
    found = {}

    def ask(method, path):
        _, _, one = path.partition("/")
        if one:
            return Answer({"bundle": base64.b64encode(found[one][2]).decode()})
        return Answer({"releases": [{"id": key, "name": n, "state": s} for key, (n, s, _) in found.items()]})

    monkeypatch.setattr(releases, "ask_hub", ask)
    return found


def files(folder):
    return {str(path.relative_to(folder)) for path in folder.rglob("*") if path.is_file()}


def test_a_new_release_replaces_the_folder(hub, tmp_path):
    folder = tmp_path / "releases"
    hub["r1"] = "reports", "live", bundle(old_py="1", lib__shared_py="1")
    hub["other"] = "scores", "live", bundle(score_py="1")
    hub["w"] = "reports", "waiting", bundle(secret_py="1")
    releases.update(folder)
    assert files(folder / "reports") == {"old.py", "lib/shared.py"} and files(folder / "scores") == {"score.py"}
    before = (folder / "reports").resolve()
    hub["r1"] = "reports", "replaced", hub["r1"][2]
    hub["r2"] = "reports", "live", bundle(new_py="2")
    releases.update(folder)
    # What the new one doesn't hold is gone. The other release wasn't touched.
    assert files(folder / "reports") == {"new.py"} and files(folder / "scores") == {"score.py"}
    assert (before / "old.py").exists()  # for a notebook that is still open
    for number in range(3, 6):
        hub[f"r{number - 1}"] = "reports", "replaced", b""
        hub[f"r{number}"] = "reports", "live", bundle(new_py=str(number))
        releases.update(folder)
    assert not before.exists() and len(list((folder / releases.VERSIONS).iterdir())) <= 4
    # A rollback, and then the end of it.
    hub["r5"] = "reports", "replaced", hub["r5"][2]
    hub["r2"] = "reports", "live", bundle(new_py="2")
    releases.update(folder)
    assert (folder / "reports/new.py").read_text() == "2"
    del hub["r2"]
    releases.update(folder)
    assert {path.name for path in folder.iterdir()} == {releases.VERSIONS, "scores"}


def test_nobody_changes_it_by_accident(hub, tmp_path):
    hub["r1"] = "reports", "live", bundle(lib__shared_py="1")
    releases.update(tmp_path)
    for path in ((tmp_path / "reports").resolve(), tmp_path / "reports/lib", tmp_path / "reports/lib/shared.py"):
        assert path.stat().st_mode & 0o222 == 0
    if os.geteuid():
        with pytest.raises(PermissionError):
            (tmp_path / "reports/lib/shared.py").write_text("2")


def test_a_job_runs_with_everything_in_its_release(tmp_path):
    content = bundle(
        jobs__load_py="import shared, os; print(shared.x, os.environ['STATSFORGE_RELEASE'])", shared_py="x=42"
    )
    told = []
    job = {
        "job": "load", "file": "jobs/load.py", "code": "", "bundle": base64.b64encode(content).decode(),
        "release": "reports 1 (abc)", "parameters": {}, "due": "", "time_zone": "", "seconds": 60,
    }  # fmt: skip
    job_runner.run(lambda method, body=None: job if method == "GET" else told.append(body), tmp_path, every=0.3)
    assert told[-1]["state"] == "succeeded" and "42 reports 1 (abc)" in told[-1]["log"]


def test_looking_at_a_release(tmp_path):
    about = {
        "id": "r1", "release": "reports 1 (abc)", "state": "waiting", "author": "ana", "version": "v1", "source": "",
        "commit": "abc", "about": {"added": ["load"], "removed": []},
    }  # fmt: skip
    release = jobs.Release(about, bundle(a_py="1"))
    assert "Jobs added: load" in repr(release) and "version: v1" in repr(release) and "removed" not in repr(release)
    assert files(release.save(tmp_path / "look")) == {"a.py"}
    with pytest.raises(jobs.JobError, match="already exists"):
        release.save(tmp_path / "look")
    with pytest.raises(jobs.JobError, match="Look at it first"):
        jobs.approve_release("r1")
    assert json.dumps(about)
