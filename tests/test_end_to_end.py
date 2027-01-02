"""Run the real hub, proxy, test IdP and sessions, and try to cross team boundaries."""

import asyncio
import base64
import csv
import functools
import hashlib
import http.server
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
import warnings
import zipfile
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil
import psycopg
import pytest
import requests
from psycopg.conninfo import conninfo_to_dict

ROOT = Path(__file__).parents[1]
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
PACK = "data-science"
NEXT = "data-science-py315"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not (ROOT / ".pixi/envs" / PACK / "bin/jupyterhub-singleuser").exists(),
    reason=f"needs Linux or macOS, and `pixi install -e {PACK}`",
)


SMALL = "http://127.0.0.1:18099/small"  # a channel that loses its only package
KNOWN = "http://127.0.0.1:18098"  # pretend vulnerability databases


@pytest.fixture(scope="module")
def site(tmp_path_factory, postgres, maybe_s3_server):
    folder = tmp_path_factory.mktemp("site")
    for name in ("examples", ".pixi", "pixi.toml"):
        (folder / name).symlink_to(ROOT / name)
    # The data science pack again, on the next Python. A company would move a pack the same way.
    shutil.copytree(ROOT / "packs", folder / "packs")
    pack = (ROOT / "packs" / PACK / "pack.toml").read_text()
    (folder / "packs" / NEXT).mkdir()
    (folder / "packs" / NEXT / "pack.toml").write_text(pack.replace(f'"{PACK}"', f'"{NEXT}"'))
    settings = (ROOT / "statsforge.toml").read_text().replace('packs = ["', f'packs = ["{NEXT}", "')
    settings = settings.replace(":8000", ":18000").replace(":8090", ":18090")
    settings = settings.replace("[data]\n", '[data]\ncopies = ".dev/copies"\n', 1)
    settings = settings.replace("[package_gateway]\n", '[package_gateway]\ncopies = ".dev/kept"\n', 1)
    settings += '\n[logs]\nformat = "json"\n'  # as in a deployment
    settings += f'\n[vulnerabilities]\nosv_url = "{KNOWN}"\nkev_url = "{KNOWN}/kev"\nmapping_url = "{KNOWN}/mapping"\n'
    settings += f'\n[package_sources.small]\nkind = "conda"\nurl = "{SMALL}"\n'
    keeps = 'title = "Fraud Analytics"\nkeep_inputs_days = 30\nkeep_packages_days = 30'
    settings = settings.replace('title = "Fraud Analytics"', keeps, 1)
    settings = settings.replace("port = 8025", "port = 18025").replace(":8091", ":18091")
    settings = settings.replace(":8082", ":18082").replace("port = 8082", "port = 18082")
    fast = "recheck_access_seconds = 1\ninternal_port = 18081\nproxy_api_port = 18001"
    settings = settings.replace("recheck_access_seconds = 300", fast)
    # As in a deployment, where everything except the browser's side of the proxy is encrypted.
    settings = settings.replace("http://127.0.0.1:18082", "https://127.0.0.1:18082")
    settings = settings.replace("http://127.0.0.1:8083", "https://127.0.0.1:18083").replace(
        "port = 8083", "port = 18083"
    )
    settings = settings.replace("start_database = true", "start_database = true\nencrypt = true")
    # Use the test server the way someone with their own database would.
    settings = settings.replace("start_database = true", "start_database = false")
    passwords = {
        "statsforge_hub": (postgres[1], "hub/hub-database-password"),
        "statsforge_read": (postgres[0], "gateway/database-read-password"),
        "statsforge_write": (postgres[1], "gateway/database-write-password"),
    }
    for role, (address, file) in passwords.items():
        parts = conninfo_to_dict(address)
        server = f"postgresql://{parts['user']}@{parts['host']}:{parts['port']}/{parts['dbname']}"
        settings = settings.replace(f"postgresql://{role}@127.0.0.1:5433/statsforge", server)
        path = folder / ".dev" / "secrets" / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(parts["password"] + "\n")
    settings += (
        f'\n[organizations.commercial-banking.teams.quick-look]\ntitle = "Quick Look"\nidle_hours = {15 / 3600}\n'
    )
    if maybe_s3_server:
        endpoint, keys, _ = maybe_s3_server
        for name, value in zip(("access", "secret"), keys, strict=True):
            (folder / f".dev/secrets/gateway/object-storage-{name}-key").write_text(value + "\n")
        for title, prefix in (("Fraud Analytics", "fraud"), ("Credit Risk", "credit")):
            library = f'libraries.lake = {{ kind = "s3", bucket = "analytics", prefix = "live/{prefix}" }}'
            settings = settings.replace(f'title = "{title}"', f'title = "{title}"\n{library}')
        settings += f'\n[object_storage]\nendpoint = "{endpoint}"\n'
    settings += """
[data.rules.customers]
schema = "fraud"
tables = ["customers"]
unless = ["app:all-customers"]
mask = { account = "last4" }
rows_by = "region"
rows = { "app:east" = ["EAST"] }
"""
    (folder / "statsforge.toml").write_text(settings)

    log = (folder / "log.txt").open("w")
    command = [sys.executable, "-c", "from statsforge.main import main; raise SystemExit(main(['dev']))"]
    process = subprocess.Popen(command, cwd=folder, stdout=log, stderr=log)
    url = "http://127.0.0.1:18000"
    try:
        for _ in range(120):
            try:
                if requests.get(f"{url}/hub/health", timeout=2).ok:
                    break
            except requests.ConnectionError:
                pass
            time.sleep(0.5)
        else:
            pytest.fail((folder / "log.txt").read_text()[-3000:])
        yield url, folder
    finally:
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(60)
        except subprocess.TimeoutExpired:
            process.kill()
        print((folder / "log.txt").read_text()[-3000:])


def sign_in(url, user):
    browser = requests.Session()
    page = browser.get(f"{url}/hub/oauth_login", timeout=30)
    return browser, browser.get(page.url + f"&user={user}", timeout=30)


def start(browser, url, user, team, name="", pack=PACK):
    path = f"{url}/hub/spawn/{user}" + (f"/{name}" if name else "")
    browser.get(path, timeout=30)
    form = {"team": team, f"pack:{team}": pack, "_xsrf": xsrf(browser, "/hub/")}
    response = browser.post(path, data=form, timeout=90, allow_redirects=False)
    if response.status_code != 302:
        return response
    base = f"{url}/user/{user}/" + (f"{name}/" if name else "")
    for _ in range(240):  # as long as the hub waits
        response = browser.get(base + "api/status", timeout=30)
        if response.ok and "application/json" in response.headers.get("Content-Type", ""):
            return base
        # The first visit to a session signs in to it through the hub.
        browser.get(base + "lab", timeout=30)
        time.sleep(0.5)
    raise AssertionError(f"The session never became ready: {response.status_code}")


def xsrf(browser, path):
    return next(cookie.value for cookie in browser.cookies if cookie.name == "_xsrf" and cookie.path == path)


def test_member_gets_a_working_session(site):
    url, folder = site
    browser, home = sign_in(url, "ana")
    assert "Fraud Analytics" in browser.get(f"{url}/hub/spawn", timeout=30).text
    assert "Credit Risk" not in browser.get(f"{url}/hub/spawn", timeout=30).text
    base = start(browser, url, "ana", FRAUD)
    assert isinstance(base, str), base.text
    names = {item["name"] for item in browser.get(base + "api/contents/", timeout=30).json()["content"]}
    assert names - {"releases"} == {"home", "team"}

    # JupyterLab doesn't contact outside sites for news or updates.
    news = browser.get(base + "lab/api/news", timeout=30)
    update = browser.get(base + "lab/api/update", timeout=30)
    assert (news.json()["news"], update.json()["notification"]) == ([], None)

    given = set(json.loads(session_environment(folder, "ana", FRAUD)["STATSFORGE_LIBRARIES"]))
    assert given - {"lake"} == {"fraud", "warehouse"}
    code = "from statsforge_sas import lib; print(lib('fraud')['alerts'].read()['AMOUNT'].sum())"
    assert run_in_session(folder, "ana", FRAUD, code) == "1143.75"

    # Another signed-in user can't open it.
    other, _ = sign_in(url, "ben")
    for path in ("api/contents/", "lab"):
        response = other.get(base + path, timeout=30)
        assert response.status_code in (403, 404), (path, response.status_code)


@pytest.mark.parametrize(
    ("pack", "user", "team", "python"),
    [
        (PACK, "ana", FRAUD, "3.14"),
        (NEXT, "ana", FRAUD, "3.15"),
        ("data-engineering", "ben", CREDIT, "3.14"),
        ("visualization", "ana", FRAUD, "3.14"),
    ],
)
def test_every_pack_starts_a_session_and_runs_its_example(site, tmp_path, pack, user, team, python):
    url, folder = site
    if not (ROOT / ".pixi/envs" / pack).exists() and not os.environ.get("STATSFORGE_ALL_PACKS"):
        pytest.skip(f"needs `pixi install -e {pack}`")
    stop_all(url, user)
    browser, _ = sign_in(url, user)
    base = start(browser, url, user, team, pack=pack)
    assert isinstance(base, str), base.text
    environment = session_environment(folder, user, team)
    assert environment["STATSFORGE_PACK"] == pack
    # Without this computer's own programs, because a container has almost none. Spark once used the computer's Java.
    bin_folder, few = Path(environment["PATH"].split(":")[0]), tmp_path / "few"
    few.mkdir()
    for name in ("bash", "cat", "dirname", "env", "rm", "sh", "uname"):
        if found := shutil.which(name):
            (few / name).symlink_to(found)
    version = "import sys; print('%d.%d' % sys.version_info[:2])"
    assert subprocess.check_output([bin_folder / "python", "-c", version], text=True).strip() == python
    example = pack.removesuffix("-py315")
    command = [bin_folder / "python", "-m", "nbconvert", "--to", "notebook", "--execute", "--stdout"]
    done = subprocess.run(
        [*command, ROOT / "examples/packs" / f"{example}.ipynb"],
        env={**environment, "PATH": f"{bin_folder}:{few}"},
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    outputs = json.dumps([cell.get("outputs") for cell in json.loads(done.stdout)["cells"]])
    expected = {"data-science": "Correct: True", "data-engineering": "Built and tested: True"}
    assert expected.get(example, "application/vnd.plotly.v1+json") in outputs
    stop_all(url, user)


def session_environment(folder, user, team):
    home = str(folder / ".dev/sessions" / user / team.replace("/", "--") / "home")
    for process in psutil.process_iter():
        try:
            environment = process.environ()
        except psutil.Error, OSError:
            continue
        if environment.get("HOME") == home:
            return environment
    raise AssertionError("No session process found")


def stops(folder, user, team):
    for _ in range(40):
        time.sleep(0.5)
        try:
            session_environment(folder, user, team)
        except AssertionError:
            return True
    return False


def run_in_session(folder, user, team, code, **extra):
    """Run code the way a notebook in this session would, with exactly the environment it was given."""
    environment = {**session_environment(folder, user, team), **extra}
    python = Path(environment["PATH"].split(":")[0]) / "python"
    result = subprocess.run([python, "-c", code], env=environment, capture_output=True, text=True)
    return result.stdout.strip() or result.stderr.strip().splitlines()[-1]


SHOW = "from statsforge_sas import lib; w = lib('warehouse'); print(list(w))"
TOTALS = """
from statsforge_sas import lib
table = lib("warehouse")["alerts"].totals(by="region", stats={"amount": "sum"})
print(table.astype(object).where(table.notna(), None).values.tolist())
"""
SAVE = """
import pandas as pd
from statsforge_sas import lib
print(lib("warehouse")["made"].save(pd.DataFrame({"n": [1]})))
"""


def test_claims_decide_database_access(site):
    url, folder = site
    ana, _ = sign_in(url, "ana")
    start(ana, url, "ana", FRAUD)
    ben, _ = sign_in(url, "ben")
    start(ben, url, "ben", CREDIT)
    fay, _ = sign_in(url, "fay")
    start(fay, url, "fay", FRAUD)

    # The same library name leads each team to its own schema.
    assert "Alerts" in run_in_session(folder, "ana", FRAUD, SHOW)
    assert run_in_session(folder, "ben", CREDIT, SHOW) == "['accounts']"

    # The database does the counting, for readers too.
    for user in ("ana", "fay"):
        assert run_in_session(folder, user, FRAUD, TOTALS) == "[[None, 1, 980.0], ['EAST', 2, 163.75]]"
    assert "No table 'alerts'" in run_in_session(folder, "ben", CREDIT, TOTALS)

    # Members save, readers don't, and the reader sees what the member saved.
    assert run_in_session(folder, "ana", FRAUD, SAVE) == "1"
    assert "made" in run_in_session(folder, "fay", FRAUD, SHOW)
    assert "read this library but not change it" in run_in_session(folder, "fay", FRAUD, SAVE)
    assert "made" not in run_in_session(folder, "ben", CREDIT, SHOW)

    # Claiming another team in the environment changes nothing, and no password is there to find.
    fake = {"STATSFORGE_TEAM": CREDIT, "JUPYTERHUB_USER": "ben", "JUPYTERHUB_SERVER_NAME": "x"}
    assert "Alerts" in run_in_session(folder, "ana", FRAUD, SHOW, **fake)
    given = json.dumps(session_environment(folder, "ana", FRAUD))
    assert "sf_read" not in given and "sf_write" not in given and "DATABASE" not in given

    # A personal token isn't a session.
    referer = {"Referer": f"{url}/hub/home"}
    parameters = {"_xsrf": xsrf(ana, "/hub/")}
    made = ana.post(f"{url}/hub/api/users/ana/tokens", params=parameters, headers=referer, json={}, timeout=30)
    refused = run_in_session(folder, "ana", FRAUD, SHOW, JUPYTERHUB_API_TOKEN=made.json()["token"])
    assert "Only a Statsforge session" in refused
    assert "expired" in run_in_session(folder, "ana", FRAUD, SHOW, JUPYTERHUB_API_TOKEN="nonsense")


LAKE = """
import sys
import pandas as pd
from statsforge_sas import DataError, lib
lake = lib("lake")
try:
    if "save" in sys.argv:
        lake["made"] = pd.DataFrame({"n": [1, 2, 3], "team": sys.argv[-1]})
    print(list(lake), lake["made"].read(where=[("n", ">", 1)]).values.tolist())
except (DataError, KeyError) as refused:
    print("refused:", refused)
"""


def test_claims_decide_object_storage_access(site, s3_server):
    url, folder = site
    for user, team in (("ana", FRAUD), ("fay", FRAUD), ("ben", CREDIT)):
        browser, _ = sign_in(url, user)
        start(browser, url, user, team)

    def lake(user, team, *words):
        code = LAKE.replace("sys.argv", repr(["x", *words]))
        return run_in_session(folder, user, team, code)

    # Readers read what members save, and the same name is a different table in another team.
    assert "read this library but not change it" in lake("fay", FRAUD, "save", "fay")
    assert lake("ana", FRAUD, "save", "ana") == "['made'] [[2, 'ana'], [3, 'ana']]"
    assert lake("fay", FRAUD) == "['made'] [[2, 'ana'], [3, 'ana']]"
    assert "No table 'made'" in lake("ben", CREDIT)
    assert lake("ben", CREDIT, "save", "ben") == "['made'] [[2, 'ben'], [3, 'ben']]"
    assert lake("fay", FRAUD) == "['made'] [[2, 'ana'], [3, 'ana']]"

    # The key stays with the gateway.
    _, keys, _ = s3_server
    given = json.dumps(session_environment(folder, "ana", FRAUD))
    assert not any(key in given for key in (keys[1], "object-storage"))


def audited(folder, event: str = "", about: dict | None = None) -> list[dict]:
    """The audit records of one event with these attributes. They are lines among all others in the log."""
    lines = (folder / "log.txt").read_text().splitlines()
    records = [json.loads(line) for line in lines if line.startswith("{") and '"statsforge.audit"' in line]
    return [
        one
        for one in records
        if (not event or one["event_name"] == f"statsforge.{event}")
        and (about or {}).items() <= one["attributes"].items()
    ]


def in_session(folder, user, team, code):
    """Every line that the code printed, or its error."""
    environment = session_environment(folder, user, team)
    python = Path(environment["PATH"].split(":")[0]) / "python"
    done = subprocess.run([python, "-c", code], env=environment, capture_output=True, text=True, timeout=300)
    return done.stdout + done.stderr


JOB = """
import os
from statsforge_sas import DataError, jobs, lib
print("tables", "Alerts" in list(lib("warehouse")), jobs.parameters())
print("home", os.listdir(os.path.expanduser("~")))
print("writes", lib("warehouse")["by_job"].save(__import__("pandas").DataFrame({"n": [1]})))
try:
    print(lib("credit"))
except Exception as error:
    print("other team:", type(error).__name__)
try:
    jobs.create("again", __file__)
except jobs.JobError as error:
    print("jobs:", error)
"""


def test_a_job_runs_as_the_team(site):
    url, folder = site
    for user, team in (("ana", FRAUD), ("fay", FRAUD), ("ben", CREDIT)):
        assert isinstance(start(stop_all(url, user), url, user, team), str)
    program = folder / "job.py"
    program.write_text(JOB)
    ask = "from statsforge_sas import jobs\n"
    create = f"{ask}jobs.create('nightly', {str(program)!r}, '0 17 * * *', 'America/Chicago', {{'day': 1}})\n"
    made = in_session(folder, "ana", FRAUD, create + "print(jobs.all_jobs().iloc[0].to_dict())")
    assert "'next run': '" in made and "17:00" in made, made
    # Whoever changes the file afterwards doesn't change the job.
    program.write_text("raise SystemExit('changed')")
    ran = in_session(folder, "ana", FRAUD, ask + "jobs.log(jobs.run('nightly', wait=True))")
    assert "tables True {'day': 1}" in ran and "writes 1" in ran and "[succeeded]" in ran, ran
    assert "other team: " in ran and "jobs: A job can't manage jobs." in ran
    assert not any(name in ran for name in ("work", "starter", "getting-started"))  # nobody's own files

    # Readers can look and stop, and another team sees nothing.
    looked = in_session(folder, "fay", FRAUD, ask + "print(jobs.runs()['state'].tolist()); jobs.run('nightly')")
    assert "['succeeded']" in looked and "Readers can look at jobs" in looked
    other = in_session(
        folder, "ben", CREDIT, ask + "print(len(jobs.all_jobs()), len(jobs.runs())); jobs.look('nightly')"
    )
    assert "0 0" in other and "No job called" in other
    run_id = in_session(folder, "ana", FRAUD, ask + "print(jobs.runs()['run'][0])").strip()
    stolen = in_session(folder, "ben", CREDIT, ask + f"jobs.log({run_id!r})")
    assert "No such run" in stolen
    assert "already a job" in in_session(folder, "ana", FRAUD, create)


def test_the_job_of_the_course_works_as_its_lesson_says(site):
    """Someone copies these blocks into cells. They aren't cells, because they use the team's real list of jobs."""
    url, folder = site
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    lesson = ROOT / "packages/sas-compat/src/statsforge_sas/course/lessons/4-2-scheduled-jobs.md"
    text = lesson.read_text()
    program = text[text.index("program = '") : text.index("write_text(program)")] + "write_text(program)"
    blocks = re.findall(r"^```py\n(.*?)^```$", text, re.M | re.S)
    assert len(blocks) == 6 and "monthly-deposits" in blocks[-1]
    before = f"""
import os
from pathlib import Path
import pandas as pd
from statsforge_sas import jobs, lib
from statsforge_sas.course import data, progress
data.make(progress.folder() / "data")
os.chdir({str(folder)!r})
{program}
for month in ["jan", "feb"]:
    lib("course")[f"payments_{{month}}"].read().to_csv(f"payments_{{month}}.csv", index=False)
"""
    done = in_session(folder, "ana", FRAUD, before + "\n".join(blocks[:-1]) + "\nprint(len(jobs.all_jobs()), 'left')")
    assert "Deposits of feb: 32,220.71" in done and "[succeeded]" in done, done
    assert "payments_mar.csv" in done and "[failed]" in done, done
    team = folder / ".dev" / "teams" / "retail-banking--fraud-analytics"
    assert not (team / "course-abc").exists()
    listed = "\nfrom statsforge_sas import jobs; print(jobs.all_jobs().to_dict())"
    assert "course-abc" not in in_session(folder, "ana", FRAUD, listed)
    # The settings of a real one are right too.
    made = in_session(folder, "ana", FRAUD, before + blocks[-1] + listed + "\njobs.delete('monthly-deposits')")
    assert "05:00" in made and "Traceback" not in made, made


def test_a_notebook_job_keeps_what_it_showed(site):
    url, folder = site
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    cell = {"cell_type": "code", "id": "a", "source": "6 * 7", "metadata": {}, "outputs": [], "execution_count": None}
    file = folder / "report.ipynb"
    file.write_text(json.dumps({"cells": [cell], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}))
    code = f"""
from statsforge_sas import jobs
jobs.create("report", {str(file)!r})
print(jobs.output(jobs.run("report", wait=True), {str(folder / "result.ipynb")!r}))
"""
    done = in_session(folder, "ana", FRAUD, code)
    assert (folder / "result.ipynb").exists(), done
    assert json.loads((folder / "result.ipynb").read_text())["cells"][0]["outputs"][0]["data"]["text/plain"] == ["42"]


def test_a_job_stops_when_the_accounts_access_goes(site):
    url, folder = site
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    (folder / "slow.py").write_text("import time\nprint('begun', flush=True)\ntime.sleep(300)\n")
    ask = "from statsforge_sas import jobs\n"
    run_id = in_session(
        folder, "ana", FRAUD, ask + f"jobs.create('slow', {str(folder / 'slow.py')!r})\nprint(jobs.run('slow'))"
    ).split()[-1]

    def state():
        return in_session(
            folder, "ana", FRAUD, ask + "print(jobs.runs('slow')[['state', 'reason']].values.tolist()[0])"
        )

    for _ in range(40):
        if "running" in (seen := state()):
            break
        time.sleep(2)
    assert "running" in seen, seen
    file = folder / ".dev" / "users.json"
    before = file.read_text()
    try:
        file.write_text(json.dumps({**json.loads(before), "client:statsforge-dev-fraud-jobs": []}))
        for _ in range(40):
            if "failed" in (seen := state()):
                break
            time.sleep(2)
        assert "its access was removed" in seen, seen
        refused = in_session(folder, "ana", FRAUD, ask + "jobs.run('slow')")
        assert "job account has no entitlement" in refused
    finally:
        file.write_text(before)
    # What it wrote before is still there.
    assert run_id in (folder / "log.txt").read_text()


def test_a_failed_job_is_tried_again_and_then_people_hear(site, postgres_server):
    url, folder = site
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    tries = "print('secret'); from pathlib import Path; import os\n"
    tries += "Path(os.environ['STATSFORGE_TEAM_FOLDER'], 'tried').open('a').write('x')\nraise SystemExit(3)"
    (folder / "fails.py").write_text(tries)
    ask = "from statsforge_sas import jobs\n"
    in_session(folder, "ana", FRAUD, ask + "jobs.try_alert('ana@example.com')")
    for _ in range(40):
        if (folder / ".dev/mail").exists():
            break
        time.sleep(1)
    (tried,) = (folder / ".dev/mail").iterdir()
    assert "Subject: [Statsforge] This is a test (Fraud Analytics)" in tried.read_text()
    shutil.rmtree(folder / ".dev/mail")
    options = "schedule='0 0 1 1 *', time_zone='America/Chicago', retries=1, retry_minutes=0"
    create = f"jobs.create('fails', {str(folder / 'fails.py')!r}, {options}, notify="
    assert "can't get email from here" in in_session(folder, "ana", FRAUD, ask + create + "'x@elsewhere.org')")
    made = in_session(folder, "ana", FRAUD, ask + f"print({create}'ops@example.com'))")
    assert "Tells: ops@example.com" in made, made
    # Someone who waits for it sees both tries, and gets no email.
    waited = in_session(folder, "ana", FRAUD, ask + "jobs.run('fails', wait=True)")
    assert "The program ended with code 3" in waited, waited
    team = folder / ".dev" / "teams" / "retail-banking--fraud-analytics"
    assert (team / "tried").read_text() == "xx"
    mail = folder / ".dev" / "mail"
    assert not mail.exists()
    # Now as if its time had come.
    with psycopg.connect(postgres_server) as connection:
        due = "UPDATE statsforge.statsforge_jobs SET next_at = '2026-01-01 06:00' WHERE name = 'fails'"
        assert connection.execute(due).rowcount == 1
    for _ in range(90):
        if mail.exists() and list(mail.iterdir()):
            break
        time.sleep(1)
    (file,) = mail.iterdir()
    text = file.read_text()
    assert "Subject: [Statsforge] fails failed (Fraud Analytics)" in text and "Attempts: 2" in text
    assert "secret" not in text
    assert (team / "tried").read_text() == "xxxx"


def test_jobs_follow_each_other_and_go_on_from_the_one_that_failed(site):
    url, folder = site
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    team = folder / ".dev" / "teams" / "retail-banking--fraud-analytics"
    here = "import os; from pathlib import Path; team = Path(os.environ['STATSFORGE_TEAM_FOLDER'])\n"
    (folder / "arrive.py").write_text(
        f"{here}from statsforge_sas import jobs\njobs.wait_for_file(team / 'in.csv', settled=1, every=1)"
    )
    (folder / "count.py").write_text(f"{here}(team / 'n').write_text(str(len((team / 'wrong').read_text())))")
    (folder / "tell.py").write_text(f"{here}print('counted', (team / 'n').read_text())")
    ask = f"from statsforge_sas import jobs\nfolder = {str(folder)!r}\n"
    code = """
jobs.create("arrive", folder + "/arrive.py")
jobs.create("count", folder + "/count.py", after="arrive")
jobs.create("tell", folder + "/tell.py", after=["count"])
try:
    jobs.create("arrive", folder + "/arrive.py", after="tell", replace=True)
except jobs.JobError as error:
    print(error)
try:
    jobs.delete("count")
except jobs.JobError as error:
    print(error)
jobs.run("arrive", followers=True)
"""
    made = in_session(folder, "ana", FRAUD, ask + code)
    assert "start each other forever" in made and "Change or delete what comes after it first: tell" in made, made

    def ended(name, state):
        show = f"found = jobs.runs({name!r}); print(found[['run', 'state']].values.tolist()[:1])"
        for _ in range(60):
            if repr(state) in (seen := in_session(folder, "ana", FRAUD, ask + show)):
                return seen.split("'")[1]
            time.sleep(1.5)
        raise AssertionError((name, state, seen))

    ended("arrive", "running")
    (team / "in.csv").write_text("a,b")
    failed = ended("count", "failed")
    shown = in_session(
        folder, "ana", FRAUD, ask + "print(jobs.all_jobs()[['job', 'schedule', 'waits for']].to_string())"
    )
    assert "After count" in shown and "[]" in in_session(
        folder, "ana", FRAUD, ask + "print(jobs.runs('tell')['run'].tolist())"
    )
    # Correct the job, and go on from there.
    fix = "jobs.create('count', folder + '/count.py', after='arrive', replace=True)"
    (folder / "count.py").write_text(f"{here}(team / 'n').write_text(str(len((team / 'in.csv').read_text())))")
    again = in_session(folder, "ana", FRAUD, ask + f"{fix}\njobs.rerun({failed!r}, wait=True)")
    assert again == "", again
    last = ended("tell", "succeeded")
    assert "counted 3" in in_session(folder, "ana", FRAUD, ask + f"jobs.log({last!r})")
    assert "has run again since then" in in_session(folder, "ana", FRAUD, ask + f"jobs.rerun({failed!r})")


def test_another_scheduler_runs_a_job_and_reads_its_result(site):
    url, folder = site
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    lines = ["from statsforge_sas import jobs", "print('for', jobs.scheduled_time())"]
    (folder / "outside.py").write_text("\n".join([*lines, "raise SystemExit(jobs.parameters()['code'])"]))
    ask = f"from statsforge_sas import jobs\nfile = {str(folder / 'outside.py')!r}\n"
    made = "jobs.create('good', file, parameters={'code': 0})\n"
    made += "jobs.create('bad', file, parameters={'code': 3}, retries=1, retry_minutes=0)"
    assert in_session(folder, "ana", FRAUD, ask + made) == ""
    secret = folder / "scheduler-secret"
    secret.write_text("dev-only-not-a-secret-for-jobs")

    def command(team, job, *more):
        code = "from statsforge.main import main; raise SystemExit(main())"
        signed = ["--url", url, "--client-id", "statsforge-dev-scheduler", "--secret-file", str(secret)]
        line = [sys.executable, "-c", code, "job", "run", team, job, *signed, *more]
        done = subprocess.run(line, capture_output=True, text=True, timeout=200)
        return done.returncode, done.stdout + done.stderr

    code, said = command(FRAUD, "good", "--due", "2026-12-30T17:00:00-06:00")
    assert code == 0 and "for 2026-12-30 23:00:00+00:00" in said, said
    code, said = command(FRAUD, "bad", "--token-url", "http://127.0.0.1:18090/token")
    assert code == 1 and "ended with code 3" in said, said
    # Its own entitlements, and the other team's settings, keep it to one team.
    assert command(CREDIT, "good")[0] == 3
    assert command(FRAUD, "nothing")[0] == 3

    base = f"{url}/hub/api/statsforge/teams/{FRAUD}"
    ours = {"auth": ("statsforge-dev-scheduler", secret.read_text())}
    for wrong in ({}, {"auth": ("statsforge-dev-scheduler", "wrong")}, {"auth": ("statsforge-dev", "x")}):
        assert requests.post(f"{base}/jobs/good/run", json={}, **wrong, timeout=60).status_code == 401
    # The same key gives the same run, even once it has ended.
    first, second = (
        requests.post(f"{base}/jobs/good/run", json={"key": "k"}, **ours, timeout=60).json()["id"] for _ in range(2)
    )
    assert first == second
    for _ in range(60):
        result = requests.get(f"{base}/runs/{first}/result", **ours, timeout=60)
        if result.status_code != 202:
            break
        time.sleep(1)
    assert result.status_code == 200 and result.json()["state"] == "succeeded"
    who = {"user.name": "scheduler:statsforge-dev-scheduler", "statsforge.actor.type": "scheduler"}
    assert audited(folder, "job.ask", who)


MANIFEST = """
name = "reports"
[jobs.nightly-report]
file = "jobs/report.py"
pack = "data-science"
schedule = "0 17 * * *"
time_zone = "America/Chicago"
[jobs.after-report]
file = "jobs/after.py"
pack = "data-science"
after = "nightly-report"
"""


def test_a_release_goes_from_git_to_jobs_and_to_peoples_folders(site, tmp_path):
    url, folder = site
    for user in ("ana", "fay"):
        assert isinstance(start(stop_all(url, user), url, user, FRAUD), str)
    work, secret = tmp_path / "reports", tmp_path / "secret"
    (work / "jobs").mkdir(parents=True)
    secret.write_text("dev-only-not-a-secret-for-jobs")

    def git(*command):
        subprocess.run(["git", "-C", str(work), *command], check=True, capture_output=True)

    def commit(version, author="ana@example.com"):
        (work / "statsforge-jobs.toml").write_text(MANIFEST)
        (work / "shared.py").write_text(f"VERSION = {version}")
        (work / "jobs/report.py").write_text("import shared; print('version', shared.VERSION)")
        (work / "jobs/after.py").write_text("print('after')")
        git("add", "-A")
        git("-c", f"user.email={author}", "-c", "user.name=x", "commit", "-qm", f"version {version}")

    def statsforge(*command):
        code = "from statsforge.main import main; raise SystemExit(main())"
        signed = ["--url", url, "--client-id", "statsforge-dev-pipeline", "--secret-file", str(secret)]
        done = subprocess.run([sys.executable, "-c", code, *command, *signed], capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    def push(*more):
        return statsforge("release", "push", FRAUD, str(work), *more)

    git("init", "-q")
    commit(1)
    assert push("--to", "prod") == (3, "statsforge: This is 'dev', and the release is meant for 'prod'.\n")
    code, said = push("--to", "dev", "--check")
    assert code == 0 and "added: nightly-report, after-report" in said, said
    code, said = push("--to", "dev")
    assert code == 0 and "Sent reports 1" in said and "It is in use." in said, said
    assert push("--to", "dev")[1].startswith("Sent reports 1")  # again changes nothing

    ask = "from statsforge_sas import jobs\n"
    ran = in_session(folder, "ana", FRAUD, ask + "jobs.log(jobs.run('nightly-report', wait=True))")
    assert "version 1" in ran and "[succeeded]" in ran, ran
    by_hand = "jobs.create('nightly-report', 'x.py', replace=True)"
    in_session(folder, "ana", FRAUD, "open('x.py', 'w').write('1')")
    assert "Change it in Git instead" in in_session(folder, "ana", FRAUD, ask + by_hand)
    assert "Change it in Git instead" in in_session(folder, "ana", FRAUD, ask + "jobs.delete('after-report')")
    # Another client of ours, and another team.
    signed = {"auth": ("statsforge-dev-scheduler", secret.read_text())}
    api = f"{url}/hub/api/statsforge/teams"
    assert requests.post(f"{api}/{FRAUD}/releases", json={}, **signed, timeout=60).status_code == 401
    assert statsforge("release", "rollback", CREDIT, "reports")[0] == 3

    def seen(user):
        """What this person's JupyterLab shows, which is a copy of their own."""
        home = Path(session_environment(folder, user, FRAUD)["STATSFORGE_RELEASES"])
        return (home / "reports/shared.py").read_text() if (home / "reports").exists() else ""

    def soon(user, version):
        for _ in range(80):
            if seen(user) == f"VERSION = {version}":
                return True
            time.sleep(1)
        return False

    assert soon("ana", 1) and soon("fay", 1)
    commit(2)
    code, said = push("--to", "dev", "--label", "v2")
    assert code == 0 and "same: nightly-report, after-report" in said, said
    assert soon("ana", 2)
    code, said = statsforge("release", "rollback", FRAUD, "reports")
    assert code == 0 and "In use now: reports 1" in said, said
    ran = in_session(folder, "ana", FRAUD, ask + "jobs.log(jobs.run('nightly-report', wait=True))")
    assert "version 1" in ran, ran
    assert "reports 1" in in_session(folder, "fay", FRAUD, ask + "print(jobs.releases().to_string())")
    # Readers look, and members go forward again.
    assert "Readers can look" in in_session(folder, "fay", FRAUD, ask + "jobs.rollback('reports')")
    assert "reports 2" in in_session(folder, "ana", FRAUD, ask + "print(jobs.rollback('reports', 2))")
    # The example in the repository, from its first commit to its report.
    example = tmp_path / "example"
    shutil.copytree(ROOT / "examples/team-repository", example, ignore=shutil.ignore_patterns("__pycache__"))
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "first"]):
        who = ["-c", "user.email=ana@example.com", "-c", "user.name=Ana"]
        subprocess.run(["git", "-C", str(example), *who, *command], check=True)
    code, said = statsforge("release", "push", FRAUD, str(example), "--to", "dev")
    assert code == 0 and "added: load-alerts, daily-report" in said, said
    ran = in_session(folder, "ana", FRAUD, ask + "jobs.log(jobs.run('load-alerts', wait=True))")
    assert "Kept " in ran and "[succeeded]" in ran, ran
    ran = in_session(folder, "ana", FRAUD, ask + "jobs.log(jobs.run('daily-report', wait=True))")
    assert "large alerts in EAST" in ran and "[succeeded]" in ran, ran
    assert audited(folder, "release.rollback", {"user.name": "releaser:statsforge-dev-pipeline"})


def test_a_job_that_can_see_more_needs_approval_from_someone_who_can_too(site):
    url, folder = site
    file, member = folder / ".dev" / "users.json", "statsforge:retail-banking:fraud-analytics:member"
    before = file.read_text()
    changed = {"client:statsforge-dev-fraud-jobs": [member, "app:all-customers"], "gil": [member]}
    file.write_text(json.dumps({**json.loads(before), **changed, "ivy": [member, "app:all-customers"]}))
    (folder / "see.py").write_text(CUSTOMERS)
    ask = "from statsforge_sas import jobs\n"
    try:
        for user in ("gil", "ivy"):
            assert isinstance(start(sign_in(url, user)[0], url, user, FRAUD), str)
        made = in_session(folder, "gil", FRAUD, ask + f"print(jobs.create('see', {str(folder / 'see.py')!r}))")
        assert "Needs approval, because it can see: app:all-customers" in made, made
        assert "needs approval first" in in_session(folder, "gil", FRAUD, ask + "jobs.run('see')")
        approve = ask + "jobs.approve(jobs.look('see'))"
        assert "other than the author" in in_session(folder, "gil", FRAUD, approve)
        assert in_session(folder, "ivy", FRAUD, approve) == ""
        ran = in_session(folder, "gil", FRAUD, ask + "run = jobs.run('see', wait=True)\njobs.log(run)")
        assert "hidden from you" in ran
        ran = in_session(folder, "ivy", FRAUD, ask + "jobs.log(jobs.runs('see')['run'][0])")
        assert "[1, 2, 3] 1111222233334444 []" in ran
        # A release from a pipeline that can't see it waits too, and its author can't approve it.
        bundle = io.BytesIO()
        with tarfile.open(fileobj=bundle, mode="w:gz") as archive:
            manifest = 'name = "wide"\n[jobs.wide]\nfile = "see.py"\npack = "data-science"\n'
            for name, text in (("statsforge-jobs.toml", manifest), ("see.py", CUSTOMERS)):
                member = tarfile.TarInfo(name)
                member.size = len(text)
                archive.addfile(member, io.BytesIO(text.encode()))
        sent = {"environment": "dev", "commit": "a" * 40, "bundle": base64.b64encode(bundle.getvalue()).decode()}
        answer = requests.post(
            f"{url}/hub/api/statsforge/teams/{FRAUD}/releases",
            json=sent | {"author": "ivy@example.com"},
            auth=("statsforge-dev-pipeline", "dev-only-not-a-secret-for-jobs"),
            timeout=60,
        ).json()
        assert answer["state"] == "waiting", answer
        yes = ask + f"jobs.approve_release(jobs.look_at_release({answer['id']!r}))"
        assert "can see more than you" in in_session(folder, "gil", FRAUD, yes)
        assert "other than the author" in in_session(folder, "ivy", FRAUD, yes)
        assert "No job called 'wide'" in in_session(folder, "ivy", FRAUD, ask + "jobs.look('wide')")
        assert in_session(folder, "ivy", FRAUD, ask + f"jobs.reject_release({answer['id']!r})") == ""
        # A change starts over.
        again = f"jobs.create('see', {str(folder / 'see.py')!r}, replace=True)\njobs.run('see')"
        assert "needs approval first" in in_session(folder, "gil", FRAUD, ask + again)
    finally:
        for name in ("gil", "ivy"):
            stop_all(url, name)
        file.write_text(before)


CUSTOMERS = """
import warnings
from statsforge_sas import LimitedData, lib
with warnings.catch_warnings(record=True) as told:
    warnings.simplefilter("always")
    table = lib("warehouse")["customers"].read(columns=["id", "account"], where=[("id", "<", 4)])
print(sorted(table["id"]), table["account"].min(), [w.category is LimitedData for w in told])
"""


def test_claims_decide_which_rows_and_columns(site):
    url, folder = site
    file, member = folder / ".dev" / "users.json", "statsforge:retail-banking:fraud-analytics:member"
    before = file.read_text()
    people = {
        "gil": ([member], "[] nan [True]"),
        "hal": ([member, "app:east"], "[1, 3] **** [True]"),
        "ivy": ([member, "app:all-customers"], "[1, 2, 3] 1111222233334444 []"),
    }
    file.write_text(json.dumps({**json.loads(before), **{name: claims for name, (claims, _) in people.items()}}))
    try:
        for name, (_, sees) in people.items():
            browser, _ = sign_in(url, name)
            started = start(browser, url, name, FRAUD)
            assert isinstance(started, str), started.text
            assert run_in_session(folder, name, FRAUD, CUSTOMERS) == sees
        # Losing the claim takes effect in a session that is already running.
        file.write_text(json.dumps({**json.loads(before), "ivy": [member], "hal": [member], "gil": [member]}))
        for _ in range(60):
            time.sleep(1)
            if (sees := run_in_session(folder, "ivy", FRAUD, CUSTOMERS)) == "[] nan [True]":
                break
        assert sees == "[] nan [True]"
        assert audited(folder, "data.read", {"user.name": "hal", "statsforge.rules": ["customers"]})
    finally:
        for name in people:
            stop_all(url, name)
        file.write_text(before)


def test_people_see_statsforge(site):
    url, _ = site
    stop_all(url, "ana")  # or the team page goes straight to a session that is still running
    browser, _ = sign_in(url, "ana")
    pages = {name: browser.get(f"{url}/hub/{name}", timeout=30).text for name in ("spawn", "home", "nowhere")}
    pages["login"] = requests.get(f"{url}/hub/login", timeout=30).text
    for name, page in pages.items():
        assert "Statsforge" in page.partition("</title>")[0].rpartition("<title>")[2], name
        assert "data:image/svg+xml;base64," in page and "JupyterHub logo" not in page and "favicon.ico" not in page, (
            name
        )
    assert "Start a session" in pages["spawn"] and "Server Options" not in pages["spawn"]
    assert "moons" not in pages["nowhere"]

    base = start(browser, url, "ana", FRAUD)
    assert isinstance(base, str), base.text
    try:
        page = browser.get(base + "lab", timeout=60).text
        config = json.loads(page.partition('type="application/json">')[2].partition("</script>")[0])
        assert config["statsforge"] is True and config["hubServerUser"] == "ana"  # JupyterHub's own part is there too
        assert "@jupyterlab/application-extension:logo" in config["disabledExtensions"]
        icon = browser.get(base + "static/favicons/favicon.ico", timeout=30).content
        assert icon == (ROOT / "packages/sas-compat/src/statsforge_sas/static/favicons/favicon.ico").read_bytes()
    finally:
        stop_all(url, "ana")


def test_the_data_viewer_follows_the_same_rules(site):
    url, folder = site
    file, member = folder / ".dev" / "users.json", "statsforge:retail-banking:fraud-analytics:member"
    before = file.read_text()
    file.write_text(json.dumps({**json.loads(before), "hal": [member, "app:east"]}))
    try:
        browser, _ = sign_in(url, "hal")
        base = start(browser, url, "hal", FRAUD)
        assert isinstance(base, str), base.text
        found = browser.get(base + "statsforge/libraries", timeout=30).json()["libraries"]
        assert {"name": "warehouse", "kind": "Database"} in found
        tables = browser.get(base + "statsforge/tables?library=warehouse", timeout=30).json()["tables"]
        assert "customers" in tables

        def rows(table, *where):
            token = next(one.value for one in browser.cookies if one.name == "_xsrf" and "/user/hal/" in one.path)
            asked = {"library": "warehouse", "table": table, "where": where}
            return browser.post(base + "statsforge/rows", json=asked, headers={"X-XSRFToken": token}, timeout=60)

        seen = rows("customers").json()
        account = [one["name"] for one in seen["columns"]].index("account")
        assert seen["rows"] and all(row[account] is None or "*" in row[account] for row in seen["rows"])
        assert any("only part of 'customers'" in note for note in seen["notes"])
        # Looking for what is hidden finds nothing.
        assert rows("customers", ["account", "=", "1111222233334444"]).json()["rows"] == []
        assert rows("customers", ["account", "contains", "11112222"]).json()["rows"] == []
        assert rows("customers", ["region", "=", "WEST"]).json()["rows"] == []

        def ids(*where):
            return [row[0] for row in rows("alerts", *where).json()["rows"]]

        assert ids(["opened", ">=", "2026-01-31"]) == ids(["seen", ">", "2026-01-06"]) == ["3"]
        assert ids(["amount", "=", "980"]) == ids(["region", "missing", ""]) == ["2"]
        assert ids(["region", "contains", "AS"], ["amount", "<", "$1,000"]) == ["1", "3"]
        shown = [(one["name"], one["label"], one["kind"]) for one in rows("alerts").json()["columns"]]
        assert ("amount", "Amount in dollars", "number") in shown and ("opened", "", "date") in shown
        assert rows("nothing").status_code == 400

        def analyze(table, task, *where, **choices):
            token = next(one.value for one in browser.cookies if one.name == "_xsrf" and "/user/hal/" in one.path)
            asked = {"library": "warehouse", "table": table, "task": task, "choices": choices, "where": where}
            return browser.post(base + "statsforge/tasks", json=asked, headers={"X-XSRFToken": token}, timeout=120)

        # A form that writes Python gets the same rows, and its code works in a notebook.
        offered = [one["name"] for one in browser.get(base + "statsforge/tasks", timeout=30).json()["tasks"]]
        assert offered[0] == "means" and "chart" in offered
        made = analyze("customers", "freq", down="region").json()
        assert "EAST" in made["html"] and "WEST" not in made["html"], made
        assert any("only part of 'customers'" in note for note in made["notes"])
        made = analyze("alerts", "totals", ["amount", "<", "1000"], rows=["region"], value="amount", statistics=["sum"])
        assert "Amount in dollars" in made.json()["html"], made.text
        said = in_session(folder, "hal", FRAUD, made.json()["code"] + "print(report.parts[0][1].columns[1].values)")
        assert "[" in said and "Error" not in said, said
        # The course needs no setup. Its notebook is in the folder that JupyterLab shows, and its data is there.
        token = next(one.value for one in browser.cookies if one.name == "_xsrf" and "/user/hal/" in one.path)
        opened = browser.post(
            base + "statsforge/course",
            json={"lesson": "1-1-your-first-notebook"},
            headers={"X-XSRFToken": token},
            timeout=60,
        ).json()
        assert "path" in opened, opened
        kept = browser.get(base + "api/contents/" + opened["path"] + "?content=0", timeout=30)
        assert opened["path"].startswith("home/statsforge-course/") and kept.status_code == 200, (opened, kept.text)
        said = in_session(
            folder, "hal", FRAUD, "from statsforge_sas import lib; print(len(lib('course')['accounts'].read()))"
        )
        assert "60" in said, said

        # Tables are joined with the same access.
        joins = [{"library": "warehouse", "table": "customers", "on": [["region", "region"]], "keep": "inner"}]
        about = {"library": "warehouse", "table": "alerts", "task": "freq", "choices": {"down": "account"}, "where": []}
        token = next(one.value for one in browser.cookies if one.name == "_xsrf" and "/user/hal/" in one.path)
        send = {"headers": {"X-XSRFToken": token}, "timeout": 120}
        made = browser.post(base + "statsforge/tasks", json=about | {"joins": joins}, **send).json()
        assert "have a match in customers" in made["said"] and "1111222233334444" not in made["html"], made
        assert any("only part of 'customers'" in note for note in made["notes"])
        found = browser.get(base + "statsforge/columns?library=warehouse&table=customers", timeout=60).json()
        assert "region" in [one["name"] for one in found["columns"]]

        # Saved for the team, it is a choice that others make with their own access.
        token = next(one.value for one in browser.cookies if one.name == "_xsrf" and "/user/hal/" in one.path)
        about = {"library": "warehouse", "table": "alerts", "task": "freq", "choices": {"down": "region"}, "where": []}
        send = {"url": base + "statsforge/saved-tasks", "headers": {"X-XSRFToken": token}, "timeout": 30}
        for shared in (True, False):
            kept = browser.post(json=about | {"name": "Regions", "shared": shared}, **send)
            assert kept.status_code == 200, kept.text
        assert browser.post(json=about | {"name": "Regions", "shared": True}, **send).status_code == 409
        listed = browser.get(base + "statsforge/saved-tasks", timeout=30).json()
        assert [one["shared"] for one in listed["saved"]] == [False, True] and listed["share"] is True
        assert "doesn't hold numbers" in analyze("alerts", "means", var=["region"]).json()["message"]
        refused = browser.get(base + "statsforge/tables?library=credit", timeout=30)
        assert refused.status_code == 400 and "No library 'credit'" in refused.json()["message"]

        # Someone else can't use it.
        other, _ = sign_in(url, "ben")
        assert other.get(base + "statsforge/libraries", timeout=30).status_code in (403, 404)
        assert requests.get(base + "statsforge/tables?library=warehouse", timeout=30).status_code in (403, 404)
    finally:
        stop_all(url, "hal")
        file.write_text(before)


def ask(address, certificate=None):
    """The status that an address answers with, or None if it hangs up."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return requests.get(address, timeout=10, verify=False, cert=certificate).status_code  # noqa: S501
    except requests.ConnectionError:
        return None


def test_connections_are_encrypted(site):
    url, folder = site
    for user, team in (("ana", FRAUD), ("ben", CREDIT)):
        stop_all(url, user)
        assert isinstance(start(sign_in(url, user)[0], url, user, team), str)
    ana, ben = session_environment(folder, "ana", FRAUD), session_environment(folder, "ben", CREDIT)
    assert "STATSFORGE_SESSION_CERTIFICATE" not in ana  # notebooks get the files, not the text

    def files(environment):
        return environment["JUPYTERHUB_SSL_CERTFILE"], environment["JUPYTERHUB_SSL_KEYFILE"]

    hub = folder / ".dev/run/certificates-in-use/hub"
    hubs_own = (str(hub / "tls.crt"), str(hub / "tls.key"))
    host = ana["JUPYTERHUB_SERVICE_URL"].split("/user/")[0]
    session, hub_health = f"{host}/user/ana/api", "https://127.0.0.1:18081/hub/health"
    routes = "https://127.0.0.1:18001/api/routes"
    gateways = [f"https://127.0.0.1:{port}/health" for port in (18082, 18083)]
    for address in (session, hub_health, routes, *gateways):
        assert ask(address.replace("https://", "http://")) is None, address
    for address in (session, hub_health, routes):
        assert ask(address) is None, address  # a caller without a certificate
    assert ask(hub_health, files(ana)) == 200
    assert ask(session, hubs_own) == 200
    # One session can't open another, even where nothing else is in the way.
    assert ask(session, files(ben)) is None
    # The gateways' own certificates are signed by the authority that sessions trust.
    assert [requests.get(one, timeout=10, verify=ana["STATSFORGE_CA"]).status_code for one in gateways] == [200, 200]


def test_a_notebook_runs_through_the_encrypted_proxy(site):
    """A kernel talks to the browser over a WebSocket, which takes a different path through the proxy."""
    from tornado.httpclient import HTTPRequest
    from tornado.websocket import websocket_connect

    url, _ = site
    stop_all(url, "ana")
    browser, _ = sign_in(url, "ana")
    base = start(browser, url, "ana", FRAUD)
    headers = {"X-XSRFToken": xsrf(browser, base.removeprefix(url)), "Referer": base + "lab"}
    kernel = browser.post(base + "api/kernels", json={"name": "python3"}, headers=headers, timeout=60).json()
    about = {"msg_id": "1", "session": "check", "username": "", "msg_type": "execute_request", "version": "5.3"}
    content = {"code": "print(6 * 7)", "silent": False, "store_history": False, "allow_stdin": False}
    message = {"header": about, "parent_header": {}, "metadata": {}, "content": content, "channel": "shell"}
    address = base + f"api/kernels/{kernel['id']}/channels"

    async def run():
        cookies = browser.prepare_request(requests.Request("GET", address)).headers["Cookie"]
        headers = {"Cookie": cookies, "Origin": url}
        socket = await websocket_connect(HTTPRequest(address.replace("http://", "ws://"), headers=headers))
        await socket.write_message(json.dumps(message))
        while True:
            answer = json.loads(await asyncio.wait_for(socket.read_message(), 60))
            if answer["msg_type"] == "stream":
                return answer["content"]["text"]

    assert asyncio.run(run()) == "42\n"
    stop_all(url, "ana")


def test_no_process_has_a_secret_in_its_environment(site):
    """The proxy's own token is the one exception, because the proxy can't read a file."""
    _, folder = site
    files = {file for file in (folder / ".dev" / "secrets").rglob("*") if file.is_file()}
    secrets = {file.read_text().strip(): file.name for file in files}
    checked = 0
    for process in psutil.process_iter():
        try:
            environment, command = process.environ(), " ".join(process.cmdline())
        except psutil.Error, OSError:
            continue
        if environment.get("STATSFORGE_SETTINGS") != str(folder / "statsforge.toml"):
            continue
        checked += 1
        allowed = {"proxy-token"} if "configurable-http-proxy" in command else set()
        found = {
            name for value in (*environment.values(), command) for secret, name in secrets.items() if secret in value
        }
        assert found <= allowed, (command, found)
    assert checked >= 4  # the hub, its proxy and both gateways


def test_hub_tables_stay_in_the_app_schema(site, postgres, postgres_server):
    url, _ = site
    sign_in(url, "ana")
    with psycopg.connect(postgres_server) as connection:
        rows = connection.execute("SELECT schemaname FROM pg_tables WHERE tablename IN ('users', 'spawners')")
        assert {schema for (schema,) in rows} == {"statsforge"}
        assert connection.execute("SELECT count(*) FROM statsforge.users WHERE name = 'ana'").fetchone() == (1,)
    # The role that serves every read can't see them, whatever the gateway is asked to do.
    with psycopg.connect(postgres[0]) as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        connection.execute("SELECT * FROM statsforge.users")


def test_a_forged_team_is_refused(site):
    url, _ = site
    browser, _ = sign_in(url, "ana")
    response = start(browser, url, "ana", CREDIT, name="forged")
    assert response.status_code == 403
    assert "have access to that team" in response.text

    # The same request through the API, which skips the form.
    response = browser.post(
        f"{url}/hub/api/users/ana/servers/forged",
        params={"_xsrf": xsrf(browser, "/hub/")},
        json={"team": CREDIT, "pack": PACK},
        headers={"Referer": f"{url}/hub/home"},
        timeout=30,
    )
    assert response.status_code == 403
    assert "have access to that team" in response.json()["message"]
    model = browser.get(f"{url}/hub/api/users/ana", headers={"Referer": f"{url}/hub/home"}, timeout=30).json()
    assert "forged" not in {name for name, server in model["servers"].items() if server["ready"]}


def test_no_entitlement_means_no_access(site):
    url, _ = site
    _, response = sign_in(url, "dee")
    assert response.status_code == 403


def test_a_team_that_is_not_set_up_waits(site):
    url, _ = site
    browser, _ = sign_in(url, "eli")
    page = browser.get(f"{url}/hub/spawn", timeout=30).text
    assert re.search("teams aren.{1,8}t set up yet", page)


def stop_all(url, user):
    browser, _ = sign_in(url, user)
    headers, api = {"Referer": f"{url}/hub/home"}, f"{url}/hub/api/users/{user}"
    for _ in range(60):
        servers = browser.get(api, headers=headers, timeout=30).json()["servers"]
        if not any(server["ready"] or server["pending"] for server in servers.values()):
            return browser
        for name, server in servers.items():
            if server["ready"]:
                path = f"{api}/servers/{name}" if name else f"{api}/server"
                browser.delete(path, params={"_xsrf": xsrf(browser, "/hub/")}, headers=headers, timeout=30)
        time.sleep(0.5)
    raise AssertionError(f"{user} still has sessions")


def test_launches_at_the_same_moment_fill_the_limit_exactly(site):
    """Eight requests arrive together for a team that may run five sessions."""
    url, _ = site
    browsers = {user: stop_all(url, user) for user in ("ana", "fay", "cam")}
    # One person may have four named sessions, and an earlier test used one of Ana's.
    counts = {"ana": 3, "fay": 4, "cam": 1}
    launches = [(user, f"burst{number}") for user, count in counts.items() for number in range(count)]

    def launch(item):
        user, name = item
        return browsers[user].post(
            f"{url}/hub/api/users/{user}/servers/{name}",
            params={"_xsrf": xsrf(browsers[user], "/hub/")},
            json={"team": FRAUD, "pack": PACK},
            headers={"Referer": f"{url}/hub/home"},
            timeout=90,
        )

    with ThreadPoolExecutor(len(launches)) as pool:
        responses = list(pool.map(launch, launches))
    outcomes = sorted(response.status_code // 100 for response in responses)
    assert outcomes == [2] * 5 + [4] * 3, [(r.status_code, r.text[:200]) for r in responses]
    messages = {response.json()["message"] for response in responses if not response.ok}
    assert messages == {"Fraud Analytics is already running its limit of sessions."}

    # A refused launch leaves nothing behind, so it can start once there is a place.
    refused = launches[[response.ok for response in responses].index(False)]
    assert launch(refused).status_code == 403
    for user in browsers:
        stop_all(url, user)
    assert launch(refused).ok
    stop_all(url, refused[0])


def test_a_wrong_client_secret_is_refused(site):
    """The hub reads its secret for each sign-in, so correcting the file is enough."""
    url, folder = site
    file = folder / ".dev" / "secrets" / "hub" / "oidc-client-secret"
    before = file.read_text()
    try:
        file.write_text("wrong")
        _, refused = sign_in(url, "ana")
        assert refused.status_code == 503
        assert "accept this copy of Statsforge" in refused.text
        assert "Check client_id and token_auth_method" in (folder / "log.txt").read_text()
    finally:
        file.write_text(before)
    assert sign_in(url, "ana")[1].ok


def test_an_idle_session_stops_but_an_outage_stops_nothing(site):
    """Nothing here visits the hub or uses data while the sessions are being watched."""
    url, folder = site
    browser = stop_all(url, "ben")
    base = start(browser, url, "ben", CREDIT)
    assert isinstance(base, str), base.text
    file = folder / ".dev" / "users.json"
    before = file.read_text()
    try:
        file.write_text("{")  # the test IdP now fails every request
        time.sleep(6)
        assert session_environment(folder, "ben", CREDIT)
        # The session and the hub stay usable, but no new session starts.
        assert browser.get(base + "api/contents/", timeout=30).ok
        assert browser.get(f"{url}/hub/api/user", headers={"Referer": f"{url}/hub/home"}, timeout=30).ok
        assert "accounts" in run_in_session(folder, "ben", CREDIT, SHOW)
        refused = browser.post(
            f"{url}/hub/api/users/ben/servers/new",
            params={"_xsrf": xsrf(browser, "/hub/")},
            json={"team": CREDIT, "pack": PACK},
            headers={"Referer": f"{url}/hub/home"},
            timeout=60,
        )
        assert (refused.status_code, "sign-in service" in refused.text) == (503, True), refused.text

        file.write_text(json.dumps({**json.loads(before), "ben": []}))
        assert stops(folder, "ben", CREDIT)
    finally:
        file.write_text(before)


def test_a_session_that_nobody_uses_stops(site):
    url, folder = site
    file, brief = folder / ".dev" / "users.json", "commercial-banking/quick-look"
    before = file.read_text()
    file.write_text(json.dumps({**json.loads(before), "kim": ["statsforge:commercial-banking:quick-look:member"]}))
    try:
        browser, _ = sign_in(url, "kim")
        base = start(browser, url, "kim", brief)
        assert isinstance(base, str), base.text
        for _ in range(30):  # an open tab keeps asking for things like this, and doesn't count
            if not browser.get(base + "api/kernels", timeout=30).ok or not session_environment(folder, "kim", brief):
                break
            time.sleep(1)
        assert stops(folder, "kim", brief)
    finally:
        file.write_text(before)


def test_becoming_a_reader_stops_a_session_that_can_write(site):
    url, folder = site
    browser = stop_all(url, "ben")
    assert isinstance(start(browser, url, "ben", CREDIT), str)
    file = folder / ".dev" / "users.json"
    before = file.read_text()
    try:
        users = json.loads(before)
        file.write_text(json.dumps({**users, "ben": [grant.replace(":member", ":reader") for grant in users["ben"]]}))
        assert stops(folder, "ben", CREDIT)
        browser = stop_all(url, "ben")  # waits until the hub has finished cleaning up
        # The next session starts as a reader's, so later checks leave it alone.
        assert isinstance(start(browser, url, "ben", CREDIT), str)
        time.sleep(5)
        assert session_environment(folder, "ben", CREDIT)
    finally:
        file.write_text(before)


def test_removing_a_role_stops_the_session(site):
    url, folder = site
    browser, _ = sign_in(url, "cam")
    credit = start(browser, url, "cam", CREDIT, name="credit")
    fraud = start(browser, url, "cam", FRAUD, name="fraud")
    assert isinstance(credit, str) and isinstance(fraud, str)

    given = session_environment(folder, "cam", CREDIT)
    gateway = f"{given['STATSFORGE_DATA_URL']}/v1/libraries/warehouse/tables"
    headers = {"Authorization": f"token {given['JUPYTERHUB_API_TOKEN']}"}
    assert requests.get(gateway, headers=headers, timeout=30, verify=given["STATSFORGE_CA"]).json() == {
        "tables": ["accounts"]
    }

    file = folder / ".dev" / "users.json"
    users = json.loads(file.read_text())
    users["cam"] = [grant for grant in users["cam"] if "credit-risk" not in grant]
    file.write_text(json.dumps(users))

    # The session is idle and nobody visits the hub. Using data is enough to trigger the recheck.
    time.sleep(12)
    requests.get(gateway, headers=headers, timeout=30, verify=given["STATSFORGE_CA"])
    assert requests.get(gateway, headers=headers, timeout=30, verify=given["STATSFORGE_CA"]).status_code in (401, 403)

    for _ in range(40):
        time.sleep(1.1)
        model = browser.get(f"{url}/hub/api/users/cam", headers={"Referer": f"{url}/hub/home"}, timeout=30).json()
        running = {name for name, server in model["servers"].items() if server["ready"]}
        if running == {"fraud"}:
            break
    assert running == {"fraud"}
    assert start(browser, url, "cam", CREDIT, name="again").status_code == 403


def test_git_in_a_session_without_a_password_or_token(site, tmp_path):
    url, folder = site
    browsers = {user: stop_all(url, user) for user in ("ana", "cam")}
    for user, browser in browsers.items():
        assert isinstance(start(browser, url, user, FRAUD), str)

    def connect(user):
        """What someone does in the browser: open the page, press Connect, and allow it."""
        browser = browsers[user]
        page = browser.get(f"{url}/hub/git", timeout=30)
        assert "Fraud Analytics: acme-fraud" in page.text and "/hub/git/github/connect" in page.text
        there = browser.post(f"{url}/hub/git/github/connect", data={"_xsrf": xsrf(browser, "/hub/")}, timeout=30)
        assert there.url.startswith("http://127.0.0.1:18091/login/oauth/authorize"), there.url
        return browser.get(f"{there.url}&user={user}", timeout=30)

    def git(user, *command, place=""):
        environment = {**session_environment(folder, user, FRAUD), "GIT_TERMINAL_PROMPT": "0"}
        environment = {
            name: value for name, value in environment.items() if not name.startswith(("GIT_AUTHOR", "GIT_COMM"))
        }
        program = Path(environment["PATH"].split(":")[0]) / "git"
        done = subprocess.run(
            [program, *command], env=environment, cwd=Path(environment["HOME"]) / place, capture_output=True, text=True
        )
        return done.returncode, done.stdout + done.stderr

    reports = "http://127.0.0.1:18091/acme-fraud/reports"
    code, said = git("ana", "clone", reports)
    assert code and f"Connect your account at {url}/hub/git" in said, said
    page = connect("ana")
    assert page.url == f"{url}/hub/git" and "Connected as <strong>ana-dev</strong>" in page.text
    code, said = git("ana", "clone", reports)
    assert code == 0, said
    home = Path(session_environment(folder, "ana", FRAUD)["HOME"])
    work = home / "reports"
    for _ in range(80):
        if "Ana" in git("ana", "config", "user.name")[1]:
            break
        time.sleep(0.5)
    # A release from here, whose author GitHub knows only by an address of its own.
    (work / "statsforge-jobs.toml").write_text(
        'name = "from-git"\n[jobs.one]\nfile = "one.py"\npack = "data-science"\n'
    )
    (work / "one.py").write_text("print(1)\n")
    for command in (["add", "-A"], ["commit", "-qm", "Add a job"], ["push"]):
        code, said = git("ana", *command, place="reports")
        assert code == 0, said
    author = git("ana", "log", "-1", "--format=%ae", place="reports")[1].strip()
    assert author == "1+ana-dev@users.noreply.127.0.0.1"

    # JupyterLab's own Git button does the same.
    browser, base = browsers["cam"], f"{url}/user/cam/"
    connect("cam")
    asked = {"clone_url": reports, "versioning": True, "submodules": False}
    headers = {"X-XSRFToken": xsrf(browser, "/user/cam/")}
    answer = browser.post(f"{base}git/home/clone", json=asked, headers=headers, timeout=60)
    assert answer.ok, answer.text
    theirs = Path(session_environment(folder, "cam", FRAUD)["HOME"])
    assert (theirs / "reports/one.py").exists()

    # Nothing that a session can see holds the real token, and it can't ask for one.
    secret = re.compile(rb"gh[ur]_[0-9a-f]{36}")
    for place in (home, theirs, folder / ".dev/run/sessions"):
        for file in [one for one in place.rglob("*") if one.is_file()]:
            assert not secret.search(file.read_bytes()), file
    environment = session_environment(folder, "ana", FRAUD)
    assert "ghu_" not in str(environment)
    ask = "from statsforge_sas.jobs import ask_hub\nprint(ask_hub('GET', 'git/github/token?person=ana').status_code)"
    assert in_session(folder, "ana", FRAUD, ask).strip() == "403"

    # An answer from GitHub that someone else started connects nothing.
    stranger = f"{url}/hub/git/callback?code=x&state=y"
    assert "started somewhere else" in browsers["ana"].get(stranger, timeout=30).text
    # A page elsewhere can't press the button for her.
    assert browsers["ana"].post(f"{url}/hub/git/github/disconnect", timeout=30).status_code == 403

    browsers["ana"].post(f"{url}/hub/git/github/disconnect", data={"_xsrf": xsrf(browsers["ana"], "/hub/")}, timeout=30)
    time.sleep(31)  # the gateway remembers a token for this long
    code, said = git("ana", "fetch", place="reports")
    assert code and "isn't connected" in said, said
    log = (folder / "log.txt").read_text()
    for event in ("git.connect", "git.push", "git.fetch", "git.disconnect"):
        assert audited(folder, event), event
    assert not secret.search(log.encode())


def inventory(folder, *command) -> str:
    """What an administrator sees, next to the hub."""
    secrets = {"STATSFORGE_SECRETS": str(folder / ".dev/secrets/hub")}
    line = [sys.executable, "-m", "statsforge_hub.inventory", *command]
    done = subprocess.run(line, cwd=folder, env=os.environ | secrets, capture_output=True, text=True)
    return done.stdout + done.stderr


def small_package() -> tuple[bytes, dict]:
    """A conda package with one text file in it."""

    def packed(files):
        sink = io.BytesIO()
        with tarfile.open(fileobj=sink, mode="w") as archive:
            for name, content in files.items():
                about = tarfile.TarInfo(name)
                about.size = len(content)
                archive.addfile(about, io.BytesIO(content))
        return zstd.compress(sink.getvalue())

    text = b"still here"
    index = {"name": "vanishing", "version": "1.0", "build": "0", "build_number": 0, "depends": []}
    index |= {"subdir": "noarch", "noarch": "generic"}
    path = {"_path": "share/vanishing.txt", "path_type": "hardlink", "size_in_bytes": len(text)}
    path["sha256"] = hashlib.sha256(text).hexdigest()
    paths = {"paths": [path], "paths_version": 1}
    about = {"info/index.json": json.dumps(index).encode(), "info/paths.json": json.dumps(paths).encode()}
    sink = io.BytesIO()
    with zipfile.ZipFile(sink, "w") as package:
        package.writestr("metadata.json", '{"conda_pkg_format_version": 2}')
        package.writestr("pkg-vanishing-1.0-0.tar.zst", packed({"share/vanishing.txt": text}))
        package.writestr("info-vanishing-1.0-0.tar.zst", packed(about))
    return sink.getvalue(), index


@pytest.fixture
def small_channel(tmp_path):
    folder = tmp_path / "channels/small/noarch"
    folder.mkdir(parents=True)
    content, index = small_package()
    file = folder / "vanishing-1.0-0.conda"
    file.write_bytes(content)
    index |= {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
    (folder / "repodata.json").write_text(json.dumps({"packages": {}, "packages.conda": {file.name: index}}))
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path / "channels"))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 18099), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield file
    server.shutdown()
    server.server_close()


@pytest.fixture
def vulnerabilities():
    """The hub's tests have pretend databases, which know something about pillow 9.5.0."""
    file = ROOT / "packages/hub/tests/test_sbom.py"
    found = importlib.util.spec_from_file_location("sbom_tests", file)
    module = importlib.util.module_from_spec(found)
    found.loader.exec_module(module)
    with module.databases(18098):
        yield module


def test_a_release_with_packages_of_its_own(site, tmp_path, small_channel, vulnerabilities):
    """Another Python than the pack's, exactly as its lock file says, for a program and for a notebook."""
    url, folder = site
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    work, secret = tmp_path / "own", tmp_path / "secret"
    (work / "models").mkdir(parents=True)
    secret.write_text("dev-only-not-a-secret-for-jobs")
    (work / "models/pixi.toml").write_text(
        '[workspace]\nname = "own"\nchannels = ["conda-forge", "' + SMALL + '"]\n'
        'platforms = ["linux-64", "linux-aarch64", "osx-arm64"]\n'
        '[dependencies]\npython = "3.13.*"\nipykernel = "*"\nvanishing = "*"\n[pypi-dependencies]\ncowsay = "*"\n'
    )
    show = "import cowsay, sys, helper; print('python', sys.version_info[:2], helper.x, 'data-science' in sys.prefix)"
    (work / "helper.py").write_text("x = 7")
    (work / "program.py").write_text(show)
    cell = {"cell_type": "code", "id": "a", "source": show, "metadata": {}, "outputs": [], "execution_count": None}
    kernel = {"kernelspec": {"name": "pixi-kernel-python3", "display_name": "x", "language": "python"}}
    book = {"cells": [cell], "metadata": kernel, "nbformat": 4, "nbformat_minor": 5}
    (work / "book.ipynb").write_text(json.dumps(book))
    manifest = 'name = "own"\n' + "".join(
        f'[jobs.{name}]\nfile = "{file}"\npack = "data-science"\nproject = "models"\n'
        for name, file in (("own-program", "program.py"), ("own-notebook", "book.ipynb"))
    )
    (work / "statsforge-jobs.toml").write_text(manifest)

    def send(*more):
        for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
            who = ["-c", "user.email=ana@example.com", "-c", "user.name=Ana"]
            subprocess.run(["git", "-C", str(work), *who, *command], check=True)
        code = "from statsforge.main import main; raise SystemExit(main())"
        line = ["release", "push", FRAUD, str(work), "--to", "dev", "--url", url, *more]
        line += ["--client-id", "statsforge-dev-pipeline", "--secret-file", str(secret)]
        done = subprocess.run([sys.executable, "-c", code, *line], capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    code, said = send()
    assert code and "there is no pixi.toml with a pixi.lock in 'models'" in said, said
    subprocess.run(["pixi", "lock", "--manifest-path", str(work / "models")], check=True, capture_output=True)
    code, said = send()
    assert code == 0 and "added: own-program, own-notebook" in said, said
    ask = "from statsforge_sas import jobs\n"
    ran = in_session(folder, "ana", FRAUD, ask + "jobs.log(jobs.run('own-program', wait=True))")
    assert "python (3, 13) 7 False" in ran and "[succeeded]" in ran, ran
    ran = in_session(
        folder, "ana", FRAUD, ask + f"jobs.output(jobs.run('own-notebook', wait=True), {str(tmp_path / 'out.ipynb')!r})"
    )
    assert "python (3, 13) 7 False" in (tmp_path / "out.ipynb").read_text(), ran
    assert "Packages: its own, in models/pixi.lock" in in_session(
        folder, "ana", FRAUD, ask + "print(jobs.look('own-program'))"
    )
    # The lock file names the public addresses, and everything still came through the gateway.
    fetched = [one["attributes"] for one in audited(folder, "package.download", {"statsforge.actor.type": "job"})]
    for file in ("python-3.13", "cowsay-"):
        assert any(one["statsforge.target.name"].startswith(file) for one in fetched), file
    # A package disappears from its channel. The job stops, and only a repeat of an old run gets the copy.
    first = in_session(folder, "ana", FRAUD, ask + "print(jobs.runs('own-program').iloc[0]['run'])").split()[-1]
    kept = folder / ".dev/kept"
    for _ in range(60):
        if list(kept.glob("small/noarch/vanishing-*")) and list(kept.glob("conda-forge/*/python-3.13*")):
            break
        time.sleep(1)
    else:
        pytest.fail((folder / "log.txt").read_text()[-3000:])
    small_channel.unlink()
    for place in (Path.home() / ".cache", folder):
        for found in list(place.rglob("vanishing-1.0-0*")):
            if kept not in found.parents:
                shutil.rmtree(found) if found.is_dir() else found.unlink(missing_ok=True)
    ran = in_session(folder, "ana", FRAUD, ask + "jobs.log(jobs.run('own-program'))\n" + WAIT_AND_SHOW)
    assert "couldn't be installed, so the job didn't start" in ran and "[failed]" in ran, ran
    ran = in_session(folder, "ana", FRAUD, ask + f"print(jobs.repeat({first!r}))")
    assert "done again: succeeded" in ran, ran
    about = {"statsforge.source": "small", "statsforge.kept_copy": True}
    assert audited(folder, "package.download", about | {"statsforge.target.name": "vanishing-1.0-0.conda"})
    # Exactly which packages that run had, and who else used one of them.
    ask_for = f"from statsforge_sas import sbom\nmade = sbom(run={first!r}, check=True)\n"
    ran = in_session(folder, "ana", FRAUD, ask_for + "print(made, sorted(made.packages['package']))")
    assert "'cowsay'" in ran and "'vanishing'" in ran and "'polars'" not in ran and "exploited: 0" in ran, ran
    assert isinstance(start(stop_all(url, "ben"), url, "ben", CREDIT), str)
    assert "no record of this run" in in_session(folder, "ben", CREDIT, ask_for)
    ran = in_session(
        folder, "ana", FRAUD, "from statsforge_sas import sbom\nprint(sbom(), 'polars' in str(sbom().document))"
    )
    assert "SBOM of session" in ran and "True" in ran, ran
    ran = inventory(folder, "uses", "vanishing")
    assert f"vanishing\t1.0\tconda\t{FRAUD}\town-program" in ran, ran
    # The same packages, and one with a known, exploited vulnerability. It is only looked at here.
    file = work / "models/pixi.lock"
    good = file.read_text()
    file.write_text(vulnerabilities.LOCK.decode())
    code, said = send("--check")
    assert code == 0 and "Warning: pillow 9.5.0 has a vulnerability that is known to be exploited" in said, said
    file.write_text(good)
    # Someone changed what is wanted, and forgot the lock file. Nothing is made up instead.
    file = work / "models/pixi.toml"
    file.write_text(file.read_text() + 'rich = "*"\n')
    assert send()[0] == 0
    ran = in_session(folder, "ana", FRAUD, ask + "jobs.log(jobs.run('own-program'))\n" + WAIT_AND_SHOW)
    assert "couldn't be installed, so the job didn't start" in ran and "[failed]" in ran, ran


WAIT_AND_SHOW = """
import time
while (newest := jobs.runs('own-program').iloc[0])['state'] in ('waiting', 'starting', 'running'):
    time.sleep(1)
jobs.log(newest['run'])
"""


MADE = """
import pandas as pd
from statsforge_sas import history, lib
from statsforge_sas.report import Report
warehouse = lib("warehouse")
alerts = warehouse["alerts"].read(where=[("region", "=", "EAST")])
sas = lib("fraud")["alerts"].read()
warehouse["history_east"].save(alerts, mode="replace")
report = Report("East")
report.table(alerts)
report.save({file!r})
"""


def test_a_result_leads_back_to_how_it_was_made(site, tmp_path):
    url, folder = site
    for user in ("ana", "fay", "ben"):
        team = CREDIT if user == "ben" else FRAUD
        assert isinstance(start(stop_all(url, user), url, user, team), str)
    home = Path(session_environment(folder, "ana", FRAUD)["HOME"])
    script = home / "make_east.py"
    script.write_text(MADE.format(file=str(home / "east.xlsx")))
    environment = session_environment(folder, "ana", FRAUD)
    python = Path(environment["PATH"].split(":")[0]) / "python"
    done = subprocess.run([python, str(script)], env=environment, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr

    def look(user, what, show="", team=FRAUD):
        return in_session(folder, user, team, f"from statsforge_sas import history\nprint(history({what!r}){show})")

    said = look("ana", "warehouse.history_east")
    assert "By hand: ana, in home/make_east.py" in said and "Packages: data-science " in said, said
    assert "  warehouse.alerts, " in said and "(part of it)" in said and "EAST" not in said, said
    assert "  fraud.alerts (reported by the session)" in said, said
    # The report too, under another name, and by the number in its properties.
    shutil.copy(home / "east.xlsx", home / "sent by email.xlsx")
    said = look("ana", str(home / "sent by email.xlsx"))
    assert "Report saved" in said and "warehouse.alerts" in said, said
    from openpyxl import load_workbook

    number = load_workbook(home / "east.xlsx").properties.description.rpartition(" ")[2]
    said = look("ana", number, ".made.__len__()")
    assert said.strip() == "2", said  # the table and the report

    # A job goes on from there, and the hub itself knows everything about it.
    (folder / "next.py").write_text(
        "from statsforge_sas import lib\nw = lib('warehouse')\n"
        "w['history_total'].save(w['history_east'].totals(by='region'), mode='replace')\n"
    )
    ask = "from statsforge_sas import jobs\n"
    file = str(folder / "next.py")
    make = f"jobs.create('history-next', {file!r}, replace=True)\nprint(jobs.run('history-next', wait=True))"
    run = in_session(folder, "ana", FRAUD, ask + make).strip()
    said = look("fay", "warehouse.history_total")
    assert f"By the job history-next, run {run}" in said and "from a job made by hand" in said, said
    assert "warehouse.history_east" in said and "saved again" not in said, said
    assert "Used for: warehouse.history_total" in look("ana", "warehouse.history_east")
    tree = look("ana", "warehouse.history_total", ".tree()")
    assert [line.split(",")[0].strip() for line in tree.strip().splitlines()] == [
        *("warehouse.history_total", "warehouse.history_east", "warehouse.alerts", "fraud.alerts"),
    ]
    # Then the source is saved again.
    assert subprocess.run([python, str(script)], env=environment).returncode == 0
    assert "(saved again since)" in look("ana", "warehouse.history_total")

    # Another team has a library of the same name, and sees nothing of this.
    assert "Nothing is recorded" in look("ben", "warehouse.history_total", team=CREDIT)
    assert look("ben", number, ".made", team=CREDIT).strip() == "[]"
    # A session can't add what only the gateway may say, or pass off a table as reported.
    try_to = "from statsforge_sas.jobs import ask_hub\n"
    event = {"person": "ana", "team": FRAUD, "server": "", "started": "", "program": "", "kind": "save"}
    event |= {"library": "warehouse", "table": "alerts"}
    body = {"events": [event]}
    assert (
        in_session(
            folder, "ana", FRAUD, try_to + f"print(ask_hub('POST', 'history/records', json={body!r}).status_code)"
        ).strip()
        == "403"
    )
    body = {"program": "", "events": [{"kind": "read", "name": "warehouse.alerts"}]}
    assert (
        in_session(
            folder, "ana", FRAUD, try_to + f"print(ask_hub('POST', 'history/reported', json={body!r}).status_code)"
        ).strip()
        == "400"
    )


REPORTS = """
from statsforge_sas import lib
from statsforge_sas.report import Report
w = lib("warehouse")
source = w["rep_source"].read()
total = w["rep_source"].totals(stats={"n": "sum"})
w["rep_result"].save(source[source["n"] > 1], mode="replace")
print("read back", len(w["rep_result"].read()), "tables", "rep_result" in list(w))
w["rep_log"].save(total, mode="append")
report = Report("Result")
report.table(source)
report.save("../../team/rep_result.xlsx")
"""


def test_a_run_done_again_changes_nothing_and_says_what_differs(site, tmp_path):
    url, folder = site
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    ask = "import pandas as pd\nfrom statsforge_sas import history, jobs, lib\nw = lib('warehouse')\n"

    def session(code):
        return in_session(folder, "ana", FRAUD, ask + code)

    def source(*numbers):
        return f"w['rep_source'].save(pd.DataFrame({{'n': {list(numbers)}}}), mode='replace')\n"

    file = tmp_path / "rep.py"
    # A job's home has the same layout as a person's, so the team folder is beside it.
    team = Path(session_environment(folder, "ana", FRAUD)["STATSFORGE_TEAM_FOLDER"])
    file.write_text(REPORTS.replace("../../team", str(team)))
    empty = "w['rep_log'].save(pd.DataFrame({'rows': [0], 'n_sum': [0]}), mode='replace')\n"
    make = f"jobs.create('rep-job', {str(file)!r}, replace=True)\nprint(jobs.run('rep-job', wait=True))"
    said = session(source(1, 2, 3) + empty + make)
    run = said.strip().splitlines()[-1]
    assert re.fullmatch("[0-9a-f]{16}", run), said
    report, before = team / "rep_result.xlsx", (team / "rep_result.xlsx").read_bytes()

    said = session(f"again = jobs.repeat({run!r})\nprint(again.same, again)")
    assert said.startswith("True The job rep-job") and "Packages: the same, data-science" in said, said
    assert "warehouse.rep_source: the same, 3 rows" in said and "warehouse.rep_result: the same, 2 rows" in said, said
    assert "No table or file was changed." in said and report.read_bytes() == before
    # It read back what it had saved itself, and nothing of that is in the database.
    look = "print(len(w['rep_log'].read()), len(history('warehouse.rep_result').made), len(w['rep_result'].read()))"
    assert session(look).split() == ["2", "1", "2"]

    # Now the data changes, and so does the job. The old code runs, with the data of today or of that day.
    file.write_text("print('new code')")
    session(source(1, 2, 3, 4) + f"jobs.create('rep-job', {str(file)!r}, replace=True)")
    said = session(f"again = jobs.repeat({run!r})\nprint(again.same, again)")
    assert said.startswith("False") and "warehouse.rep_source: different, 3 rows then and 4 rows now" in said, said
    assert "warehouse.rep_result: different, 2 rows then and 3 rows now" in said, said
    said = session(f"again = jobs.repeat({run!r}, inputs='then')\nprint(again.same, again)")
    assert said.startswith("True") and "warehouse.rep_source: the same, 3 rows" in said, said
    assert session(look).split() == ["2", "1", "2"] and report.read_bytes() == before

    # The job itself can be gone. The record is enough.
    said = session(f"jobs.delete('rep-job')\nprint(jobs.repeat({run!r}, inputs='then').same)")
    assert said.strip().endswith("True"), said
    table = session("print(jobs.runs('rep-job')['repeats'].tolist())")
    assert table.count(run) == 4, table

    by_hand = session("print(history('warehouse.rep_source').made[0]['record'])").strip()
    assert "Only a job's run can be repeated" in session(f"jobs.repeat({by_hand!r})")
    assert "no record of this run" in session("jobs.repeat('0123456789abcdef')")
    assert audited(folder, "job.repeat") and audited(folder, "data.compare")
    kept = [path for path in (folder / ".dev/copies").rglob("*.arrow")]
    assert len(kept) >= 2 and all(FRAUD in str(path) for path in kept)


def test_everything_that_matters_is_in_the_audit_records(site):
    """Across the hub and both gateways, with one format and one trace for each run."""
    url, folder = site
    browser = stop_all(url, "ana")
    assert isinstance(start(browser, url, "ana", FRAUD), str)
    assert start(stop_all(url, "ben"), url, "ben", FRAUD).status_code == 403
    sign_in(url, "dee")
    code = """
from pathlib import Path
from statsforge_sas import jobs, lib
warehouse = lib("warehouse")
warehouse["alerts"].read(limit=2)
Path("/tmp/audited.py").write_text("from statsforge_sas import lib; print(len(lib('warehouse')['alerts'].read()))")
jobs.create("audited", "/tmp/audited.py", replace=True)
run = jobs.run("audited", wait=True)
jobs.delete("audited")
print("run", run)
"""
    run = in_session(folder, "ana", FRAUD, code).split()[-1]
    # Someone with a session asks another team's library.
    given = session_environment(folder, "ana", FRAUD)
    theirs = f"{given['STATSFORGE_DATA_URL']}/v1/libraries/lake-of-credit/tables"
    token = {"Authorization": f"token {given['JUPYTERHUB_API_TOKEN']}"}
    assert requests.get(theirs, headers=token, timeout=30, verify=given["STATSFORGE_CA"]).status_code == 404
    browser.get(f"{url}/hub/logout", timeout=30)

    who = {"user.name": "ana"}
    for event, about in (
        ("service.start", {"statsforge.target.name": "hub"}),
        ("service.start", {"statsforge.target.name": "data-gateway"}),
        ("service.start", {"statsforge.target.name": "package-gateway"}),
        ("sign-in", who | {"statsforge.result": "success"}),
        ("sign-in", {"user.name": "dee", "statsforge.result": "refused"}),
        ("sign-out", who),
        ("session.start", who | {"statsforge.team": FRAUD, "statsforge.access": "write"}),
        ("session.start", {"user.name": "ben", "statsforge.team": FRAUD, "statsforge.result": "refused"}),
        ("data.read", who | {"statsforge.target.name": "warehouse.alerts", "statsforge.rows": 2}),
        ("data.look", who | {"statsforge.target.name": "lake-of-credit", "statsforge.result": "refused"}),
        ("job.save", who | {"statsforge.target.name": "audited"}),
        ("job.delete", who | {"statsforge.target.name": "audited"}),
    ):
        assert audited(folder, event, about), (event, about)
    assert isinstance(stop_all(url, "ana"), requests.Session) and audited(folder, "session.stop", who)

    # The hub started it, the data gateway read for it, and the hub saw it end.
    (began,) = audited(folder, "job.start", {"statsforge.run": run})
    same = [one for one in audited(folder) if one["trace_id"] == began["trace_id"]]
    assert {one["event_name"] for one in same} >= {"statsforge.job.start", "statsforge.data.read", "statsforge.job.end"}
    assert {one["resource"]["service.name"] for one in same} == {"hub", "data-gateway"}

    numbers = {}
    for one in audited(folder):
        assert set(one) == {
            *("timestamp", "severity_text", "severity_number", "event_name", "body", "trace_id", "span_id"),
            *("trace_flags", "scope", "resource", "attributes"),
        }
        assert one["scope"]["name"] == "statsforge.audit" and one["resource"]["deployment.environment.name"] == "dev"
        numbers.setdefault(one["resource"]["service.instance.id"], []).append(
            one["attributes"]["statsforge.record.sequence"]
        )
    assert all(found == list(range(1, len(found) + 1)) for found in numbers.values())
    log = (folder / "log.txt").read_text()
    assert "The audit event" not in log and "no audit event" not in log


def test_the_page_for_administrators(site):
    """All for the platform's own, one team for that team's, and nothing for anybody else."""
    url, folder = site
    for person, team in (("ana", FRAUD), ("ben", CREDIT)):
        assert isinstance(start(stop_all(url, person), url, person, team), str)
    pat, _ = sign_in(url, "pat")
    ana, _ = sign_in(url, "ana")
    cam, _ = sign_in(url, "cam")
    page = f"{url}/hub/platform"
    assert 'href="/hub/platform"' in pat.get(f"{url}/hub/home").text
    assert 'href="/hub/platform"' not in ana.get(f"{url}/hub/home").text
    for place in ("", "/teams", "/packages", "/rules"):
        assert ana.get(page + place).status_code == 403
        assert pat.get(page + place).status_code == cam.get(page + place).status_code == 200
    everything, one_team = pat.get(page).text, cam.get(page).text
    assert "<td>ana" in everything and "<td>ben" in everything
    assert "<td>ana" in one_team and "<td>ben" not in one_team and "Credit Risk" not in one_team
    assert "Credit Risk" in pat.get(f"{page}/teams").text and "Credit Risk" not in cam.get(f"{page}/teams").text
    assert "conda-forge" in pat.get(f"{page}/packages").text and "customers" in pat.get(f"{page}/rules").text

    def stop(browser, person, shown):
        started = re.search(rf'name="person" value="{person}".*?name="started" value="([^"]+)"', shown, re.S)[1]
        about = {"person": person, "name": "", "started": started, "_xsrf": xsrf(browser, "/hub/")}
        return browser.post(f"{page}/stop-session", data=about, timeout=60)

    assert stop(ana, "ben", everything).status_code == 403
    assert stop(cam, "ben", everything).status_code == 404  # not a team of hers, even if she knows about it
    assert "The session is stopping" in stop(pat, "ben", everything).text
    assert "The session is stopping" in stop(cam, "ana", one_team).text
    for _ in range(60):
        if "Nobody has a session open" in pat.get(page).text:
            break
        time.sleep(0.5)
    assert stop(pat, "ben", everything).status_code == 404  # an old page can't stop something newer
    for who, whose in (("pat", "ben/"), ("cam", "ana/")):
        assert audited(folder, "session.stop", {"user.name": who, "statsforge.target.name": whose})
    # Her claim gives her no team, no data and none of JupyterHub's own rights.
    assert start(pat, url, "pat", FRAUD).status_code == 403
    assert pat.get(f"{url}/hub/admin").status_code == 403
    assert pat.get(f"{url}/hub/api/users", headers={"Referer": f"{url}/hub/home"}).status_code == 403


def test_every_part_logs_in_one_format(site):
    """The hub, the proxy, both gateways, sessions and kernels, so a collector needs one rule for all."""
    url, folder = site
    log = folder / "log.txt"
    before = len(log.read_text().splitlines())  # other tests make the pretend services complain, in text
    browser = stop_all(url, "ana")
    base = start(browser, url, "ana", FRAUD)
    headers = {"X-XSRFToken": xsrf(browser, base.removeprefix(url)), "Referer": base + "lab"}
    assert browser.post(base + "api/kernels", json={"name": "python3"}, headers=headers, timeout=60).ok
    for _ in range(30):
        lines = log.read_text().splitlines()
        if any('"IPKernelApp"' in line for line in lines[before:]):
            break
        time.sleep(1)
    stop_all(url, "ana")
    # `statsforge dev` itself talks to the person who started it.
    others = [line for line in lines[before:] if line.strip() and not line.startswith(("{", "[statsforge] "))]
    assert not others, others[:20]
    records = [json.loads(line) for line in lines if line.startswith("{")]
    services = {one["resource"]["service.name"] for one in records}
    assert services == {"hub", "proxy", "data-gateway", "package-gateway", "session"}
    for one in records:
        assert {"timestamp", "severity_text", "severity_number", "body", "scope", "resource", "attributes"} <= set(one)
    (kernel, *_) = [one for one in records if one["scope"]["name"] == "IPKernelApp"]
    assert kernel["severity_text"] == "WARN" and kernel["attributes"]["user.name"]
    assert kernel["attributes"]["statsforge.team"]


def test_settings_change_without_a_restart(site):
    """A new team, a limit, a data rule, and a team that goes away. A mistake changes nothing, and the page shows it."""
    url, folder = site
    file, users = folder / "statsforge.toml", folder / ".dev" / "users.json"
    before, people = file.read_text(), users.read_text()
    pat, _ = sign_in(url, "pat")
    page = f"{url}/hub/platform"

    def change(*pairs, more="", until):
        text = before + more
        for old, new in pairs:
            assert old in text, old
            text = text.replace(old, new, 1)
        file.write_text(text)
        for _ in range(60):
            if until():
                return
            time.sleep(0.5)
        raise AssertionError(pat.get(page).text)

    def shows(words, tab=""):
        return lambda: words in pat.get(page + tab).text

    new, title = "retail-banking/brand-new", 'title = "Credit Risk"'
    team = '\n[organizations.retail-banking.teams.brand-new]\ntitle = "Brand New"\n'
    rule = '\n[data.rules.alerts]\nschema = "fraud"\ntables = ["alerts"]\nhide = ["amount"]\n'
    read = "from statsforge_sas import lib\nprint(sorted(lib('warehouse')['alerts'].read().columns))"
    try:
        users.write_text(json.dumps({**json.loads(people), "lou": ["statsforge:retail-banking:brand-new:member"]}))
        lou, _ = sign_in(url, "lou")
        assert start(lou, url, "lou", new).status_code == 403
        change(more=team, until=shows("Brand New", "/teams"))
        assert isinstance(start(lou, url, "lou", new), str)
        assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
        assert "amount" in in_session(folder, "ana", FRAUD, read)

        change((title, f'{title}\nidle_hours = "long"'), more=team, until=shows("idle_hours must be a number"))
        change(('format = "json"', 'format = "text"'), more=team, until=shows("need a restart: logs.format"))
        cam, _ = sign_in(url, "cam")
        assert "logs.format" not in cam.get(page).text  # not hers to know

        change((title, f"{title}\nmax_hours = 7"), more=rule, until=shows("7 hours at the latest", "/teams"))
        assert "earlier settings are still in use" not in pat.get(page).text
        assert "Brand New" not in pat.get(f"{page}/teams").text
        for _ in range(40):  # each part reads the file for itself
            if "amount" not in (said := in_session(folder, "ana", FRAUD, read)):
                break
            time.sleep(0.5)
        assert "'region'" in said and "'amount'" not in said, said
        for part in ("hub", "data-gateway", "package-gateway"):
            changes = [one for one in audited(folder, "settings.change") if one["resource"]["service.name"] == part]
            assert "data.rules.alerts.hide" in changes[-1]["attributes"]["statsforge.changes"]
        assert start(lou, url, "lou", new, name="again").status_code == 403
        for _ in range(150):
            if audited(folder, "session.stop", {"statsforge.reason": "The team is no longer set up."}):
                break
            time.sleep(0.5)
        else:
            raise AssertionError("The session of a team that is gone still runs")
    finally:
        stop_all(url, "ana")
        users.write_text(people)
        change(until=lambda: "7 hours at the latest" not in pat.get(f"{page}/teams").text)


ON_DISK = """
import polars
from statsforge_sas import datastep, large, lib, procedures
warehouse = lib("warehouse")
alerts = warehouse["alerts"].on_disk()
print(alerts.columns == [one["name"] for one in warehouse["alerts"].columns])
print(len(alerts) == len(warehouse["alerts"].read()))
print(warehouse["alerts"].on_disk(columns=["id"], where=[["id", "<=", 2]])["id"].tolist())
ordered = datastep.sort(alerts, "id", descending="id")
print(ordered["id"].tolist() == sorted(alerts["id"], reverse=True))
made = large.save(alerts.polars().filter(polars.col("id") > 1))
print(warehouse["made_on_disk"].save(made, mode="replace") == len(made) == len(warehouse["made_on_disk"].read()))
print(len(lib("fraud")["alerts"].on_disk()) == len(lib("fraud")["alerts"].read()))
print(procedures.means(made, "id").tables["Summary"]["n"].tolist() == [len(made)])
"""


def test_a_table_goes_to_disk_and_back(site):
    url, folder = site
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    said = in_session(folder, "ana", FRAUD, ON_DISK)
    assert said.split() == ["True", "True", "[1,", "2]", "True", "True", "True", "True"], said
    stop_all(url, "ana")


def test_how_much_each_team_uses(site):
    """The hub counts sessions, a session measures itself and the team's folder, and the gateway measures tables."""
    url, folder = site
    pat, _ = sign_in(url, "pat")
    cam, _ = sign_in(url, "cam")
    ana = stop_all(url, "ana")
    page = f"{url}/hub/platform/usage"
    assert isinstance(start(ana, url, "ana", FRAUD), str)

    def used(browser, team):
        # Two days, because sizes are measured once a day and these tests may run across midnight.
        lines = csv.DictReader(io.StringIO(browser.get(f"{page}.csv?days=2", timeout=30).text))
        known = [{name: value for name, value in line.items() if value} for line in lines if line["team"] == team]
        return {name: value for line in known for name, value in line.items()}

    wanted = "people", "most_sessions", "most_memory_bytes", "database_bytes"
    for _ in range(200):
        found = used(pat, "fraud-analytics")
        # An empty folder has a size too, which is 0.
        if all(int(found.get(name) or 0) for name in wanted) and found.get("folder_bytes"):
            break
        time.sleep(1)
    else:
        raise AssertionError(found)
    assert int(found["most_memory_bytes"]) > 50_000_000  # JupyterLab alone needs more
    shown = pat.get(page, timeout=30).text
    assert "Retail Banking" in shown and "Commercial Banking" in shown and "ana" not in shown.split("<main")[-1]
    shown = cam.get(page, timeout=30).text
    assert "Fraud Analytics" in shown and "Credit Risk" not in shown and not used(cam, "credit-risk")
    assert ana.get(page).status_code == ana.get(f"{page}.csv").status_code == 403

    # Only the gateway speaks for the database.
    environment = session_environment(folder, "ana", FRAUD)
    address = f"{environment['JUPYTERHUB_API_URL']}/statsforge/usage"
    given = {
        "headers": {"Authorization": f"token {environment['JUPYTERHUB_API_TOKEN']}"},
        "cert": (environment["JUPYTERHUB_SSL_CERTFILE"], environment["JUPYTERHUB_SSL_KEYFILE"]),
        "verify": environment["STATSFORGE_CA"],
    }
    assert requests.post(f"{address}/tables", json={"schemas": {"fraud": 1}}, timeout=30, **given).status_code == 403
    for wrong in ({}, {"memory": -1}, {"memory": "much"}, {"memory": 1, "folder": 1 << 70}):
        assert requests.post(address, json=wrong, timeout=30, **given).status_code == 400, wrong
    stop_all(url, "ana")


def test_a_team_publishes_a_page_for_people_without_sessions(site):
    """A job refreshes it, the viewer claim opens it once it is shared, and data rules still count."""
    url, folder = site
    browsers = {name: sign_in(url, name)[0] for name in ("ana", "fay", "ben", "vic", "pat")}
    ana = browsers["ana"]
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    use = "import pandas as pd\nfrom statsforge_sas import jobs, lib, pages\n"
    make = use + "data = lib('warehouse')['alerts'].read().head(3)\n"
    address = f"{url}/hub/pages/{FRAUD}/daily-alerts"

    def who(place=address):
        return {name for name, browser in browsers.items() if browser.get(place, timeout=30).status_code == 200}

    said = in_session(folder, "ana", FRAUD, make + "print(pages.publish('daily-alerts', data, title='Daily <alerts>'))")
    assert f"{address}\nOpens for your team." in said, said
    assert who() == {"ana", "fay"}
    shown = ana.get(address, timeout=30)
    assert "Daily &lt;alerts&gt;" in shown.text and "by ana" in shown.text and "frame-src 'self'" in str(shown.headers)
    assert "viewer claim" in in_session(folder, "ana", FRAUD, use + "print(pages.share('daily-alerts'))")
    assert who() == {"ana", "fay", "vic"}

    # The page itself is sealed off, and is only given to a frame.
    vic = browsers["vic"]
    inside = f"{address}/content/1"
    frame = vic.get(inside, headers={"Sec-Fetch-Dest": "iframe"}, timeout=30)
    assert "EAST" in frame.text or "WEST" in frame.text, frame.text[:500]
    policy = frame.headers["Content-Security-Policy"]
    assert "sandbox allow-scripts allow-downloads;" in policy and "default-src 'none'" in policy
    assert "allow-same-origin" not in policy and "Set-Cookie" not in frame.headers
    assert vic.get(inside, headers={"Sec-Fetch-Dest": "document"}, timeout=30, allow_redirects=False).status_code == 302
    assert browsers["ben"].get(inside, headers={"Sec-Fetch-Dest": "iframe"}, timeout=30).status_code == 404
    assert requests.get(inside, timeout=30, allow_redirects=False).status_code in (302, 403)

    # Pages are all that a viewer has.
    assert vic.get(f"{url}/hub/", timeout=30).url == f"{url}/hub/pages"
    assert "Daily &lt;alerts&gt;" in vic.get(f"{url}/hub/pages", timeout=30).text
    assert "You have no sessions" in vic.get(f"{url}/hub/spawn", timeout=30).text
    assert start(vic, url, "vic", FRAUD).status_code == 403
    assert "Daily" not in browsers["ben"].get(f"{url}/hub/pages", timeout=30).text

    # A job refreshes it at the same address, and it stays shared.
    program = folder / "refresh.py"
    program.write_text(
        make + "pages.publish('daily-alerts', data.head(1), title='Refreshed')\n"
        "try:\n    pages.take_down('daily-alerts')\nexcept jobs.JobError as error:\n    print(error)\n"
    )
    run = f"jobs.create('refresh', {str(program)!r}, replace=True)\n"
    run += "jobs.log(jobs.run('refresh', wait=True))"
    said = in_session(folder, "ana", FRAUD, use + run)
    assert "A job can publish a page" in said, said
    assert "by the job refresh" in " ".join(vic.get(address, timeout=30).text.split())
    assert vic.get(inside, headers={"Sec-Fetch-Dest": "iframe"}, timeout=30).status_code == 404  # the earlier version

    # Someone who sees hidden rows publishes only for those who see them too.
    users = folder / ".dev" / "users.json"
    people = users.read_text()
    try:
        lou = ["statsforge:retail-banking:fraud-analytics:member", "app:all-customers"]
        users.write_text(json.dumps({**json.loads(people), "lou": lou}))
        browsers["lou"], _ = sign_in(url, "lou")
        assert isinstance(start(browsers["lou"], url, "lou", FRAUD), str)
        secret = "print(pages.publish('customers', lib('warehouse')['customers'].read(), share=True))"
        said = in_session(folder, "lou", FRAUD, use + secret)
        assert "if they also have app:all-customers" in said, said
        assert who(f"{url}/hub/pages/{FRAUD}/customers") == {"lou"}
        stop_all(url, "lou")
    finally:
        users.write_text(people)

    # Readers can't publish, and administrators can take a page down without being able to open it.
    assert isinstance(start(stop_all(url, "fay"), url, "fay", FRAUD), str)
    assert "Readers can open pages" in in_session(folder, "fay", FRAUD, make + "pages.publish('mine', data)")
    stop_all(url, "fay")
    pat = browsers["pat"]
    assert "Refreshed" in pat.get(f"{url}/hub/platform/pages", timeout=30).text

    def take_down(browser):
        return browser.post(f"{address}/take-down", data={"_xsrf": xsrf(browser, "/hub/")}, timeout=30)

    assert take_down(vic).status_code == take_down(browsers["fay"]).status_code == 404
    assert take_down(pat).status_code == 200 and who() == set()
    in_session(folder, "ana", FRAUD, use + "pages.take_down('customers')\njobs.delete('refresh')")
    stop_all(url, "ana")
    for event, person in (("publish", "ana"), ("share", "ana"), ("view", "vic"), ("take-down", "pat")):
        assert audited(folder, f"page.{event}", {"user.name": person, "statsforge.target.name": "daily-alerts"}), event


APP = """
import panel as pn
from statsforge_sas import jobs, lib
pn.extension()
alerts = lib("warehouse")["alerts"].read()
region = pn.widgets.Select(name="Region", options=sorted(alerts["region"].dropna().unique()))
def count(name):
    try:
        lib("warehouse")["made_by_an_app"].save(alerts.head(1))
        return "saved"
    except Exception as error:
        return f"{name} has {(alerts['region'] == name).sum()} alerts, VERSION. {error}"
pn.Column(region, pn.bind(count, region)).servable(title="Explore")
"""


@pytest.mark.skipif(not (ROOT / ".pixi/envs/visualization/bin").exists(), reason="needs the visualization pack")
def test_people_use_a_live_app(site):
    """It starts for its first reader, lets in only who may see it, and can't change anything."""
    url, folder = site
    browsers = {name: sign_in(url, name)[0] for name in ("ana", "fay", "ben", "vic", "pat")}
    vic, address = browsers["vic"], f"{url}/hub/apps/{FRAUD}/explore"
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    program = folder / "explore.py"

    def publish(version, more=""):
        program.write_text(APP.replace("VERSION", version))
        about = f"'explore', {str(program)!r}, pack='visualization'{more}"
        return in_session(folder, "ana", FRAUD, f"from statsforge_sas import apps\nprint(apps.publish({about}))")

    def who():
        return {name for name, browser in browsers.items() if browser.get(address, timeout=30).status_code == 200}

    def use(browser, **more):
        data = {"_xsrf": xsrf(browser, "/hub/"), "ticket": "", **more}
        return browser.post(f"{address}/use", data=data, timeout=30)

    def ready(browser, unlike="", **more):
        for _ in range(180):
            now = use(browser, **more).json()
            if now["state"] == "ready" and now["run"] != unlike:
                return now
            assert now["state"] in ("starting", "ready"), now
            time.sleep(0.5)
        raise AssertionError(now)

    said = publish("first")
    assert f"Explore: {address}\nOpens for your team." in said, said
    assert who() == {"ana", "fay"}
    assert publish("first", ", title='Explore <alerts>', share=True") and who() == {"ana", "fay", "vic"}
    assert "Explore &lt;alerts&gt;" in vic.get(f"{url}/hub/pages", timeout=30).text
    assert use(browsers["ben"]).status_code == 404

    now = ready(vic)
    inside = url + now["address"]
    page = requests.get(inside, timeout=60)  # without any sign-in, because a sealed frame has none
    policy = page.headers["Content-Security-Policy"]
    wrote = in_session(folder, "ana", FRAUD, "from statsforge_sas import apps\napps.log('explore')")
    assert page.ok and "<title>Explore" in page.text, wrote
    assert policy.startswith("sandbox allow-scripts allow-downloads; default-src 'none'")
    assert "allow-same-origin" not in policy and f"connect-src {inside.rpartition('/')[0]}/ ws://" in policy
    assert "Set-Cookie" not in page.headers
    assert ready(vic, ticket=now["ticket"])["ticket"] == now["ticket"]
    forged = now["ticket"][:-1] + ("0" if now["ticket"][-1] != "0" else "1")
    assert requests.get(inside.replace(now["ticket"], forged), timeout=30).status_code == 404
    # Someone else's ticket isn't theirs to keep alive.
    assert ready(browsers["fay"], ticket=now["ticket"])["ticket"] != now["ticket"]

    def talk(place):
        """What the app says, over the connection that a browser would use."""
        code = (
            "import sys\nimport panel.models\nfrom bokeh.client import pull_session\n"
            "session = pull_session(url=sys.argv[1])\n"
            "print([one.text for one in session.document.select({'type': panel.models.HTML})])\n"
        )
        python = ROOT / ".pixi/envs/visualization/bin/python"
        command, usual = [python, "-c", code, place], {"capture_output": True, "text": True, "timeout": 120}
        done = subprocess.run(command, env={"PATH": "/usr/bin"}, **usual)
        return done.stdout + done.stderr

    said = talk(inside)
    assert "alerts, first" in said and "can only read data." in said, said

    # A new version replaces the one that runs, at the same address.
    publish("second")
    now = ready(vic, unlike=now["run"])
    assert "alerts, second" in talk(url + now["address"])
    assert "<title>Explore" not in requests.get(inside, timeout=30).text  # the earlier one is gone

    # Whoever loses access is out soon, with the page still open.
    in_session(folder, "ana", FRAUD, "from statsforge_sas import apps\napps.unshare('explore')")
    assert use(vic).status_code == 404 and who() == {"ana", "fay"}
    for _ in range(60):
        if requests.get(url + now["address"], timeout=30).status_code == 404:
            break
        time.sleep(1)
    else:
        raise AssertionError("The reader is still inside")

    # Administrators see it, and can take it down.
    pat = browsers["pat"]
    assert "Explore &lt;alerts&gt;" in pat.get(f"{url}/hub/platform", timeout=30).text
    wrote = in_session(folder, "ana", FRAUD, "from statsforge_sas import apps\napps.log('explore')")
    assert "Bokeh app running" in wrote, wrote
    data = {"_xsrf": xsrf(pat, "/hub/"), "back": "platform"}
    assert pat.post(f"{address}/take-down", data=data, timeout=30).url == f"{url}/hub/platform/pages"
    assert who() == set()
    stop_all(url, "ana")
    for event, person in (("publish", "ana"), ("share", "ana"), ("open", "vic"), ("take-down", "pat")):
        assert audited(folder, f"app.{event}", {"user.name": person, "statsforge.target.name": "explore"}), event


FORM = """
import sys
from statsforge_sas import forms, lib
from statsforge_sas.report import Report
chosen = forms.chosen({"region": "West", "least": 0, "how": "well"})
print("asked by", forms.reader(), chosen)
if chosen["how"] == "badly":
    sys.exit("a secret")
if chosen["how"] == "quietly":
    sys.exit()
alerts = lib("warehouse")["alerts"].read()
alerts = alerts[(alerts["region"] == chosen["region"]) & (alerts["amount"] >= chosen["least"])]
try:
    lib("warehouse")["made_by_a_form"].save(alerts.head(1))
    said = "saved"
except Exception as error:
    said = str(error)
report = Report(f"Alerts in {chosen['region']}").text(f"For {forms.reader()}. {said}").table(alerts)
forms.show(report, "alerts.xlsx")
"""


def test_people_run_a_report_with_their_own_choices(site):
    """Only what they were asked reaches it, it can't change anything, and nobody else sees what they got."""
    url, folder = site
    browsers = {name: sign_in(url, name)[0] for name in ("ana", "fay", "ben", "vic", "pat")}
    vic, address = browsers["vic"], f"{url}/hub/forms/{FRAUD}/alerts-by-region"
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    program = folder / "by_region.py"
    program.write_text(FORM)
    ask = (
        "{'region': forms.choice(['EAST', 'WEST'], help='Where it was'), "
        "'least': forms.number(0, min=0, label='At least'), 'how': forms.choice(['well', 'badly', 'quietly'], 'well')}"
    )
    said = in_session(
        folder,
        "ana",
        FRAUD,
        "from statsforge_sas import forms\nprint(forms.publish("
        f"'alerts-by-region', {str(program)!r}, title='Alerts <by> region', ask={ask}, share=True))",
    )
    assert f"Alerts <by> region: {address}\nOpens for your team, and people with its viewer claim." in said, said
    region, other = "EAST", "WEST"

    def run(browser, **answers):
        data = {"_xsrf": xsrf(browser, "/hub/")} | {f"ask.{name}": value for name, value in answers.items()}
        return browser.post(address, data=data, timeout=30)

    def finished(browser, page):
        for _ in range(240):
            now = browser.get(f"{page.url}/state", timeout=30).json()
            if now["state"] != "going":
                return now
            time.sleep(0.5)
        raise AssertionError(now)

    form = vic.get(f"{address}?region={other}&least=5", timeout=30)
    assert form.ok and f'<option value="{other}" selected>' in form.text and 'value="5"' in form.text
    assert "Alerts &lt;by&gt; region" in form.text and "Where it was" in form.text
    assert "Alerts &lt;by&gt; region" in vic.get(f"{url}/hub/pages", timeout=30).text
    assert browsers["ben"].get(address, timeout=30).status_code == run(browsers["ben"]).status_code == 404

    wrong = run(vic, region="Mars", least="<b>", how="well")
    assert wrong.status_code == 400 and "Choose one from the list." in wrong.text and "Enter a number" in wrong.text
    assert "<b>" not in wrong.text and "&lt;b&gt;" in wrong.text  # what they typed is still there
    page = run(vic, region=region, least="1", how="well", library="payroll")
    assert page.ok and "/results/" in page.url, page.text
    assert "already have a report" in run(vic, region=region, least="1", how="well").text
    now = finished(vic, page)
    wrote = in_session(folder, "ana", FRAUD, "from statsforge_sas import forms\nforms.log('alerts-by-region')")
    assert now == {"state": "ready", "said": ""}, wrote
    assert f"asked by vic {{'region': '{region}', 'least': 1, 'how': 'well'}}" in wrote, wrote

    shown = vic.get(f"{page.url}/content", timeout=30, headers={"Sec-Fetch-Dest": "iframe"})
    assert f"Alerts in {region}" in shown.text and "For vic. A live app or a form can only read data." in shown.text
    policy = shown.headers["Content-Security-Policy"]
    assert policy.startswith("sandbox allow-scripts allow-downloads; default-src 'none'")
    assert vic.get(f"{page.url}/content", timeout=30, headers={"Sec-Fetch-Dest": "document"}).url == page.url
    file = vic.get(f"{page.url}/files/alerts.xlsx", timeout=30)
    assert file.content.startswith(b"PK") and file.headers["Content-Disposition"].startswith("attachment")
    assert (
        "alerts.xlsx" in vic.get(page.url, timeout=30).text
        and "Your earlier results" in vic.get(address, timeout=30).text
    )
    # Not for the team, its author or an administrator either.
    for person in ("ana", "fay", "ben", "pat"):
        for more in ("", "/state", "/content", "/files/alerts.xlsx"):
            answer = browsers[person].get(f"{page.url}{more}", timeout=30, headers={"Sec-Fetch-Dest": "iframe"})
            assert answer.status_code == 404, (person, more)
        assert "Your earlier results" not in browsers[person].get(address, timeout=30).text

    # A date that someone chose can go straight into a filter.
    days = (
        "from datetime import date\nimport pandas as pd\nfrom statsforge_sas import lib\nw = lib('warehouse')\n"
        "w['days'].save(pd.DataFrame({'day': pd.to_datetime(['2026-11-30', '2026-12-01']), 'n': [1, 2]}))\n"
        "print('FOUND', *w['days'].read(where=[('day', '>=', date(2026, 12, 1)), ('n', 'in', pd.Series([1, 2]))])['n'])"
    )
    assert "FOUND 2\n" in (said := in_session(folder, "ana", FRAUD, days)), said

    # What goes wrong is for the team to look at, and not for the reader.
    fay = browsers["fay"]
    for how, words in (("badly", "couldn't be made"), ("quietly", "nothing to show")):
        broken = run(fay, region=region, least="0", how=how)
        now = finished(fay, broken)
        assert now["state"] == "ended" and words in now["said"] and "secret" not in now["said"]
        assert "secret" not in fay.get(broken.url, timeout=30).text
    runs = in_session(
        folder, "ana", FRAUD, "from statsforge_sas import forms\nprint(forms.runs('alerts-by-region').to_csv())"
    )
    assert runs.count("fay") == 2 and runs.count(",succeeded,") == 2 and runs.count(",failed,") == 1, runs

    # Whoever loses the form loses their results with it, and gets both back.
    in_session(folder, "ana", FRAUD, "from statsforge_sas import forms\nforms.unshare('alerts-by-region')")
    assert vic.get(address, timeout=30).status_code == vic.get(page.url, timeout=30).status_code == 404
    in_session(folder, "ana", FRAUD, "from statsforge_sas import forms\nforms.share('alerts-by-region')")
    assert vic.get(page.url, timeout=30).ok
    pat = browsers["pat"]
    assert "(form)" in pat.get(f"{url}/hub/platform/pages", timeout=30).text
    data = {"_xsrf": xsrf(pat, "/hub/"), "back": "platform"}
    assert pat.post(f"{address}/take-down", data=data, timeout=30).url == f"{url}/hub/platform/pages"
    assert vic.get(address, timeout=30).status_code == vic.get(page.url, timeout=30).status_code == 404
    stop_all(url, "ana")
    about = {"statsforge.target.name": "alerts-by-region"}
    for event, person in (("publish", "ana"), ("open", "vic"), ("ask", "vic"), ("view", "vic"), ("download", "vic")):
        assert audited(folder, f"form.{event}", about | {"user.name": person}), event


def test_a_sas_program_is_followed_until_it_is_retired(site):
    """From the scanner's report, through a job that compares, to an approval by someone else in the browser."""
    url, folder = site
    ana, _ = sign_in(url, "ana")
    cam, _ = sign_in(url, "cam")
    assert isinstance(start(stop_all(url, "ana"), url, "ana", FRAUD), str)
    scan = folder / "scan.csv"
    command = [sys.executable, "-c", "from statsforge.main import main; raise SystemExit(main())", "scan"]
    subprocess.run([*command, str(ROOT / "examples/sas-programs"), "--report", str(scan)], check=True, timeout=60)
    use = "import pandas as pd\nfrom statsforge_sas import compare, jobs, programs\n"
    name = "01_monthly_summary.sas"
    said = in_session(folder, "ana", FRAUD, use + f"print(programs.add({str(scan)!r}))\nprint(programs.look({name!r}))")
    assert "new, 0 changed" in said and "Owner: nobody yet" in said, said
    begin = f"programs.change({name!r}, owner='ana', python='team/summary.py', state='side by side')\n"
    assert "0 of 3" in in_session(folder, "ana", FRAUD, use + f"print({begin.strip()})")

    # A job runs the Python version and compares it with what SAS made.
    program = folder / "summary.py"
    program.write_text(
        use + "table = pd.DataFrame({'MONTH': [1, 2], 'TOTAL': [4711.25, 815.5]})\n"
        f"for cycle in jobs.parameters()['cycles']:\n"
        f"    programs.add_check({name!r}, compare(table, table, key='MONTH'), cycle=cycle)\n"
        f"try:\n    programs.ask({name!r})\nexcept jobs.JobError as error:\n    print(error)\n"
    )
    run = f"jobs.create('monthly-check', {str(program)!r}, parameters={{'cycles': ['2026-10', '2026-11']}})\n"
    said = in_session(folder, "ana", FRAUD, use + run + "jobs.log(jobs.run('monthly-check', wait=True))")
    assert "The other steps are for people" in said, said
    said = in_session(folder, "ana", FRAUD, use + f"programs.ask({name!r})")
    assert "2 of the last cycles in a row match, and 3 have to" in said, said
    file = str(ROOT / "examples/libraries/fraud/alerts.xpt")
    by_hand = f"programs.add_check({name!r}, compare({file!r}, {file!r}), cycle='2026-12')\n"
    by_hand += f"print(programs.ask({name!r}))"
    said = in_session(folder, "ana", FRAUD, use + by_hand)
    assert "waiting for approval" in said, said
    address = re.search(rf"{url}/hub/programs/\S+", said)[0]

    def decide(browser, step, note=""):
        form = {"_xsrf": xsrf(browser, "/hub/"), "step": step, "note": note}
        return browser.post(address, data=form, timeout=30)

    assert "Someone else has to decide" in ana.get(address, timeout=30).text
    refused = decide(ana, "approve")
    assert refused.status_code == 409 and "Someone else has to approve it" in refused.text
    shown = cam.get(address, timeout=30).text
    assert "Approve the switch" in shown and "the job monthly-check" in shown
    assert shown.count("Not from a SAS file") == 2 and "nothing shows that those numbers came from SAS" in shown
    report = cam.get(f"{url}{re.search(r'href="(/hub/programs/[^"]+/[0-9]+)"', shown)[1]}", timeout=30).text
    assert "matches SAS" in report and "SHA-256" in report and "in memory" not in report
    assert "Switched" in decide(cam, "approve", "Three month-ends match").text
    assert "Three month-ends match" in cam.get(address, timeout=30).text

    # Everyone on the team sees it, another team doesn't, and the platform's administrator sees how far each team is.
    fay, _ = sign_in(url, "fay")
    ben, _ = sign_in(url, "ben")
    pat, _ = sign_in(url, "pat")
    vic, _ = sign_in(url, "vic")
    assert fay.get(address, timeout=30).status_code == 200 and decide(fay, "refuse", "x").status_code == 403
    for browser in (ben, vic):
        assert browser.get(address, timeout=30).status_code == 404
        assert "Fraud Analytics" not in browser.get(f"{url}/hub/programs", timeout=30).text
    assert "Fraud Analytics" in pat.get(f"{url}/hub/programs", timeout=30).text
    assert name in fay.get(f"{url}/hub/programs/{FRAUD}?state=switched", timeout=30).text
    said = in_session(folder, "ana", FRAUD, use + f"print(programs.retire({name!r}, kept='Git, sas-archive'))")
    assert f"{name}: retired" in said, said
    in_session(folder, "ana", FRAUD, use + "jobs.delete('monthly-check')")
    stop_all(url, "ana")
    for step, person in (("ask", "ana"), ("approve", "cam"), ("retire", "ana")):
        assert audited(folder, f"program.{step}", {"user.name": person, "statsforge.target.name": name}), step


def test_people_find_tables_by_what_is_in_them(site):
    """With their own access, so a hidden column doesn't show, even if someone has described it."""
    url, folder = site
    for person, team in (("ana", FRAUD), ("fay", FRAUD), ("ben", CREDIT)):
        assert isinstance(start(stop_all(url, person), url, person, team), str)
    use = "from statsforge_sas import catalog\n"
    write = (
        "catalog.describe('warehouse.alerts', 'Possible fraud', owner='Fraud team', sensitivity='Confidential',"
        " columns={'amount': 'What it cost in dollars'})\ncatalog.describe('fraud.alerts', 'From SAS')\n"
    )
    find = "print(catalog.search({!r})['table'].tolist())\n"
    said = in_session(folder, "ana", FRAUD, use + write + find.format("possible cost") + find.format("from sas"))
    assert "['warehouse.Alerts']" in said and "['fraud.alerts']" in said, said
    look = "print(catalog.look('warehouse.alerts'))\n"
    said = in_session(folder, "fay", FRAUD, use + look + write)
    assert "Owner: Fraud team" in said and "What it cost in dollars" in said and "Readers can look" in said, said
    # Another team finds nothing of it, not even that there is something.
    said = in_session(folder, "ben", CREDIT, use + find.format("possible") + find.format("alerts") + look)
    assert said.count("[]") == 2 and "no table called" in said and "Fraud team" not in said, said

    # In JupyterLab, through the data viewer.
    ana, _ = sign_in(url, "ana")
    base = f"{url}/user/ana/"
    ana.get(base + "lab", timeout=30)
    found = ana.get(base + "statsforge/search", params={"words": "possible cost"}, timeout=60).json()
    assert [one["table"] for one in found["tables"]] == ["Alerts"] and found["tables"][0]["matches"] == ["amount"]
    about = {"library": "warehouse", "table": "alerts"}
    headers = {"X-XSRFToken": xsrf(ana, base.removeprefix(url)), "Referer": base + "lab"}
    changed = about | {"sensitivity": "Restricted"}
    assert ana.post(base + "statsforge/about", json=changed, headers=headers, timeout=60).ok
    known = ana.get(base + "statsforge/about", params=about, timeout=60).json()
    assert (known["about"]["sensitivity"], known["about"]["owner"]) == ("Restricted", "Fraud team")
    wrong = about | {"sensitivity": "Secret"}
    assert "is one of Public" in ana.post(base + "statsforge/about", json=wrong, headers=headers, timeout=60).text

    # A session can't get around the gateway to read what was written about a hidden column.
    file, before = folder / "statsforge.toml", (folder / "statsforge.toml").read_text()
    rule = '\n[data.rules.costs]\nschema = "fraud"\ntables = ["alerts"]\nhide = ["amount"]\n'
    around = (
        "from statsforge_sas.jobs import _ask\nprint(_ask('GET', 'catalog', params={'library': 'warehouse'}).json())"
    )
    try:
        file.write_text(before + rule)
        for _ in range(60):
            said = in_session(folder, "ana", FRAUD, use + look + find.format("cost"))
            if "part of it" in said:
                break
            time.sleep(0.5)
        assert "[]" in said and "amount" not in said and "cost" not in said, said
        assert "Ask the data gateway" in in_session(folder, "ana", FRAUD, around)
    finally:
        file.write_text(before)
    clean = "catalog.describe('warehouse.alerts', '', owner='', sensitivity='', columns={'amount': ''})\n"
    for _ in range(60):  # until the rule is gone again
        if "no column" not in in_session(folder, "ana", FRAUD, use + clean):
            break
        time.sleep(0.5)
    assert audited(folder, "catalog.describe", {"user.name": "ana", "statsforge.target.name": "warehouse.Alerts"})
    for person in ("ana", "fay", "ben"):
        stop_all(url, person)
