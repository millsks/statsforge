"""Packages that teams publish: who can publish, who can read, and what is refused."""

import base64
import io
import json
import tarfile
import threading
import zipfile
from compression import zstd
from dataclasses import replace
from pathlib import Path

import pytest
from statsforge_gateway.access import Caller
from statsforge_gateway.packages import SharedSecrets, make_app
from statsforge_gateway.team_packages import PackageError, TeamPackages, describe, repodata
from statsforge_hub.settings import SettingsError, load_settings
from tornado.testing import AsyncHTTPTestCase

ROOT = Path(__file__).parents[3]
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
SHARE = f"""
[team_packages.share.tools]
team = "{FRAUD}"
packages = ["fraud-tools"]
with = ["commercial-banking"]
"""


def conda(index=None, **changes) -> bytes:
    """A small .conda file."""
    if index is None:
        index = {"name": "fraud-tools", "version": "1.0.0", "build": "py_0", "build_number": 0, "depends": ["python"]}
        index |= {"subdir": "noarch", "noarch": "python"} | changes
    details = io.BytesIO()
    with tarfile.open(fileobj=details, mode="w") as files:
        content = json.dumps(index).encode()
        entry = tarfile.TarInfo("info/index.json")
        entry.size = len(content)
        files.addfile(entry, io.BytesIO(content))
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as package:
        # With a fixed time, so that the same package is the same file.
        package.writestr(zipfile.ZipInfo("metadata.json"), "{}")
        package.writestr(zipfile.ZipInfo("info-x.tar.zst"), zstd.compress(details.getvalue()))
    return result.getvalue()


def settings(folder, extra=SHARE):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8").replace("[hub]", "[hub]\n", 1)
    text = text.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    (folder / "statsforge.toml").write_text(text + extra, encoding="utf-8")
    return load_settings(folder / "statsforge.toml")


@pytest.fixture
def store(tmp_path):
    return TeamPackages(tmp_path / "store")


def put(store, content, team=FRAUD, name="fraud-tools-1.0.0-py_0.conda"):
    file = store.receiving()
    file.write_bytes(content)
    return store.publish(team, name, file, "ana")


def test_publishing(store):
    entry = put(store, conda())
    assert (entry["about"]["version"], entry["published_by"], entry["about"]["depends"]) == ("1.0.0", "ana", ["python"])
    index = repodata(store.entries(FRAUD), "noarch")["packages.conda"]
    assert index["fraud-tools-1.0.0-py_0.conda"]["size"] == len(conda())
    assert repodata(store.entries(FRAUD), "linux-64")["packages.conda"] == {}
    file, _ = store.file(FRAUD, "fraud-tools-1.0.0-py_0.conda")
    assert file.read_bytes() == conda()
    assert store.entries(CREDIT) == []


def test_a_version_never_changes(store):
    put(store, conda())
    for changes in ({"depends": []}, {"build": "py_1"}):
        content = conda(**changes)
        name = f"fraud-tools-1.0.0-{changes.get('build', 'py_0')}.conda"
        with pytest.raises(PackageError, match="already published, and versions never change"):
            put(store, content, name=name)
    assert store.file(FRAUD, "fraud-tools-1.0.0-py_0.conda")[0].read_bytes() == conda()
    put(store, conda(version="1.0.1"), name="fraud-tools-1.0.1-py_0.conda")
    put(store, conda(), team=CREDIT)  # another team's names are its own
    assert [one["about"]["version"] for one in store.entries(FRAUD)] == ["1.0.0", "1.0.1"]


def test_only_one_wins_when_two_publish_at_once(store):
    results, start = [], threading.Barrier(8)

    def go(number):
        content = conda(depends=[f"python >={number}"])
        start.wait()
        try:
            put(store, content)
            results.append(content)
        except PackageError as error:
            results.append(error.status)

    threads = [threading.Thread(target=go, args=(number,)) for number in range(8)]
    [one.start() for one in threads]
    [one.join() for one in threads]
    (won,) = [one for one in results if isinstance(one, bytes)]
    assert results.count(409) == 7
    assert store.file(FRAUD, "fraud-tools-1.0.0-py_0.conda")[0].read_bytes() == won


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"nothing", "damaged"),
        (b"", "damaged"),
        (conda()[:-40], "damaged"),
        (conda([]), "damaged"),
        (conda(name="../../etc"), "name can't be used"),
        (conda(name="a/b"), "name can't be used"),
        (conda(version="1/2"), "version can't be used"),
        (conda(version="one"), "version can't be used"),
        (conda(build="a-b"), "build can't be used"),
        (conda(name=None), "name can't be used"),
        (conda(subdir="linux-64"), "without compiled code"),
        (conda(depends=[1]), "damaged"),
        (conda(name="other"), "should be called other-1.0.0-py_0.conda"),
    ],
)
def test_what_is_refused(content, message, store):
    with pytest.raises(PackageError, match=message):
        put(store, content)
    assert store.entries(FRAUD) == []


def test_a_small_file_that_unpacks_to_a_huge_one(tmp_path):
    file = tmp_path / "bomb.conda"
    with zipfile.ZipFile(file, "w") as package:
        package.writestr("info-x.tar.zst", zstd.compress(bytes(200 << 20)))
    assert file.stat().st_size < 1 << 20
    with pytest.raises(PackageError, match="too large"):
        describe(file)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (SHARE.replace(FRAUD, "retail-banking/nobody"), "no team called"),
        (SHARE.replace('"commercial-banking"', '"nobody"'), "no organization or team called"),
        (SHARE.replace('["fraud-tools"]', "[]"), "packages is a list"),
        (SHARE.replace("with =", "to ="), "give the team"),
        ('[package_sources.team]\nkind = "conda"\nurl = "https://example.com"', "that name is for each team's own"),
    ],
)
def test_settings_that_are_wrong(extra, message, tmp_path):
    with pytest.raises(SettingsError, match=message):
        settings(tmp_path, extra)


def test_what_each_team_sees(tmp_path):
    found = settings(tmp_path)
    fraud, credit = (found.projects_for(found.team(team))["sources"] for team in (FRAUD, CREDIT))
    assert fraud["team"]["address"].endswith(f"/team/{FRAUD}") and CREDIT not in fraud
    assert credit["team"]["address"].endswith(f"/team/{CREDIT}")
    assert credit[FRAUD]["address"] == fraud["team"]["address"]  # so a lock file works for both
    off = replace(found, team_packages={})
    assert "team" not in off.projects_for(off.team(FRAUD))["sources"]


class Hub:
    people = {
        "ana": Caller("ana", FRAUD, True),
        "fay": Caller("fay", FRAUD, False),
        "ben": Caller("ben", CREDIT, True),
        "zoe": Caller("zoe", "retail-banking/other", True),
    }

    async def caller(self, token):
        return self.people[token]


class TestAddresses(AsyncHTTPTestCase):
    @pytest.fixture(autouse=True)
    def folder(self, tmp_path):
        self.tmp = tmp_path

    def get_app(self):
        self.found = settings(self.tmp)
        return make_app(self.found, Hub(), SharedSecrets(self.tmp), None)

    def ask(self, who, path, body=None, team=FRAUD):
        header = {"Authorization": "Basic " + base64.b64encode(f"{who}:".encode()).decode()} if who else {}
        return self.fetch(
            f"/team/{team}/{path}", method="PUT" if body is not None else "GET", body=body, headers=header
        )

    def test_who_can_do_what(self):
        file = "noarch/fraud-tools-1.0.0-py_0.conda"
        for who, team in (("fay", FRAUD), ("ben", FRAUD), ("ana", CREDIT), ("zoe", FRAUD)):
            assert self.ask(who, file, conda(), team).code in (403, 404), who
        assert self.ask(None, file, conda()).code == 401
        assert self.ask("ana", file, conda()).code == 200
        assert self.ask("ana", file, conda()).code == 409
        secret = "noarch/secret-1.0.0-py_0.conda"
        assert self.ask("ana", secret, conda(name="secret")).code == 200

        # A reader on the team sees everything. The other organization sees only what is shared.
        for who, names in (("fay", {"fraud-tools", "secret"}), ("ben", {"fraud-tools"})):
            index = json.loads(self.ask(who, "noarch/repodata.json").body)["packages.conda"]
            assert {one["name"] for one in index.values()} == names
            listed = json.loads(self.ask(who, "versions").body)["versions"]
            assert {one["about"]["name"] for one in listed} == names
            assert self.ask(who, file).body == conda()
        assert self.ask("ben", secret).code == 404
        assert self.ask("fay", secret).code == 200
        assert self.ask("ana", "versions", team=CREDIT).code == 404
        assert not list(Path(self.found.team_packages["folder"], ".receiving").iterdir())

    def test_too_much(self):
        import statsforge_gateway.packages as module

        before, module.MOST_BYTES = module.MOST_BYTES, 1000
        try:
            assert self.ask("ana", "noarch/fraud-tools-1.0.0-py_0.conda", bytes(5000)).code in (400, 413, 599)
        finally:
            module.MOST_BYTES = before
        assert json.loads(self.ask("ana", "versions").body)["versions"] == []

    def test_paths_stay_inside(self):
        for path in ("noarch/../versions/x.json", "noarch/%2e%2e/x.conda", "versions/fraud-tools-1.0.0.json"):
            assert self.ask("ana", path).code == 404
