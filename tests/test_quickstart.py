"""Check a running copy, started the way the README says. CI runs `setup` and `dev`, then this."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

URL = os.environ.get("STATSFORGE_QUICKSTART_URL")
# CI also points this at a platform made by `statsforge init`, outside the repository.
ROOT = Path(os.environ.get("STATSFORGE_QUICKSTART_ROOT") or Path(__file__).parents[1])
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"

pytestmark = pytest.mark.skipif(not URL, reason="set STATSFORGE_QUICKSTART_URL to check a running copy")


def helpers():
    from importlib.util import module_from_spec, spec_from_file_location

    spec = spec_from_file_location("end_to_end", Path(__file__).with_name("test_end_to_end.py"))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("user", "team", "saves"),
    [("ana", FRAUD, True), ("ben", CREDIT, True), ("cam", CREDIT, True), ("fay", FRAUD, False)],
)
def test_the_example_notebook_runs_for(user, team, saves):
    steps = helpers()
    browser, _ = steps.sign_in(URL, user)
    base = steps.start(browser, URL, user, team)
    assert isinstance(base, str), base.text

    environment = steps.session_environment(ROOT, user, team)
    notebook = Path(environment["HOME"]) / "getting-started.ipynb"
    python = Path(environment["PATH"].split(":")[0]) / "python"
    command = [python, "-m", "nbconvert", "--to", "notebook", "--execute", "--stdout", notebook]
    done = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-3000:]
    printed = json.dumps(json.loads(done.stdout)["cells"][-1]["outputs"])
    assert ("Rows saved: 1" if saves else "Not saved: You can read this library") in printed


PROJECT = """
from statsforge_sas import ProjectError, new_project
print(new_project("trial", pypi=["cowsay"]))
try:
    new_project("broken", packages=["there-is-no-such-package"])
except ProjectError as error:
    print("Refused:", "there-is-no-such-package" in str(error))
"""
IN_PROJECT = """
import subprocess, sys
import cowsay
from statsforge_sas import lib
print("Prefix:", sys.prefix)
print("Rows:", len(lib("fraud")["alerts"].read()), len(lib("warehouse")["regions"].read()))
print("Added:", subprocess.run(["pixi", "add", "humanize"]).returncode)
"""


def test_people_can_add_packages_in_their_own_project():
    import nbformat

    steps = helpers()
    browser, _ = steps.sign_in(URL, "ana")
    started = steps.start(browser, URL, "ana", FRAUD)
    base = started if isinstance(started, str) else f"{URL}/user/ana/"  # still running from the test above
    browser.get(base + "lab", timeout=60)
    kernels = browser.get(base + "api/kernelspecs", timeout=30).json()["kernelspecs"]
    assert {"python3", "pixi-kernel-python3"} <= set(kernels)

    environment = steps.session_environment(ROOT, "ana", FRAUD)
    assert "8083/conda/conda-forge" in environment["STATSFORGE_PROJECTS"]
    folder = Path(environment["HOME"]) / "projects" / "trial"
    shutil.rmtree(folder.parent, ignore_errors=True)  # left by an earlier run
    python = Path(environment["PATH"].split(":")[0]) / "python"
    made = subprocess.run([python, "-c", PROJECT], env=environment, capture_output=True, text=True, timeout=900)
    assert made.returncode == 0, made.stderr[-3000:]
    assert "Refused: True" in made.stdout
    assert not (folder.parent / "broken").exists()

    # Conda packages aren't installed a second time from PyPI, and everything came through the gateway.
    locked = [line.split()[-1] for line in (folder / "pixi.lock").read_text().splitlines() if "- pypi: http" in line]
    assert {address.rpartition("/")[2].partition("-")[0] for address in locked} == {"cowsay"}
    assert all(address.startswith("http://127.0.0.1:8083/pypi/pypi/files/") for address in locked)

    # A second copy of the project, as a teammate would make from the same lock file.
    teammate = folder.with_name("copy")
    teammate.mkdir()
    for name in ("pixi.toml", "pixi.lock"):
        (teammate / name).write_text((folder / name).read_text())

    for place in (folder, teammate):
        notebook = nbformat.read(folder / "start.ipynb", as_version=4)
        notebook.cells.append(nbformat.v4.new_code_cell(IN_PROJECT))
        nbformat.write(notebook, place / "test.ipynb")
        command = [python, "-m", "nbconvert", "--to", "notebook", "--execute", "--inplace", place / "test.ipynb"]
        done = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=600)
        assert done.returncode == 0, done.stderr[-3000:]
        cells = json.loads((place / "test.ipynb").read_text())["cells"]
        outputs = [output for cell in cells for output in cell.get("outputs", [])]
        printed = "".join("".join(output.get("text", "")) for output in outputs)
        assert str(place.resolve()) in printed
        assert "Rows: 3 2" in printed
        assert "Added: 0" in printed


PUBLISH = """
import json, pathlib, re, sys
from statsforge_sas import ProjectError, new_package, new_project, publish, team_packages
folder = new_package("fraud-tools")
assert publish("fraud-tools") == "0.1.0"
try:
    publish("fraud-tools")
except ProjectError as error:
    print("Again:", "versions never change" in str(error))

code, about = folder / "src/fraud_tools/__init__.py", folder / "pyproject.toml"
code.write_text(code.read_text().replace(".gt(limit)", ".ge(limit)"))
about.write_text(about.read_text().replace('"0.1.0"', '"0.2.0"'))
publish("fraud-tools")
code.write_text("broken = True")
about.write_text(about.read_text().replace('"0.2.0"', '"0.3.0"'))
try:
    publish("fraud-tools")
except ProjectError as error:
    print("Broken:", "test" in str(error))
print("Listed:", team_packages()[["package", "version", "source", "published_by"]].values.tolist())
"""
USE = """
import subprocess, sys
from statsforge_sas import new_project
TRY = (
    "import pandas as pd; from fraud_tools import flag_large; "
    "print(flag_large(pd.DataFrame({'a': [1, 2]}), 'a', 2)['large'].tolist())"
)
for name, version in (("old", "==0.1.0"), ("new", "")):
    folder = new_project(name, packages=["fraud-tools" + version], sources=["team"])
    done = subprocess.run(["pixi", "run", "python", "-c", TRY], cwd=folder, capture_output=True, text=True)
    print(name, done.stdout.strip() or done.stderr[-500:])
"""
REFUSED = """
from statsforge_sas import ProjectError, new_package, publish, team_packages
print(len(team_packages()))
new_package("other-tools")
try:
    publish("other-tools")
except ProjectError as error:
    print(error)
"""


def test_a_team_publishes_its_own_code():
    steps = helpers()

    def run(user, team, code):
        browser, _ = steps.sign_in(URL, user)
        steps.start(browser, URL, user, team)
        environment = steps.session_environment(ROOT, user, team)
        for name in ("packages/fraud-tools", "packages/other-tools", "projects/old", "projects/new"):
            shutil.rmtree(Path(environment["HOME"]) / name, ignore_errors=True)
        python = Path(environment["PATH"].split(":")[0]) / "python"
        done = subprocess.run([python, "-c", code], env=environment, capture_output=True, text=True, timeout=1200)
        assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-3000:]
        return done.stdout

    shutil.rmtree(ROOT / ".dev" / "team-packages", ignore_errors=True)  # left by an earlier run
    printed = run("ana", FRAUD, PUBLISH)
    assert "Again: True" in printed and "Broken: True" in printed
    listed = "[['fraud-tools', '0.2.0', 'team', 'ana'], ['fraud-tools', '0.1.0', 'team', 'ana']]"
    assert f"Listed: {listed}" in printed

    # A project stays on the version it was made with. Readers can use packages but not publish them.
    printed = run("fay", FRAUD, USE)
    assert "old [False, False]" in printed and "new [False, True]" in printed
    assert "readers can't" in run("fay", FRAUD, REFUSED)

    # Another team doesn't see them.
    assert run("cam", CREDIT, REFUSED.partition("new_package(")[0]).strip() == "0"


def test_people_without_a_team():
    steps = helpers()
    _, refused = steps.sign_in(URL, "dee")
    assert refused.status_code == 403
    browser, _ = steps.sign_in(URL, "eli")
    assert "set up yet" in browser.get(f"{URL}/hub/spawn", timeout=30).text


def test_database_passwords_change_without_a_restart():
    import psycopg

    steps = helpers()
    browser, _ = steps.sign_in(URL, "ana")
    steps.start(browser, URL, "ana", FRAUD)
    folder = ROOT / ".dev"
    files = {
        "statsforge_hub": folder / "secrets/hub/hub-database-password",
        "statsforge_read": folder / "secrets/gateway/database-read-password",
    }
    look = "from statsforge_sas import lib; print(len(lib('warehouse')['regions'].read()))"
    assert steps.run_in_session(ROOT, "ana", FRAUD, look) == "2"
    admin = {"host": "127.0.0.1", "port": 5433, "user": "postgres", "dbname": "statsforge"}
    with psycopg.connect(**admin, password=(folder / "run/password_postgres").read_text(), autocommit=True) as database:
        for role, file in files.items():
            file.write_text("a new password")
            database.execute(f"ALTER ROLE {role} PASSWORD 'a new password'")
        database.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = ANY(%s)", [list(files)]
        )
    assert steps.run_in_session(ROOT, "ana", FRAUD, look) == "2"
    # The hub can lose the one request that finds its connection cut. The next one uses the new password.
    assert steps.sign_in(URL, "ben")[1].ok or steps.sign_in(URL, "ben")[1].ok


def test_only_the_documented_ports_are_open():
    import psutil
    from statsforge.dev import Project

    project = Project(ROOT)
    main = psutil.Process(int((project.run / "dev.pid").read_text()))
    listening, sessions = set(), set()
    for process in [main, *project.processes()]:
        session = "/sessions/" in process.environ().get("HOME", "")
        for connection in process.net_connections("tcp"):
            if connection.status == psutil.CONN_LISTEN:
                assert connection.laddr.ip == "127.0.0.1", process.cmdline()
                (sessions if session else listening).add(connection.laddr.port)
    assert listening == set(project.ports.values())
    assert sessions  # left running by the tests above, each on a random port
