"""What a release may hold, what it changes, and how to go back."""

import importlib.util
import io
import tarfile
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")

from statsforge_hub import job_releases
from statsforge_hub.job_releases import MANIFEST, apply, label, lock_sources, plan, read_manifest, same_person, unpack
from statsforge_hub.job_store import FAILED, STARTING, WAITING, JobStore, now
from statsforge_hub.jobs import JobError
from statsforge_hub.settings import Source, load_settings

spec = importlib.util.spec_from_file_location("jobs_for_releases", Path(__file__).with_name("test_jobs.py"))
others = importlib.util.module_from_spec(spec)
spec.loader.exec_module(others)

ROOT = Path(__file__).parents[3]
SETTINGS = load_settings(ROOT / "statsforge.toml")
FRAUD = SETTINGS.team("retail-banking/fraud-analytics")
CHAIN = """
name = "reports"

[jobs.load]
file = "jobs/load.py"
pack = "data-science"
schedule = "0 17 * * *"
time_zone = "America/Chicago"
parameters = { region = "EAST", top = 5 }

[jobs.report]
file = "report.ipynb"
pack = "data-science"
after = "load"

[environments.dev.jobs.load]
schedule = "0 6 * * *"
parameters = { top = 1 }
"""


def bundle(manifest=CHAIN, **files):
    content = {MANIFEST: manifest, "jobs/load.py": "import shared", "report.ipynb": "{}", "shared.py": "x = 1"}
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, text in (content | files).items():
            if text is not None:
                member = tarfile.TarInfo(name.replace("__", "/"))
                member.size = len(text)
                archive.addfile(member, io.BytesIO(text.encode()))
    return stream.getvalue()


@pytest.fixture
def store(tmp_path):
    found = JobStore(f"sqlite:///{tmp_path}/hub.sqlite")
    yield found
    found.engine.dispose()


def send(store, content, commit="a" * 40, **values):
    about = {"version": "", "source": "", "author": "ana@example.com", "sent_by": "releaser:ci", "about": {}}
    found = plan(content, FRAUD, SETTINGS, store)
    return store.add_release(
        team=FRAUD.key, name=found.name, commit=commit, bundle=content, covers=[], **about | values
    )


def use(store, content, **values):
    release = send(store, content, **values)
    apply(release, FRAUD, SETTINGS, store)
    return store.release(release["id"])


def jobs(store):
    return {job["name"]: job for job in store.jobs(FRAUD.key)}


def test_the_environment_changes_only_what_it_names():
    files = unpack(bundle())
    _, dev = read_manifest(files, "dev")
    _, prod = read_manifest(files, "prod")
    assert dev["load"]["schedule"] == "0 6 * * *" and prod["load"]["schedule"] == "0 17 * * *"
    assert dev["load"]["parameters"] == {"region": "EAST", "top": 1} and prod["load"]["parameters"]["top"] == 5
    only = CHAIN.replace('after = "load"', 'after = "load"\nonly_in = ["prod"]')
    assert set(read_manifest(unpack(bundle(only)), "dev")[1]) == {"load"}
    assert set(read_manifest(unpack(bundle(only)), "prod")[1]) == {"load", "report"}


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('name = "reports"', "", "set name"),
        ('name = "reports"', 'name = "reports"\nowner = "x"', "unknown setting owner"),
        ('after = "load"', 'after = "lode"', "no job called 'lode'"),
        ('after = "load"', 'after = "report"', "can't follow itself"),
        ('schedule = "0 17 * * *"', 'after = "report"\nschedule = "0 17 * * *"', "both"),
        ('file = "report.ipynb"', 'file = "reports.ipynb"', "no file 'reports.ipynb'"),
        ('file = "report.ipynb"', 'file = "../report.ipynb"', "no file"),
        ('after = "load"', 'after = "load"\ncron = 1', "unknown setting cron"),
        ("[environments.dev.jobs.load]", '[environments.dev.jobs.load]\nfile = "shared.py"', "can't change file"),
        ("[environments.dev.jobs.load]", "[environments.prod.jobs.lode]", "isn't a job"),
        ("top = 5", "day = 2026-12-30", "Put dates in quotes"),
        ('pack = "data-science"\nafter', 'pack = "other"\nafter', "no pack called 'other'"),
        ("[jobs.load]", "[jobs.load", "statsforge-jobs.toml:"),
    ],
)
def test_mistakes_change_nothing(store, old, new, message):
    assert old in CHAIN
    with pytest.raises(JobError, match=message):
        use(store, bundle(CHAIN.replace(old, new, 1)))
    assert jobs(store) == {} and store.releases(FRAUD.key) == []


def test_nothing_can_be_written_outside_its_folder():
    for name, message in (("../x.py", "can't be in"), ("/etc/x.py", "can't be in"), ("a\\..\\x", "can't be in")):
        with pytest.raises(JobError, match=message):
            unpack(bundle(**{name: "x"}))
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        link = tarfile.TarInfo("link")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        archive.addfile(link)
    with pytest.raises(JobError, match="no links"):
        unpack(stream.getvalue())
    with pytest.raises(JobError, match="one piece"):
        unpack(b"not an archive")


def test_a_release_that_unpacks_to_too_much_is_refused(monkeypatch):
    monkeypatch.setattr(job_releases, "MOST_UNPACKED", 1000)
    with pytest.raises(JobError, match="too much"):
        unpack(bundle(big="x" * 2000))


def test_a_release_makes_changes_and_removes_its_jobs(store):
    first = use(store, bundle())
    found = jobs(store)
    assert found["report"]["follows"] == {"load"} and found["load"]["release"] == "reports 1 (aaaaaaa)"
    assert found["load"]["next_at"] and found["load"]["author"] == "ana@example.com"
    ids = {name: job["id"] for name, job in found.items()}
    alone = CHAIN[: CHAIN.index("[jobs.report]")]
    changed = plan(bundle(alone + "retries = 2"), FRAUD, SETTINGS, store).about
    assert changed == {"added": [], "changed": ["load"], "same": [], "removed": ["report"]}
    second = use(store, bundle(alone), commit="b" * 40)
    assert set(jobs(store)) == {"load"} and jobs(store)["load"]["id"] == ids["load"]
    assert [store.release(one["id"])["state"] for one in (first, second)] == ["replaced", "live"]
    assert label(second) == "reports 2 (bbbbbbb)"


def test_a_release_brings_an_app_and_going_back_takes_it_away(store):
    app = '\n[apps.explore]\nfile = "jobs/load.py"\npack = "data-science"\ntitle = "Explore"\nshare = true\n'
    first = use(store, bundle())
    release = send(store, bundle(CHAIN + app))
    assert plan(bundle(CHAIN + app), FRAUD, SETTINGS, store).about["added"] == ["explore"]
    apply(release, FRAUD, SETTINGS, store)
    (found,) = store.apps([FRAUD.key])
    assert (found["title"], found["shared"], found["always_on"]) == ("Explore", True, False)
    assert set(jobs(store)) == {"load", "report"}
    # Someone who took it down had a reason, so a newer release doesn't put it back.
    store.change_job(found["id"], enabled=False)
    use(store, bundle(CHAIN + app.replace("true", "false")))
    (found,) = store.apps([FRAUD.key])
    assert not found["enabled"] and not found["shared"]
    apply(store.release(first["id"]), FRAUD, SETTINGS, store)
    assert store.apps([FRAUD.key]) == [] and set(jobs(store)) == {"load", "report"}


def test_mistakes_about_apps_are_found_before(store):
    def refused(more, message):
        with pytest.raises(JobError, match=message):
            plan(bundle(CHAIN + more), FRAUD, SETTINGS, store)

    app = '\n[apps.explore]\nfile = "jobs/load.py"\npack = "data-science"\n'
    refused(app + "always_on = true", "explore: .*administrator")
    refused(app.replace("load.py", "gone.py"), "no file")
    refused(app.replace("data-science", "other"), "no pack")
    refused('\n[jobs.last]\nfile = "report.ipynb"\npack = "data-science"\nafter = "explore"' + app, "explore")
    store.add_job(team=FRAUD.key, name="explore", **{key: value for key, value in BY_HAND.items()})
    refused(app, "The app 'explore' already exists, and was made by someone, by hand")


BY_HAND = {
    "file": "a.py", "code": b"x", "code_hash": "h", "pack": "data-science", "schedule": "", "time_zone": "",
    "parameters": {}, "enabled": True, "author": "ana", "changed": now(), "covers": [], "approved_by": "",
    "approved_for": [], "kind": "app", "title": "Explore",
}  # fmt: skip


def test_a_release_leaves_everything_else_alone(store):
    others.add(store, "by-hand", FRAUD)
    use(store, bundle())
    assert {"by-hand", "load", "report"} == set(jobs(store))
    with pytest.raises(JobError, match="made by someone, by hand"):
        use(store, bundle(CHAIN.replace("load", "by-hand")))
    with pytest.raises(JobError, match="made by the release 'reports'"):
        use(store, bundle(CHAIN.replace('name = "reports"', 'name = "others"')))
    # Nor does it take away what someone's job follows.
    store.change_job(jobs(store)["by-hand"]["id"], follows=["report"])
    with pytest.raises(JobError, match="'by-hand' still follows report"):
        use(store, bundle(CHAIN[: CHAIN.index("[jobs.report]")]))


def test_a_release_does_not_disturb_what_is_due_or_paused(store):
    use(store, bundle())
    due, seen = now() - timedelta(seconds=5), now() - timedelta(hours=1)
    store.change_job(jobs(store)["load"]["id"], next_at=due)
    store.change_job(jobs(store)["report"]["id"], enabled=False, followed_at=seen)
    use(store, bundle(shared__py="x = 2"), commit="b" * 40)
    assert jobs(store)["load"]["next_at"] == due
    assert (jobs(store)["report"]["enabled"], jobs(store)["report"]["followed_at"]) == (False, seen)
    # With another schedule, it's the next time of that one.
    use(store, bundle(CHAIN.replace("0 6 * * *", "0 7 * * *")), commit="c" * 40)
    assert jobs(store)["load"]["next_at"] > now()


def test_a_run_that_waits_gets_the_new_version_and_one_that_runs_keeps_its_own(store):
    others.SETTINGS.organizations["retail-banking"] = type("O", (), {"teams": {"fraud-analytics": FRAUD}})
    hub = others.Hub(store)
    old = use(store, bundle())
    store.add_run(jobs(store)["load"], now())
    hub.look()
    (running,) = store.active()
    waiting = store.add_run(jobs(store)["load"], now())
    new = use(store, bundle(jobs__load__py=None, **{"jobs/load.py": "import other"}), commit="b" * 40)
    store.change_run(running["id"], state=FAILED, tell=True)
    hub.look()
    hub.look()
    assert store.run(running["id"])["release_id"] == old["id"]
    run = store.run(waiting["id"])
    assert (run["state"], run["release_id"], run["code"]) == (STARTING, new["id"], b"import other")


def test_going_back_uses_the_earlier_files_and_settings(store):
    first = use(store, bundle())
    use(store, bundle(CHAIN.replace("0 6", "0 7")), commit="b" * 40)
    apply(store.release(first["id"]), FRAUD, SETTINGS, store)
    assert jobs(store)["load"]["schedule"] == "0 6 * * *" and jobs(store)["load"]["release_id"] == first["id"]
    assert [one["state"] for one in store.releases(FRAUD.key)] == ["replaced", "live"]


def test_a_newer_release_replaces_one_that_waits(store):
    first, second = send(store, bundle()), send(store, bundle(), commit="b" * 40)
    assert (store.release(first["id"])["state"], second["state"], second["number"]) == ("outdated", WAITING, 2)


def test_old_releases_are_forgotten_but_never_one_in_use(store, monkeypatch):
    monkeypatch.setattr("statsforge_hub.job_store.KEEP_RELEASES", 2)
    first = use(store, bundle())
    for number in range(4):
        send(store, bundle(), commit=str(number) * 40)
    store.tidy({})
    assert sorted(one["number"] for one in store.releases(FRAUD.key)) == [1, 4, 5]
    assert store.release(first["id"])["state"] == "live"


def test_who_counts_as_the_author():
    assert same_person("ana", "Ana@example.com") and same_person("ana@example.com", "ana@example.com")
    hidden = {"7+ana-dev@users.noreply.github.com"}  # from the account that she connected
    assert same_person("ana", "7+Ana-dev@users.noreply.github.com", hidden)
    assert not same_person("ben", "ana@example.com") and not same_person("ana", "")


# --- A job's own packages

LOCK = """version: 7
environments:
  default:
    channels:
    - url: https://conda.anaconda.org/conda-forge/
    indexes:
    - https://pypi.org/simple
    packages:
      linux-64:
      - conda: https://conda.anaconda.org/conda-forge/noarch/tzdata-2026a-0.conda
"""
OWN = CHAIN.replace('file = "jobs/load.py"', 'file = "jobs/load.py"\nproject = "models"')


def with_project(lock=LOCK, manifest=OWN):
    return bundle(manifest, **{"models/pixi.toml": "[workspace]", "models/pixi.lock": lock})


def test_a_release_brings_its_own_packages(store):
    use(store, with_project())
    found = jobs(store)
    assert (found["load"]["project"], found["report"]["project"]) == ("models", "")
    first = found["load"]["lock_hash"]
    run = store.add_run(found["load"], now())
    assert (run["project"], run["lock_hash"]) == ("models", first)
    # Other packages are a change, though the program is the same. A run that waits gets them.
    newer = with_project(LOCK.replace("2026a", "2026b"))
    assert plan(newer, FRAUD, SETTINGS, store).about["changed"] == ["load"]
    use(store, newer)
    changed = jobs(store)["load"]
    assert changed["lock_hash"] != first and store.renew(run["id"], changed)["lock_hash"] == changed["lock_hash"]
    # And back to the pack's.
    use(store, bundle())
    assert (jobs(store)["load"]["project"], jobs(store)["load"]["lock_hash"]) == ("", "")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (bundle(OWN), "with a pixi.toml and a pixi.lock"),
        (with_project(manifest=OWN.replace('"models"', '"../models"')), "with a pixi.toml and a pixi.lock"),
        (with_project(manifest=OWN.replace('project = "models"', "project = 1")), "with a pixi.toml and a pixi.lock"),
        (
            with_project(
                manifest=OWN.replace("[environments.dev.jobs.load]", '[environments.dev.jobs.load]\nproject="."')
            ),
            "can't change file, project",
        ),
        (with_project(LOCK.replace("conda-forge/\n", "bioconda/\n")), "bioconda, which isn't a package source here"),
        (with_project(LOCK.replace("https://pypi.org", "https://pypi.example.com")), "pypi.example.com/simple"),
    ],
)
def test_packages_that_could_not_be_installed_are_found_before(store, content, message):
    with pytest.raises(JobError, match=message):
        use(store, content)
    assert jobs(store) == {}


def test_nobody_types_a_token_for_a_job(store):
    licensed = Source("licensed", "conda", "https://conda.example.com/licensed", "personal")
    usual = {"channels": ["conda-forge"], "pypi_index": "https://pypi.org/simple"}
    settings = replace(SETTINGS, sources={"licensed": licensed}, projects=usual)
    address = settings.address(licensed)
    assert settings.mirrors(FRAUD) == {}
    content = with_project(LOCK.replace("https://conda.anaconda.org/conda-forge/\n", f"{address}/\n", 1))
    with pytest.raises(JobError, match="needs a person's own token"):
        plan(content, FRAUD, settings, store)
    shared = replace(settings, sources={"licensed": replace(licensed, sign_in="shared")})
    assert plan(content, FRAUD, shared, store).about["added"]
    with pytest.raises(JobError, match="doesn't allow projects"):
        plan(with_project(), FRAUD, replace(SETTINGS, projects={}), store)


def test_the_sources_in_this_repositorys_own_lock_file():
    """Pixi's format can change, and then nothing would be checked."""
    found = lock_sources((ROOT / "pixi.lock").read_text(encoding="utf-8"))
    assert found == {"https://conda.anaconda.org/conda-forge", "https://pypi.org/simple"}


def test_lock_files_from_elsewhere_use_the_gateway_too(tmp_path):
    """Each address that a lock file can hold, and where the gateway has the same thing."""
    python = Source("own", "pypi", "https://art.example.com/api/pypi/own/simple", "shared")
    fraud_only = Source("ours", "conda", "https://conda.example.com/ours", teams=("commercial-banking",))
    settings = replace(SETTINGS, sources=SETTINGS.sources | {"own": python, "ours": fraud_only})
    gateway = "http://127.0.0.1:8083"
    assert settings.mirrors(FRAUD) == {
        "https://conda.anaconda.org/conda-forge": f"{gateway}/conda/conda-forge",
        "https://pypi.org/simple": f"{gateway}/pypi/pypi/simple",
        "https://pypi.org": f"{gateway}/pypi/pypi/files/-",
        "https://files.pythonhosted.org/packages": f"{gateway}/pypi/pypi/files/files.pythonhosted.org/packages",
        "https://art.example.com/api/pypi/own/simple": f"{gateway}/pypi/own/simple",
        "https://art.example.com/api/pypi/own": f"{gateway}/pypi/own/files/-",
    }
