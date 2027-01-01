"""Try to cross team boundaries on a real cluster. `pixi run cluster-up` installs what this checks."""

import contextlib
import csv
import importlib.util
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("STATSFORGE_CLUSTER"), reason="run `pixi run cluster-check`")

HERE = Path(__file__).parent
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
BRIEF = "commercial-banking/quick-look"  # its sessions stop after 36 seconds without use


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cluster, steps = load(HERE / "cluster.py"), load(HERE.parent / "test_end_to_end.py")
os.environ["REQUESTS_CA_BUNDLE"] = str(cluster.AUTHORITY)  # so signing in also checks the proxy's certificate


def get(*what):
    return json.loads(cluster.kubectl("get", *what, "-o", "json"))


def execute(pod, *command, container=None, seconds=120):
    """Run something in a pod, the way its owner could. Returns whether it worked, and what it printed."""
    chosen = ("-c", container) if container else ()
    line = ["kubectl", "--context", cluster.context(), "-n", cluster.NAMESPACE, "exec", pod, *chosen, "--", *command]
    done = subprocess.run(line, capture_output=True, text=True, timeout=seconds)
    return done.returncode == 0, done.stdout + done.stderr


# A session sets up its certificates as it starts. Notebooks get them from it, but `kubectl exec` doesn't.
AS_A_NOTEBOOK = """
import os
os.environ.update(one.split("=", 1) for one in open("/proc/1/environ").read().split("\\0") if "=" in one)
"""


def python(pod, code, **options):
    return execute(pod, "python", "-c", AS_A_NOTEBOOK + code, **options)


def connects(pod, host, port, container=None):
    code = f"import socket; print(socket.socket().connect_ex((socket.gethostbyname({host!r}), {port})))"
    code = "import socket; socket.setdefaulttimeout(4); " + code
    worked, printed = python(pod, code, container=container)
    assert worked and printed.strip().isdigit(), printed  # so that a broken check isn't mistaken for a refusal
    return int(printed) == 0


class Session:
    def __init__(self, url, user, team):
        self.user, self.team = user, team
        self.browser, _ = steps.sign_in(url, user)
        self.base = steps.start(self.browser, url, user, team)
        assert isinstance(self.base, str), self.base.text[-3000:]
        label = f"statsforge.dev/team={team.split('/')[1]},hub.jupyter.org/username={user}"
        (self.pod,) = get("pods", "-l", label)["items"]
        self.name, self.address = self.pod["metadata"]["name"], self.pod["status"]["podIP"]

    def works(self):
        # The proxy closes unused connections after a few seconds. Unlike a real browser, this one wouldn't try again.
        self.browser.close()
        return self.browser.get(self.base + "api/contents/", timeout=30).ok


@pytest.fixture(scope="module")
def tunnel():
    """A list holding the open tunnel, so a test that replaces the hub can replace this too."""
    current = [contextlib.ExitStack()]
    current[0].enter_context(cluster.forwarded())
    yield current
    current[0].close()


@pytest.fixture(scope="module")
def url(tunnel):
    return "https://127.0.0.1:8000"


def node_of(label):
    (pod,) = get("pods", "-l", label, "--field-selector=status.phase=Running")["items"]
    return pod["spec"]["nodeName"]


@contextlib.contextmanager
def only_on(chosen):
    """New pods start on these nodes. It does nothing if they are all there are."""
    closed = [node for node in all_nodes() if node not in chosen]
    try:
        for node in closed:
            cluster.kubectl("cordon", node)
        yield
    finally:
        for node in closed:
            cluster.kubectl("uncordon", node)


def all_nodes():
    return [node["metadata"]["name"] for node in get("nodes")["items"]]


@pytest.fixture(scope="module")
def sessions(url):
    """Ana's session is on the hub's node. With several nodes, the others are somewhere else."""
    for user in ("ana", "fay", "ben"):
        steps.stop_all(url, user)  # left from an earlier check
    hub, busy = node_of("statsforge.dev/component=app"), node_of("app=postgres")
    with only_on([hub]):
        found = {"ana": Session(url, "ana", FRAUD)}
    with only_on([node for node in all_nodes() if node not in (hub, busy)] or [hub]):
        return found | {"fay": Session(url, "fay", FRAUD), "ben": Session(url, "ben", CREDIT)}


@pytest.fixture(scope="module")
def hub():
    (pod,) = get("pods", "-l", "statsforge.dev/component=app", "--field-selector=status.phase=Running")["items"]
    return pod


def test_sessions_run_from_the_hubs_image(sessions, hub):
    images = {container["name"]: container["image"] for container in hub["spec"]["containers"]}
    for session in sessions.values():
        assert session.works()
        assert session.pod["spec"]["containers"][0]["image"] == images["hub"]


def test_sessions_are_on_different_nodes(sessions):
    if len(all_nodes()) == 1:
        pytest.skip("this cluster has one node")
    places = {user: session.pod["spec"]["nodeName"] for user, session in sessions.items()}
    # So the checks below, on shared folders and on network rules, also cross from one node to another.
    assert places["ana"] not in (places["fay"], places["ben"])


def test_each_session_has_only_its_teams_volumes(sessions):
    def claims(session):
        volumes = session.pod["spec"]["volumes"]
        return {item["persistentVolumeClaim"]["claimName"] for item in volumes if "persistentVolumeClaim" in item}

    assert claims(sessions["ana"]) == {"home-ana", "team-retail-banking--fraud-analytics", "sas-fraud"}
    assert claims(sessions["fay"]) == {"home-fay", "team-retail-banking--fraud-analytics", "sas-fraud"}
    assert claims(sessions["ben"]) == {"home-ben", "team-commercial-banking--credit-risk"}


def test_the_hub_made_the_teams_folders(sessions):
    made = get("persistentvolumeclaims", "-l", "statsforge.dev/component=team-storage")["items"]
    names = {claim["metadata"]["name"]: claim["status"]["phase"] for claim in made}
    for team in (FRAUD, CREDIT):
        assert names[f"team-{team.replace('/', '--')}"] == "Bound"


def test_data_comes_from_the_sessions_own_team(sessions):
    look = "from statsforge_sas import lib; print(len(lib('fraud')['alerts'].read()), sorted(lib('warehouse')))"
    assert python(sessions["ana"].name, look) == (True, "3 ['alerts', 'regions']\n")
    worked, printed = python(sessions["ben"].name, "from statsforge_sas import lib; print(sorted(lib('warehouse')))")
    assert (worked, printed) == (True, "['accounts']\n")
    assert not python(sessions["ben"].name, "from statsforge_sas import lib; lib('fraud')")[0]


def test_members_write_and_readers_only_read(sessions):
    assert execute(sessions["ana"].name, "sh", "-c", "echo hello > /work/team/note.txt")[0]
    assert execute(sessions["fay"].name, "cat", "/work/team/note.txt") == (True, "hello\n")
    worked, printed = execute(sessions["fay"].name, "sh", "-c", "echo changed > /work/team/note.txt")
    assert not worked and "Read-only file system" in printed
    assert not execute(sessions["ben"].name, "cat", "/work/team/note.txt")[0]
    worked, printed = execute(sessions["ana"].name, "sh", "-c", "echo x > /libraries/fraud/new.txt")
    assert not worked and "Read-only file system" in printed


# A package made by hand, because these sessions are too small to build one.
PUBLISH = """
import io, json, tarfile, zipfile
from compression import zstd
from statsforge_sas import ProjectError, shared_code, team_packages
index = {"name": "tiny", "version": "1.0", "build": "0", "build_number": 0, "depends": [], "subdir": "noarch"}
content, details, made = json.dumps(index).encode(), io.BytesIO(), io.BytesIO()
with tarfile.open(fileobj=details, mode="w") as files:
    entry = tarfile.TarInfo("info/index.json")
    entry.size = len(content)
    files.addfile(entry, io.BytesIO(content))
with zipfile.ZipFile(made, "w") as package:
    package.writestr("info-tiny.tar.zst", zstd.compress(details.getvalue()))
try:
    shared_code._ask("PUT", shared_code._team_source() + "/noarch/tiny-1.0-0.conda", data=made.getvalue())
except ProjectError as error:
    print(error)
print(team_packages()[["package", "published_by"]].values.tolist())
"""


JOBS = "from statsforge_sas import jobs\n"
A_JOB = """
import os, socket, time
from pathlib import Path
from statsforge_sas import jobs, lib
print("home", sorted(os.listdir("/work/home")))
print("tables", "alerts" in list(lib("warehouse")), Path("/var/run/secrets/kubernetes.io").exists())
Path("/work/team/from-a-job.txt").write_text("written")
socket.setdefaulttimeout(4)
print("reaches", socket.socket().connect_ex((os.environ["TARGET"], 8888)) == 0)
time.sleep(jobs.parameters()["wait"])
"""


def make_job(session, name, wait, target):
    code = A_JOB.replace('os.environ["TARGET"]', repr(target))
    made = JOBS + f"open('/tmp/{name}.py', 'w').write({code!r})\n"
    made += f"jobs.create({name!r}, '/tmp/{name}.py', parameters={{'wait': {wait}}})\nprint(jobs.run({name!r}))"
    worked, printed = python(session.name, made)
    assert worked, printed
    return printed.split()[-1]


def ended(session, run, seconds=180):
    for _ in range(seconds // 3):
        worked, printed = python(session.name, JOBS + f"jobs.log({run!r})")
        if worked and printed.strip().splitlines()[-1].startswith(("[succeeded]", "[failed]", "[stopped]")):
            return printed
        time.sleep(3)
    pytest.fail(printed)


def test_a_job_runs_as_its_team_in_a_pod_of_its_own(sessions):
    ana, ben = sessions["ana"], sessions["ben"]
    assert execute(ana.name, "sh", "-c", "echo mine > /work/home/private.txt")[0]
    run = make_job(ana, "nightly", 20, ben.address)

    def pods():
        return get("pods", "-l", f"statsforge.dev/job-run={run}")["items"]

    assert soon(pods, 90)
    (pod,) = pods()
    volumes = {volume["name"]: volume for volume in pod["spec"]["volumes"]}
    assert "emptyDir" in volumes["home"]
    assert volumes["team"]["persistentVolumeClaim"]["claimName"] == "team-retail-banking--fraud-analytics"
    said = ended(ana, run)
    assert "[succeeded]" in said and "tables True False" in said and "reaches False" in said
    assert "private.txt" not in said
    assert execute(ana.name, "cat", "/work/team/from-a-job.txt")[1] == "written"
    # Another team can't see it, and its pod goes.
    assert "No such run" in python(ben.name, JOBS + f"jobs.log({run!r})")[1]
    assert soon(lambda: not pods(), 90)


def test_a_release_needs_approval_and_then_everyone_can_read_it(sessions, hub, url, tmp_path):
    """The strictest settings, as in production: nothing by hand, and someone here has to say yes."""
    ben = sessions["ben"]
    entitle(hub, "client:statsforge-dev-pipeline", ["statsforge:commercial-banking:credit-risk:member"])
    by_hand = "open('/tmp/x.py', 'w').write('1')\njobs.create('x', '/tmp/x.py')"
    assert "only from releases" in python(ben.name, JOBS + by_hand)[1]
    (tmp_path / "secret").write_text("dev-only-not-a-secret-for-jobs")
    work = tmp_path / "scores"
    work.mkdir()
    manifest = 'name = "scores"\n[jobs.score]\nfile = "score.py"\npack = "data-science"\n'
    (work / "statsforge-jobs.toml").write_text(manifest)
    (work / "score.py").write_text("import shared; print('score', shared.x)")
    (work / "shared.py").write_text("x = 42")
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "first"]):
        who = ["-c", "user.email=ana@example.com", "-c", "user.name=Ana"]
        subprocess.run(["git", "-C", str(work), *who, *command], check=True)
    line = ["release", "push", CREDIT, str(work), "--to", "sit", "--url", url, "--ca-file", str(cluster.AUTHORITY)]
    line += ["--client-id", "statsforge-dev-pipeline", "--secret-file", str(tmp_path / "secret")]
    code = "from statsforge.main import main; raise SystemExit(main())"
    done = subprocess.run([sys.executable, "-c", code, *line], capture_output=True, text=True)
    assert done.returncode == 0 and "Someone has to approve it" in done.stdout, done.stdout + done.stderr
    assert "No job called" in python(ben.name, JOBS + "jobs.look('score')")[1]
    approve = "jobs.approve_release(jobs.look_at_release(jobs.releases()['id'][0]))"
    assert python(ben.name, JOBS + approve) == (True, "")
    worked, printed = python(ben.name, JOBS + "jobs.log(jobs.run('score', wait=True))")
    assert worked and "score 42" in printed, printed
    shown = "/work/releases/scores/shared.py"
    assert soon(lambda: execute(ben.name, "cat", shown) == (True, "x = 42"), 120)
    assert not execute(ben.name, "sh", "-c", f"echo 1 > {shown}")[0]
    assert not execute(sessions["ana"].name, "ls", "/work/releases")[0]  # her team has no pipeline


def test_a_job_with_packages_of_its_own(sessions, hub, url, tmp_path):
    """A lock file from outside the cluster, for a job that can't reach anything outside."""
    ben = sessions["ben"]
    entitle(hub, "client:statsforge-dev-pipeline", ["statsforge:commercial-banking:credit-risk:member"])
    (tmp_path / "secret").write_text("dev-only-not-a-secret-for-jobs")
    work = tmp_path / "own"
    work.mkdir()
    workspace = '[workspace]\nname = "own"\nchannels = ["conda-forge"]\nplatforms = ["linux-64", "linux-aarch64"]\n'
    wanted = '[dependencies]\npython = "3.13.*"\n[pypi-dependencies]\ncowsay = "*"\n'
    (work / "pixi.toml").write_text(workspace + wanted)
    subprocess.run(["pixi", "lock", "--manifest-path", str(work)], check=True, capture_output=True)
    (work / "own.py").write_text("import cowsay, sys; print('python', sys.version_info[:2])")
    manifest = 'name = "own"\n[jobs.own]\nfile = "own.py"\npack = "data-science"\nproject = "."\n'
    (work / "statsforge-jobs.toml").write_text(manifest)
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "first"]):
        who = ["-c", "user.email=ana@example.com", "-c", "user.name=Ana"]
        subprocess.run(["git", "-C", str(work), *who, *command], check=True)
    line = ["release", "push", CREDIT, str(work), "--to", "sit", "--url", url, "--ca-file", str(cluster.AUTHORITY)]
    line += ["--client-id", "statsforge-dev-pipeline", "--secret-file", str(tmp_path / "secret")]
    code = "from statsforge.main import main; raise SystemExit(main())"
    done = subprocess.run([sys.executable, "-c", code, *line], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    approve = "jobs.approve_release(jobs.look_at_release(jobs.releases()['id'][0]))"
    assert python(ben.name, JOBS + approve) == (True, "")
    # Longer than one command may take, so ask again.
    run = python(ben.name, JOBS + "print(jobs.run('own'))")[1].strip()
    assert "python (3, 13)" in ended(ben, run)


REPEATED = """
from statsforge_sas import lib
w = lib("warehouse")
w["repeated"].save(w["alerts"].read(limit=3), mode="replace")
try:
    open("/work/team/by-a-run.txt", "a").write("x")
except OSError as error:
    print("team folder:", error.strerror)
"""


def test_a_run_is_repeated_without_changing_anything(sessions):
    """With the same image, the copies in the gateway's own folder, and the team folder only for reading."""
    ana = sessions["ana"].name
    code = f"open('/tmp/r.py', 'w').write({REPEATED!r})\n"
    code += "jobs.create('repeated', '/tmp/r.py', replace=True)\nprint(jobs.run('repeated'))"
    run = python(ana, JOBS + code)[1].strip()
    assert "[succeeded]" in ended(sessions["ana"], run)
    ask = "from statsforge_sas.jobs import _ask\n"
    ask += f"print(_ask('POST', 'runs/{run}/repeat', json={{'inputs': 'then'}}).json()['id'])"
    again = python(ana, ask)[1].strip()
    log = ended(sessions["ana"], again)
    assert "[succeeded]" in log and "team folder: Read-only file system" in log, log
    printed = python(ana, JOBS + f"found = jobs.look_at_repeat({again!r})\nprint(found.same, found)")[1]
    assert printed.startswith("True") and "Packages: the same" in printed, printed
    assert execute(ana, "cat", "/work/team/by-a-run.txt") == (True, "x")
    execute(ana, "rm", "/work/team/by-a-run.txt")


def test_which_packages_a_run_had(sessions):
    """The image has everything that this needs, and the hub can write its working files."""
    ana = sessions["ana"].name
    code = "open('/tmp/p.py', 'w').write('print(1)')\njobs.create('plain', '/tmp/p.py', replace=True)\n"
    run = python(ana, JOBS + code + "print(jobs.run('plain'))")[1].strip()
    assert "[succeeded]" in ended(sessions["ana"], run)
    ask = f"from statsforge_sas import sbom\nprint('pandas' in list(sbom(run={run!r}).packages['package']))"
    assert python(ana, ask)[1].strip() == "True"
    command = ["python", "-m", "statsforge_hub.inventory", "uses", "pandas"]
    worked, printed = execute("deployment/statsforge", *command, container="hub")
    assert worked and "plain" in printed, printed


def test_every_container_writes_json(sessions):
    """Each line of it, so a collector needs one rule. The audit records are among them."""
    python(sessions["ana"].name, "from statsforge_sas import lib\nlib('warehouse')['alerts'].read(limit=1)")
    expected = {"certificates": "", "proxy": "", "hub": "session.start", "gateway": "data.read"}
    for container, event in (expected | {"packages": "service.start"}).items():
        lines = cluster.kubectl("logs", "deployment/statsforge", "-c", container).splitlines()
        others = [line for line in lines if not line.startswith("{")]
        assert lines and not others, (container, others[:10])
        records = [json.loads(line) for line in lines]
        assert {one["resource"]["deployment.environment.name"] for one in records} == {"sit"}, container
        if event:
            assert any(one.get("event_name") == f"statsforge.{event}" for one in records), container
    lines = cluster.kubectl("logs", sessions["ana"].name).splitlines()
    others = [line for line in lines if not line.startswith("{")]
    assert lines and not others, others[:10]
    assert all(json.loads(line)["attributes"]["user.name"] == "ana" for line in lines)


def test_a_table_knows_how_it_was_made(sessions):
    save = "from statsforge_sas import history, lib\nw = lib('warehouse')\n"
    save += "w['from_accounts'].save(w[sorted(w)[0]].read(limit=1), mode='replace')\n"
    save += "print(history('warehouse.from_accounts'))"
    worked, printed = python(sessions["ben"].name, save)
    assert worked and "By hand: ben" in printed and "Packages: data-science" in printed, printed
    assert "Made from:\n  warehouse." in printed, printed


def test_git_goes_through_the_gateway_only(sessions, url):
    """The session can't reach the Git server, and still clones and pushes there."""
    ben, address = sessions["ben"], "http://127.0.0.1:8091/acme-credit/models"
    git = "git -C /work/home"
    execute(ben.name, "rm", "-rf", "/work/home/models")
    worked, said = execute(ben.name, "sh", "-c", f"{git} clone {address} 2>&1 || true")
    assert "Connect your account" in said, said
    browser, _ = steps.sign_in(url, "ben")
    data = {"_xsrf": steps.xsrf(browser, "/hub/")}
    there = browser.post(f"{url}/hub/git/github/connect", data=data, timeout=30)
    assert "Connected as" in browser.get(f"{there.url}&user=ben", timeout=30).text
    worked, said = execute(ben.name, "sh", "-c", f"{git} clone {address} 2>&1")
    assert worked, said
    change = "cd /work/home/models && echo 1 > new.txt && git add -A && git -c user.name=Ben -c user.email=b@x.example"
    worked, said = execute(ben.name, "sh", "-c", f"({change} commit -m New && git push) 2>&1")
    assert worked and "main -> main" in said, said
    assert not python(ben.name, "import socket; socket.create_connection(('127.0.0.1', 8091), 3)")[0]
    worked, said = execute(sessions["ana"].name, "sh", "-c", f"git clone {address} /tmp/x 2>&1 || true")
    assert "Failed to connect" in said, said  # her team has no Git server, so nothing leads her there


def test_teams_publish_packages(sessions):
    worked, printed = python(sessions["ana"].name, PUBLISH)  # an earlier check may have published it already
    assert worked and "readers can't" not in printed and printed.endswith("[['tiny', 'ana']]\n")
    worked, printed = python(sessions["fay"].name, PUBLISH)
    assert worked and "readers can't" in printed and "[['tiny', 'ana']]" in printed
    assert python(sessions["ben"].name, "from statsforge_sas import team_packages; print(len(team_packages()))") == (
        *(True, "0\n"),
    )


def test_readers_use_a_members_copy_of_a_sas_file(sessions):
    code = "from statsforge_sas import DataError, lib; table = lib('fraud')['alerts']; "
    copied = "import os; print(os.listdir('/work/team/.sas-copies/fraud'), table.read()['AMOUNT'].sum())"
    refused = "\ntry: table.convert(); table.remove_copy()\nexcept DataError as error: print(error)"
    ana, fay = sessions["ana"].name, sessions["fay"].name
    assert "Read-only file system" in python(fay, code + refused)[1]
    before = python(fay, code + "print(table.read()['AMOUNT'].sum())")[1].strip()
    assert python(ana, code + "table.convert(); " + copied) == (True, f"['alerts.parquet'] {before}\n")
    assert python(fay, code + copied) == (True, f"['alerts.parquet'] {before}\n")
    assert "Read-only file system" in python(fay, code + refused)[1]


def test_a_session_cannot_reach_another(sessions, hub):
    ana, ben = sessions["ana"], sessions["ben"]
    # The hub can, so the port is open and only the network rules are in the way.
    assert connects(hub["metadata"]["name"], ben.address, 8888, container="hub")
    assert not connects(ana.name, ben.address, 8888)
    assert not connects(ana.name, sessions["fay"].address, 8888)
    assert ana.browser.get(ben.base + "api/contents/", timeout=30).status_code in (403, 404)


def test_a_session_reaches_only_the_ports_it_needs(sessions, hub):
    ana, address = sessions["ana"], hub["status"]["podIP"]
    assert all(connects(ana.name, "statsforge", port) for port in (8081, 8082, 8083))
    assert not connects(ana.name, address, 8001)  # changing the proxy's routes
    assert not connects(ana.name, address, 8090)


ANSWER = """
import http.client, ssl, sys
host, port, path, kind = {!r}, {}, {!r}, {!r}
if kind == "plain":
    connection = http.client.HTTPConnection(host, port, timeout=5)
else:
    context = ssl._create_unverified_context()
    if kind != "anyone":
        context.load_cert_chain(kind + "/tls.crt", kind + "/tls.key")
    connection = http.client.HTTPSConnection(host, port, timeout=5, context=context)
try:
    connection.request("GET", path)
    print(connection.getresponse().status)
except (OSError, http.client.HTTPException) as error:
    print("refused")
"""


def answer(pod, host, port, path, kind, container=None):
    worked, printed = python(pod, ANSWER.format(host, port, path, kind), container=container)
    assert worked, printed
    return printed.strip()


def test_connections_are_encrypted(sessions, hub):
    """Plain HTTP gets no answer anywhere, and the hub and sessions answer only those with the right certificate."""
    ana, ben, app = sessions["ana"].name, sessions["ben"].address, hub["metadata"]["name"]
    own, parts = "/tmp/statsforge/pixi.tls", "/etc/statsforge-certificates"  # noqa: S108
    for port, path in ((8081, "/hub/health"), (8082, "/health"), (8083, "/health")):
        assert answer(ana, "statsforge", port, path, "plain") == "refused"
    assert answer(app, "127.0.0.1", 8000, "/hub/health", "plain", "hub") == "refused"
    assert answer(app, "127.0.0.1", 8001, "/api/routes", "plain", "hub") == "refused"
    assert answer(app, "127.0.0.1", 8001, "/api/routes", "anyone", "hub") == "refused"
    assert answer(ana, "statsforge", 8081, "/hub/health", "anyone") == "refused"
    assert answer(ana, "statsforge", 8081, "/hub/health", own) == "200"
    status = "/user/ben/api"
    assert answer(app, ben, 8888, status, "plain", "hub") == "refused"
    assert answer(app, ben, 8888, status, "anyone", "hub") == "refused"
    assert answer(app, ben, 8888, status, parts, "hub") == "200"


def test_the_hub_checks_the_databases_certificate(hub):
    look = "import os; os.environ['PGSSLMODE'] = 'verify-full'; import psycopg2; psycopg2.connect({!r})"
    address = "host=postgres dbname=statsforge user=statsforge_hub password=wrong"
    ours = f"{address} sslrootcert=/etc/statsforge/database-ca.crt"
    # With the right authority, only the password is wrong. With another, it doesn't get that far.
    assert "password authentication failed" in python(hub["metadata"]["name"], look.format(ours), container="hub")[1]
    other = f"{address} sslrootcert=/etc/statsforge-certificates/application-ca.crt"
    assert "certificate verify failed" in python(hub["metadata"]["name"], look.format(other), container="hub")[1]


OUTSIDE = [("postgres", 5432), ("kubernetes.default.svc", 443), ("1.1.1.1", 443)]


def test_a_session_connects_only_to_the_application(sessions, hub):
    for host, port in OUTSIDE:
        # The hub can, so there is something to reach.
        assert connects(hub["metadata"]["name"], host, port, container="hub"), host
        assert not connects(sessions["ana"].name, host, port), host


def policy(name, labels, egress):
    about = {"podSelector": {"matchLabels": labels}, "policyTypes": ["Egress"], "egress": egress}
    made = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": name}, "spec": about}
    cluster.kubectl("apply", "-f", "-", input=json.dumps(made))


def soon(check, seconds=30):
    """Network rules take a moment."""
    for _ in range(seconds):
        if check():
            return True
        time.sleep(1)
    return False


def test_an_administrator_can_allow_more_for_one_team(sessions):
    labels = {"statsforge.dev/component": "session", "statsforge.dev/team": "fraud-analytics"}
    to = {"to": [{"podSelector": {"matchLabels": {"app": "postgres"}}}], "ports": [{"port": 5432}]}
    policy("more-for-fraud", labels, [to])
    try:
        assert soon(lambda: connects(sessions["ana"].name, "postgres", 5432))
        assert not connects(sessions["ben"].name, "postgres", 5432)
        assert not connects(sessions["ana"].name, "1.1.1.1", 443)
    finally:
        cluster.kubectl("delete", "networkpolicy", "more-for-fraud")
    assert soon(lambda: not connects(sessions["ana"].name, "postgres", 5432))


def test_the_application_works_with_the_optional_limits(sessions, hub, url):
    """deploy/k8s/optional/app-egress.yaml, with this cluster's addresses in place of the examples."""
    yaml = pytest.importorskip("yaml")
    limits = yaml.safe_load((cluster.ROOT / "deploy/k8s/optional/app-egress.yaml").read_text(encoding="utf-8"))
    dns, session_pods, api, database, *_ = limits["spec"]["egress"]
    slices = json.loads(cluster.kubectl("get", "endpointslices", "-n", "default", "-o", "json"))["items"]
    addresses = [end["addresses"][0] for one in slices for end in one["endpoints"]]
    api["to"] = [{"ipBlock": {"cidr": f"{address}/32"}} for address in addresses]
    database["to"] = [{"podSelector": {"matchLabels": {"app": "postgres"}}}]
    policy("app-egress", limits["spec"]["podSelector"]["matchLabels"], [dns, session_pods, api, database])
    try:
        assert soon(lambda: not connects(hub["metadata"]["name"], "1.1.1.1", 443, container="hub"))
        # Signing in and starting a session need the database, the Kubernetes API and the session's own port.
        cam = Session(url, "cam", CREDIT)
        assert cam.works()
        read = "from statsforge_sas import lib; print(len(lib('warehouse')['accounts'].read()) > 0)"
        assert python(cam.name, read) == (True, "True\n")
        steps.stop_all(url, "cam")
        assert gone(cam)
    finally:
        cluster.kubectl("delete", "networkpolicy", "app-egress")


def test_a_session_has_no_cluster_rights_or_shared_passwords(sessions):
    for session in sessions.values():
        assert not execute(session.name, "ls", "/var/run/secrets/kubernetes.io/serviceaccount/token")[0]
        assert not execute(session.name, "ls", "/etc/statsforge-secrets")[0]
        _, environment = execute(session.name, "env")
        for file in cluster.SECRETS.rglob("*"):
            if file.is_file() and file.suffix != ".crt":  # a certificate is for showing to others
                assert file.read_text().strip() not in environment, file.name


@pytest.mark.parametrize(
    ("action", "allowed"),
    [
        (("create", "pods"), "yes"),
        (("create", "persistentvolumeclaims"), "yes"),
        (("delete", "persistentvolumeclaims"), "no"),
        (("get", "secrets"), "no"),
        (("create", "pods", "--subresource=exec"), "no"),
        (("create", "rolebindings"), "no"),
        (("list", "nodes"), "no"),
        (("list", "pods", "--all-namespaces"), "no"),
    ],
)
def test_the_hub_has_only_the_rights_it_needs(action, allowed):
    account = f"system:serviceaccount:{cluster.NAMESPACE}:statsforge-hub"
    line = ["kubectl", "--context", cluster.context(), "-n", cluster.NAMESPACE, "auth", "can-i", *action]
    assert subprocess.run([*line, f"--as={account}"], capture_output=True, text=True).stdout.strip() == allowed


def test_a_pod_from_elsewhere_reaches_only_the_web_port(sessions):
    """The database's pod stands in for some other application."""
    (database,) = get("pods", "-l", "app=postgres")["items"]

    def open_port(host, port):
        script = f"timeout 4 bash -c '</dev/tcp/{host}/{port}' && echo connected"
        return "connected" in execute(database["metadata"]["name"], "bash", "-c", script)[1]

    assert open_port("statsforge", 80)
    assert not open_port("statsforge", 8081) and not open_port("statsforge", 8082)
    assert not open_port(sessions["ana"].address, 8888)


def gone(session, seconds=90):
    for _ in range(seconds):
        names = {item["metadata"]["name"] for item in get("pods")["items"]}
        if session.name not in names:
            return True
        time.sleep(1)
    return False


def entitle(hub, user, teams):
    code = f"import json; f = open('/run/idp/users.json', 'r+'); u = json.load(f); u[{user!r}] = {teams!r}; "
    code += "f.seek(0); f.truncate(); json.dump(u, f)"
    assert python(hub["metadata"]["name"], code, container="idp")[0]


def test_sessions_reserve_less_than_they_may_use(sessions):
    resources = sessions["ana"].pod["spec"]["containers"][0]["resources"]
    assert (resources["requests"]["cpu"], resources["limits"]["cpu"]) == ("250m", "500m")


LARGER = """
import numpy as np, pandas as pd
from statsforge_sas import datastep, large, procedures, room
draw = np.random.default_rng(1)
def parts():
    for _ in range(100):
        values = {f"v{n}": draw.integers(0, 100, 50_000).astype(float) for n in range(50)}
        yield pd.DataFrame({"key": draw.integers(0, 10**9, 50_000), **values})
table = large.save(parts(), "wide")
ordered = datastep.sort(table, "key")
total = ordered.sql("SELECT count(*) AS n, sum(v1) AS v1 FROM data")
fit = procedures.reg(ordered, "v1", ["v2", "v3"]).tables["NObs"]["count"].iloc[1]
keys = ordered.head(1000)["key"]
free = room.free_memory()
print(len(ordered), total["n"].iloc[0], fit, keys.is_monotonic_increasing, table._need(table.columns) // 2 > 2 * 10**9,
      free < 10**9, str(table.path).startswith("/scratch/"))
"""


def test_a_table_that_is_larger_than_the_session(sessions):
    """5 million rows with 51 numbers are 2 GB, and this session is ended if it uses more than 1 GB."""
    worked, printed = python(sessions["fay"].name, LARGER, seconds=500)
    assert worked and printed.split()[-7:] == ["5000000", "5000000", "5000000", *["True"] * 4], printed
    assert execute(sessions["fay"].name, "ls", "/scratch") == (True, "")  # and nothing is left


def test_an_unused_session_stops_and_its_pod_goes(sessions, hub, url):
    entitle(hub, "kim", ["statsforge:commercial-banking:quick-look:member"])
    unused = Session(url, "kim", BRIEF)
    warning = "import sys; from pathlib import Path; "
    warning += "print((Path(sys.prefix) / 'share/jupyter/labextensions/statsforge/static/remoteEntry.js').exists())"
    assert python(unused.name, warning) == (True, "True\n")
    assert gone(unused, 150)
    assert sessions["ana"].works()


def test_leaving_the_team_removes_an_idle_session(sessions, hub):
    entitle(hub, "ben", [])
    assert gone(sessions["ben"])
    assert sessions["ana"].works()


def test_how_much_the_teams_use_is_known(sessions, url):
    """Sessions measure themselves and the team's folder, and the data gateway measures the tables."""
    pat, _ = steps.sign_in(url, "pat")

    seen = []

    def known():
        lines = csv.DictReader(io.StringIO(pat.get(f"{url}/hub/platform/usage.csv?days=1", timeout=30).text))
        (fraud,) = [line for line in lines if line["team"] == "fraud-analytics"]
        seen[:] = [fraud]
        measured = fraud["folder_bytes"] and int(fraud["database_bytes"] or 0) and int(fraud["most_memory_bytes"])
        return measured and int(fraud["people"]) >= 2

    assert soon(known, 330), seen  # the gateway tries again after five minutes


def test_settings_change_without_a_restart(sessions):
    """The ConfigMap changes in place. Kubernetes brings it to the containers, and each notices by itself."""

    def app():
        (pod,) = get("pods", "-l", "statsforge.dev/component=app", "--field-selector=status.phase=Running")["items"]
        return pod["metadata"]["name"], [one["restartCount"] for one in pod["status"]["containerStatuses"]]

    before, overlay = app(), HERE / "overlay"
    settings = cluster.SECRETS / "statsforge.toml"
    text = (overlay / "statsforge.toml").read_text()
    title = 'title = "Fraud Analytics"'
    assert title in text
    settings.write_text(text.replace(title, f"{title}\nmax_hours = 100", 1))
    files = (settings, overlay / "database-ca.crt")
    cluster.apply("configmap statsforge-settings", *(f"--from-file={file}" for file in files))
    changed = "organizations.retail-banking.teams.fraud-analytics.max_hours"
    for container in ("hub", "gateway", "packages"):
        assert soon(lambda name=container: changed in cluster.kubectl("logs", "deployment/statsforge", "-c", name), 180)
    assert app() == before and sessions["ana"].works()


def test_a_session_can_start_again_when_its_node_goes_away(sessions, url):
    """Someone empties a node for maintenance. The session on it ends, and its files are there on another node."""
    fay = sessions["fay"]
    node = fay.pod["spec"]["nodeName"]
    if len(all_nodes()) == 1:
        pytest.skip("this cluster has one node")
    assert execute(fay.name, "sh", "-c", "echo kept > /work/home/note.txt")[0]
    try:
        cluster.kubectl("drain", node, "--ignore-daemonsets", "--delete-emptydir-data", "--force", "--timeout=120s")
        # The cluster's name service may have been on that node too, and then takes a moment to start elsewhere.
        assert soon(sessions["ana"].works, 60)
        for _ in range(90):  # until the hub has noticed
            state = fay.browser.get(f"{url}/hub/api/users/fay", headers={"Referer": f"{url}/hub/home"}, timeout=30)
            if not any(server["ready"] or server["pending"] for server in state.json()["servers"].values()):
                break
            time.sleep(1)
        else:
            pytest.fail("The hub still thinks the session is running")
        again = Session(url, "fay", FRAUD)
        assert again.pod["spec"]["nodeName"] != node
        assert execute(again.name, "cat", "/work/home/note.txt") == (True, "kept\n")
        sessions["fay"] = again
    finally:
        cluster.kubectl("uncordon", node)


AN_EARLIER_DATABASE = """
import os
from alembic.script import ScriptDirectory
from jupyterhub import dbutil
from statsforge_hub.database import hub_address
from statsforge_hub.secretfiles import SecretFiles
from statsforge_hub.settings import load_settings
url = hub_address(load_settings(os.environ["STATSFORGE_SETTINGS"]), SecretFiles.from_environment())
scripts = ScriptDirectory(dbutil.ALEMBIC_DIR)
dbutil.downgrade(url, scripts.get_revision(scripts.get_current_head()).down_revision)
"""


def job(name, works=True):
    """Run one of deploy/k8s/jobs, and return what it printed."""
    # The made-up sign-in and Git server answer only inside the application's pod, so the check can't try those.
    lines = (HERE / "overlay" / "statsforge.toml").read_text().splitlines()
    settings = cluster.SECRETS / "statsforge.toml"
    unreachable = ("jobs.", 'client_id = "statsforge-dev-git"')
    settings.write_text("\n".join(line for line in lines if not line.startswith(unreachable)))
    files = (settings, HERE / "overlay" / "database-ca.crt")
    cluster.apply("configmap statsforge-job-settings", *(f"--from-file={file}" for file in files))
    cluster.kubectl("delete", "job", name, "--ignore-not-found")
    cluster.kubectl(
        "apply", "-f", cluster.ROOT / "deploy" / "k8s" / "jobs" / f"{name.removeprefix('statsforge-')}.yaml"
    )
    for _ in range(120):
        state = get("job", name).get("status", {})
        if state.get("succeeded") or state.get("failed"):
            break
        time.sleep(1)
    printed = cluster.kubectl("logs", f"job/{name}", "--all-containers")
    assert bool(state.get("succeeded")) == works, printed
    return printed


def test_sessions_outlive_the_hub(sessions, tunnel, url):
    """An upgrade replaces the application's pod. The sessions carry on, and the new hub still knows them."""
    assert "No problems found" in job("statsforge-check")
    # As if an earlier JupyterHub had made the tables, so the next one upgrades them.
    (pod,) = get("pods", "-l", "statsforge.dev/component=app", "--field-selector=status.phase=Running")["items"]
    worked, printed = python(pod["metadata"]["name"], AN_EARLIER_DATABASE, container="hub")
    assert worked, printed
    assert "from an earlier version" in job("statsforge-check")
    run = make_job(sessions["ana"], "long", 90, sessions["fay"].address)
    state = JOBS + "print(jobs.runs('long')['state'][0])"
    assert soon(lambda: "running" in python(sessions["ana"].name, state)[1], 90)
    tunnel[0].close()
    cluster.kubectl("rollout", "restart", "deployment/statsforge")
    cluster.kubectl("rollout", "status", "deployment/statsforge", "--timeout=300s")
    assert "Copied the hub's tables before upgrading them" in cluster.kubectl(
        "logs", "deployment/statsforge", "-c", "hub"
    )
    said = job("statsforge-check")
    assert "fits this version" in said and "There is a copy" in said
    # This image can't go back to itself, so the job stops without changing anything.
    assert "Nothing was changed" in job("statsforge-restore-database", works=False)
    names = {item["metadata"]["name"] for item in get("pods")["items"]}
    assert {sessions["ana"].name, sessions["fay"].name} <= names
    tunnel[0] = contextlib.ExitStack()
    tunnel[0].enter_context(cluster.forwarded())

    # The made-up sign-in restarted too and forgot everyone, so Ana signs in again.
    browser, _ = steps.sign_in(url, "ana")
    # The job didn't notice, or waited to tell the new hub.
    assert "[succeeded]" in ended(sessions["ana"], run)
    base = f"{url}/user/ana/"
    for _ in range(30):
        browser.get(base + "lab", timeout=30)
        if browser.get(base + "api/contents/", timeout=30).ok:
            break
        time.sleep(1)
    else:
        pytest.fail("The session that was running can't be opened")
    # The new hub knows it well enough to stop it.
    steps.stop_all(url, "ana")
    assert gone(sessions["ana"])
