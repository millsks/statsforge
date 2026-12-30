"""Lose everything, then get it back from copies, as docs/guides/backup.md describes. Runs after test_cluster.py."""

import contextlib
import importlib.util
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("STATSFORGE_CLUSTER"), reason="run `pixi run cluster-check`")

_place = importlib.util.spec_from_file_location("cluster_checks", Path(__file__).with_name("test_cluster.py"))
checks = importlib.util.module_from_spec(_place)
_place.loader.exec_module(checks)
cluster, steps, get, execute, python = checks.cluster, checks.steps, checks.get, checks.execute, checks.python
Session, all_nodes, FRAUD, CREDIT = checks.Session, checks.all_nodes, checks.FRAUD, checks.CREDIT

URL = "https://127.0.0.1:8000"
SQL = ["exec", "-i", "deployment/postgres", "--"]
# Stands in for a company's own storage backup: a pod that sees every folder.
KEEPER = """
apiVersion: v1
kind: Pod
metadata: {{ name: keeper, labels: {{ statsforge.dev/component: setup }} }}
spec:
  terminationGracePeriodSeconds: 0
  automountServiceAccountToken: false
  containers:
    - name: keeper
      image: statsforge:dev
      command: [sleep, "3600"]
      securityContext:
        allowPrivilegeEscalation: false
        capabilities: {{ drop: [ALL] }}
        runAsNonRoot: true
        seccompProfile: {{ type: RuntimeDefault }}
      volumeMounts: {mounts}
  volumes: {volumes}
"""
PACK = "import sys, tarfile; tarfile.open(fileobj=sys.stdout.buffer, mode='w|').add('/keep', arcname='.')"
UNPACK = "import sys, tarfile; tarfile.open(fileobj=sys.stdin.buffer, mode='r|').extractall('/keep', filter='data')"
SAVE = """
import pandas as pd
from statsforge_sas import formats, lib
lib("warehouse")["kept"].save(pd.DataFrame({"n": [1, 2, 3]}), mode="replace")
formats.save_format(formats.value_format("kept", {"1": "one"}), replace=True)
"""
LOOK = """
from statsforge_sas import formats, lib, team_packages
print(sorted(lib("warehouse")), lib("warehouse")["kept"].read()["n"].sum())
print(list(formats.team_formats()), team_packages()["package"].tolist())
"""


def raw(*arguments, **options):
    """kubectl for things that aren't text."""
    command = ["kubectl", "--context", cluster.context(), "-n", cluster.NAMESPACE, *arguments]
    return subprocess.run(command, check=True, capture_output=True, **options).stdout


def app(replicas):
    cluster.kubectl("scale", "deployment/statsforge", f"--replicas={replicas}")
    if replicas:
        cluster.kubectl("rollout", "status", "deployment/statsforge", "--timeout=300s")
    else:
        cluster.kubectl("wait", "--for=delete", "pod", "-l", "statsforge.dev/component=app", "--timeout=120s")


@contextlib.contextmanager
def keeper(claims):
    mounts = [{"name": f"v{number}", "mountPath": f"/keep/{name}"} for number, name in enumerate(claims)]
    volumes = [{"name": f"v{n}", "persistentVolumeClaim": {"claimName": name}} for n, name in enumerate(claims)]
    cluster.kubectl("apply", "-f", "-", input=KEEPER.format(mounts=json.dumps(mounts), volumes=json.dumps(volumes)))
    try:
        cluster.kubectl("wait", "--for=condition=Ready", "pod/keeper", "--timeout=120s")
        yield
    finally:
        cluster.kubectl("delete", "pod", "keeper", "--wait")


def test_an_empty_namespace_becomes_the_old_one():
    if len(all_nodes()) > 1:
        pytest.skip("one node is enough for this")
    with cluster.forwarded():
        steps.stop_all(URL, "ana")
        ana = Session(URL, "ana", FRAUD)
        for place, text in (("/work/home/mine.txt", "hers"), ("/work/team/ours.txt", "the team's")):
            assert execute(ana.name, "sh", "-c", f'echo "{text}" > {place}')[0]
        assert python(ana.name, SAVE) == (True, "")
        assert python(ana.name, checks.PUBLISH)[0]
        before = python(ana.name, LOOK)
        assert before[0] and "'kept'" in before[1] and "'tiny'" in before[1], before[1]

    # Copy it, with everything running.
    claims = {
        claim["metadata"]["name"]: claim
        for claim in get("persistentvolumeclaims")["items"]
        if claim["metadata"]["name"].startswith(("home-", "team-", "statsforge-"))
    }
    assert {"home-ana", "team-retail-banking--fraud-analytics", "statsforge-team-packages"} <= set(claims)
    with keeper(claims):
        files = raw("exec", "keeper", "--", "python", "-c", PACK)
    database = raw(*SQL, "pg_dump", "-U", "postgres", "-Fc", "statsforge")

    cluster.kubectl("delete", "namespace", cluster.NAMESPACE, "--wait", "--timeout=300s")
    started = time.monotonic()
    cluster.install()  # the application, settings and secrets, and an empty database
    app(0)
    raw(*SQL, "pg_restore", "-U", "postgres", "-d", "statsforge", "--clean", "--if-exists", input=database)
    for name, claim in claims.items():
        if name != "statsforge-team-packages":  # it belongs to the application, so it's there already
            wanted = {key: claim["spec"][key] for key in ("accessModes", "resources", "storageClassName")}
            about = {"name": name, "labels": claim["metadata"].get("labels", {})}
            made = {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": about, "spec": wanted}
            cluster.kubectl("apply", "-f", "-", input=json.dumps(made))
    with keeper(claims):
        raw("exec", "-i", "keeper", "--", "python", "-c", UNPACK, input=files)
    app(1)
    print(f"Restored in {time.monotonic() - started:.0f} seconds")

    with cluster.forwarded():
        # The hub remembers Ana, and has noticed that her old session is gone.
        ana = Session(URL, "ana", FRAUD)
        assert execute(ana.name, "cat", "/work/home/mine.txt", "/work/team/ours.txt") == (True, "hers\nthe team's\n")
        assert python(ana.name, LOOK) == before
        assert execute(ana.name, "sh", "-c", "echo more >> /work/home/mine.txt")[0]
        ben = Session(URL, "ben", CREDIT)
        assert not execute(ben.name, "cat", "/work/team/ours.txt")[0]


def test_only_the_hubs_records_are_lost():
    """People sign in again, and everything they made is there. Running sessions are the only loss."""
    if len(all_nodes()) > 1:
        pytest.skip("one node is enough for this")
    app(0)
    empty = "DROP SCHEMA statsforge CASCADE; CREATE SCHEMA statsforge; "
    empty += "GRANT USAGE, CREATE ON SCHEMA statsforge TO statsforge_hub"
    cluster.kubectl(*SQL, "psql", "-U", "postgres", "-d", "statsforge", "-c", empty)
    (old,) = get("pods", "-l", "hub.jupyter.org/username=ana")["items"]
    app(1)
    with cluster.forwarded():
        ana = Session(URL, "ana", FRAUD)
        assert ana.pod["metadata"]["uid"] != old["metadata"]["uid"]
        assert "hers" in execute(ana.name, "cat", "/work/home/mine.txt")[1]
        assert ana.works()


def test_the_application_comes_back_by_itself():
    """Its pod is gone without warning. Sessions keep running, and a new pod takes over."""
    (pod,) = get("pods", "-l", "statsforge.dev/component=app", "--field-selector=status.phase=Running")["items"]
    before = {one["metadata"]["uid"] for one in get("pods", "-l", "statsforge.dev/component=session")["items"]}
    started = time.monotonic()
    gone = pod["metadata"]["name"]
    cluster.kubectl("delete", "pod", gone, "--grace-period=0", "--force")
    # `rollout status` can answer before Kubernetes has noticed, and then says that all is well.
    for _ in range(300):
        found = get("pods", "-l", "statsforge.dev/component=app")["items"]
        states = [one["status"].get("containerStatuses", []) for one in found if one["metadata"]["name"] != gone]
        if any(state and all(container["ready"] for container in state) for state in states):
            break
        time.sleep(1)
    print(f"Back in {time.monotonic() - started:.0f} seconds")
    assert before == {one["metadata"]["uid"] for one in get("pods", "-l", "statsforge.dev/component=session")["items"]}
    with cluster.forwarded():
        assert steps.sign_in(URL, "ana")[1].ok


def test_the_database_goes_away_for_a_while():
    """Open sessions carry on, nobody is told that their sign-in is wrong, and nothing needs a restart."""

    def allow(answer):
        close = "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'statsforge'"
        for statement in (f"ALTER DATABASE statsforge ALLOW_CONNECTIONS {answer}", close):
            cluster.kubectl(*SQL, "psql", "-U", "postgres", "-c", statement)

    read = "from statsforge_sas import lib; print(len(lib('warehouse')['alerts'].read()))"
    with cluster.forwarded():
        steps.stop_all(URL, "ana")
        ana = Session(URL, "ana", FRAUD)
        assert python(ana.name, read) == (True, "4\n")
        allow("false")
        try:
            time.sleep(12)  # longer than the gateway remembers an answer
            assert ana.works()
            assert python(ana.name, "from statsforge_sas import lib; print(len(lib('fraud')['alerts'].read()))")[0]
            worked, printed = python(ana.name, read)
            assert not worked and "The hub isn't answering" in printed, printed
        finally:
            allow("true")
        for _ in range(30):
            if python(ana.name, read) == (True, "4\n"):
                break
            time.sleep(1)
        else:
            pytest.fail("Tables can't be read again")
        assert steps.sign_in(URL, "ben")[1].ok
        # So that all of this can run again.
        steps.stop_all(URL, "ana")
        cluster.kubectl(*SQL, "psql", "-U", "postgres", "-d", "statsforge", "-c", "DROP TABLE IF EXISTS fraud.kept")
