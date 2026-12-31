"""Which packages and images old runs still need."""

import hashlib
import io
import tarfile
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy

pytest.importorskip("cronsim", reason="The hub doesn't run here")

from statsforge_hub import needed
from statsforge_hub.history import CODE, MAKERS, HistoryStore
from statsforge_hub.job_store import now
from statsforge_hub.needed import Needed
from statsforge_hub.package_lists import packages_in
from statsforge_hub.settings import SettingsError, load_settings

ROOT = Path(__file__).parents[3]
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
HERE = "linux-64"
LOCK = """version: 7
platforms:
- name: linux-64
- name: big
  subdir: linux-64
- name: osx-arm64
environments:
  default:
    packages:
      linux-64:
      - conda: https://conda.example/c/noarch/{name}-1.conda
      - pypi: https://files.example/w-1.whl
      - pypi: ./ours
      big:
      - conda: https://conda.example/c/linux-64/big-1.conda
      osx-arm64:
      - conda: https://conda.example/c/osx-arm64/mac-1.conda
  other:
    packages:
      linux-64:
      - conda: https://conda.example/c/noarch/other-1.conda
packages:
- conda: https://conda.example/c/noarch/{name}-1.conda
  sha256: aa
- conda: https://conda.example/c/linux-64/big-1.conda
  sha256: bb
- conda: https://conda.example/c/osx-arm64/mac-1.conda
  sha256: cc
- conda: https://conda.example/c/noarch/other-1.conda
  sha256: dd
- pypi: https://files.example/w-1.whl
  name: w
  sha256: ee
- pypi: ./ours
  name: ours
"""


def test_what_a_job_installs():
    """Only its own platform, whatever the project calls that, and only the default environment."""
    found = packages_in(LOCK.format(name="a").encode(), HERE)
    assert {address.rpartition("/")[2]: sha for address, sha in found.items()} == {
        "a-1.conda": "aa",
        "big-1.conda": "bb",
        "w-1.whl": "ee",
    }


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(needed, "this_platform", lambda: HERE)
    settings = load_settings(ROOT / "statsforge.toml")
    for team, days in ((FRAUD, 30), (CREDIT, 0)):
        organization, _, name = team.partition("/")
        teams = settings.organizations[organization].teams
        teams[name] = replace(teams[name], keep_packages_days=days)
    found = HistoryStore(f"sqlite:///{tmp_path}/hub.sqlite", settings)
    yield found
    found.engine.dispose()


def bundle(lock: str) -> bytes:
    sink = io.BytesIO()
    with tarfile.open(fileobj=sink, mode="w:gz") as archive:
        about = tarfile.TarInfo("models/pixi.lock")
        about.size = len(lock.encode())
        archive.addfile(about, io.BytesIO(lock.encode()))
    return sink.getvalue()


def ran(store, name, team=FRAUD, days_ago=0, lock=None, image=""):
    code = bundle(lock) if lock else b"print(1)"
    about = dict.fromkeys(("job", "release", "commit", "source", "code_hash", "pack", "platform", "file"), "")
    about |= {"id": name, "team": team, "person": "job:x", "kind": "job", "about": "{}", "image": image}
    about |= {"lock_hash": hashlib.sha256(lock.encode()).hexdigest() if lock else "", "project": "models"}
    ref = hashlib.sha256(code).hexdigest()
    with store.engine.begin() as connection:
        connection.execute(
            sqlalchemy.insert(MAKERS).values(**about, code_ref=ref, created=now() - timedelta(days=days_ago))
        )
        if not connection.execute(sqlalchemy.select(CODE.c.ref).where(CODE.c.ref == ref)).first():
            connection.execute(sqlalchemy.insert(CODE).values(ref=ref, content=code))


def names(answer):
    return {one["url"].rpartition("/")[2]: one["keep"] for one in answer["packages"]}


def test_how_long_each_team_keeps_packages(store):
    ran(store, "new", lock=LOCK.format(name="new"))
    ran(store, "old", lock=LOCK.format(name="old"), days_ago=40)
    ran(store, "again", lock=LOCK.format(name="again"), days_ago=40)
    ran(store, "again2", lock=LOCK.format(name="again"), days_ago=2)  # still used, so its first run stays possible
    ran(store, "off", CREDIT, lock=LOCK.format(name="off"), days_ago=400)  # turned off, which deletes nothing
    ran(store, "gone", "retail-banking/gone", lock=LOCK.format(name="gone"))
    answer = Needed(store.settings, store).packages()
    assert answer["complete"]
    assert names(answer) == {
        "new-1.conda": True,
        "again-1.conda": True,
        "off-1.conda": False,
        "gone-1.conda": False,
        "big-1.conda": True,  # one team is enough
        "w-1.whl": True,
    }


def test_nothing_is_deleted_when_a_lock_file_cannot_be_read(store):
    ran(store, "good", lock=LOCK.format(name="good"))
    ran(store, "bad", lock="environments: 1")
    answer = Needed(store.settings, store).packages()
    assert not answer["complete"] and "good-1.conda" in names(answer)


def test_which_images_have_to_stay(store):
    ran(store, "a", image="registry/app:1", days_ago=3)
    ran(store, "b", image="registry/app:1", days_ago=1)
    ran(store, "c", image="registry/app:0", days_ago=60)
    ran(store, "d", CREDIT, image="registry/other:1")
    ran(store, "e", image="registry/locked:1", lock=LOCK.format(name="x"))  # its packages come from the lock file
    (one,) = Needed(store.settings, store).images()
    assert one["image"] == "registry/app:1" and one["teams"] == {FRAUD} and (now() - one["last"]).days == 1


@pytest.mark.parametrize(
    ("hub", "gateway", "message"),
    [
        ("keep_packages_days = 30", "", "set package_gateway.copies"),
        ("keep_packages_days = 30\nhistory_days = 10", 'copies = "x"', "history_days has to be at least"),
        ("keep_packages_days = -1", 'copies = "x"', "must be a number"),
        ("", 'copies = "s3://bucket/x"', "use a folder"),
    ],
)
def test_settings_that_are_wrong(hub, gateway, message, tmp_path):
    text = (ROOT / "statsforge.toml").read_text()
    text = text.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"\n{hub}', 1)
    text = text.replace("[package_gateway]", f"[package_gateway]\n{gateway}", 1)
    (tmp_path / "statsforge.toml").write_text(text)
    with pytest.raises(SettingsError, match=message):
        load_settings(tmp_path / "statsforge.toml")
