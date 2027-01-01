import asyncio
import dataclasses
import json
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("kubespawner", reason="the spawners don't run on Windows")

from cryptography import x509
from kubernetes_asyncio.client.rest import ApiException
from statsforge_hub import certificates
from statsforge_hub.launch import Launch
from statsforge_hub.settings import AppLimits, JobAccount, Pack, Team
from statsforge_spawners.kubernetes import NoTeamFolder, TeamKubeSpawner, pod_settings
from statsforge_spawners.local import LocalTeamSpawner

LOGS = {"logs": {"format": "json"}, "hub": {"environment": "prod"}}
PROJECTS = {"channels": ["conda-forge"], "pypi_index": "https://pypi.org/simple"}


def make(org="retail-banking", team="fraud-analytics", user="ana"):
    libraries = {"fraud": {"kind": "sas", "claim": "sas-fraud"}}
    pack = Pack("data-science", "Data science", "0.1.0", "data-science", image="example.test/data-science:0.1.0")
    return Launch(user, Team(org, team, team, 5, 2, "4G", libraries), pack)


def claims(launch):
    volumes = pod_settings(launch, {})["volumes"]
    return {volume["persistentVolumeClaim"]["claimName"] for volume in volumes if "persistentVolumeClaim" in volume}


def test_only_this_teams_volumes_are_mounted():
    assert claims(make()) == {"home-ana", "team-retail-banking--fraud-analytics", "sas-fraud"}


def test_similar_team_names_do_not_share_a_volume():
    first, second = claims(make("a-b", "c")), claims(make("a", "b-c"))
    assert first & second == {"home-ana", "sas-fraud"}


def test_the_pod_kubespawner_builds(monkeypatch):
    monkeypatch.setattr("kubespawner.spawner.load_config", lambda **_: None)
    monkeypatch.setattr("kubespawner.spawner.shared_client", lambda *_: None)
    spawner = TeamKubeSpawner(_mock=True, namespace="statsforge")
    spawner.user = SimpleNamespace(name="ana", id=1, url="/user/ana/", escaped_name="ana")
    spawner.apply_launch(
        make(),
        SimpleNamespace(**LOGS, kubernetes={}, data={}, projects_for=lambda team: PROJECTS, git_for=lambda team: None),
    )
    pod = asyncio.run(spawner.get_pod_manifest()).to_dict()

    spec, container = pod["spec"], pod["spec"]["containers"][0]
    assert spec["automount_service_account_token"] is False
    assert container["security_context"] == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "runAsNonRoot": True,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    assert pod["metadata"]["labels"]["statsforge.dev/team"] == "fraud-analytics"
    # What it reserves is less than what it may use.
    assert container["resources"]["requests"] == {"cpu": 0.25, "memory": 1024**3}
    assert container["resources"]["limits"] == {"cpu": 2.0, "memory": 4 * 1024**3}
    environment = {item["name"]: item["value"] for item in container["env"]}
    assert environment["STATSFORGE_IDLE_HOURS"] == "4" and "STATSFORGE_STOP_AT" not in environment
    assert json.loads(environment["STATSFORGE_LIBRARIES"]) == {"fraud": {"kind": "sas", "path": "/libraries/fraud"}}
    assert json.loads(environment["STATSFORGE_PROJECTS"]) == PROJECTS
    mounts = {mount["mount_path"]: mount.get("read_only") for mount in container["volume_mounts"]}
    assert mounts["/libraries/fraud"] is True


def test_database_libraries_go_through_the_gateway():
    launch = make()
    database = {"kind": "postgres", "schema": "fraud"}
    launch = dataclasses.replace(launch, team=dataclasses.replace(launch.team, libraries={"warehouse": database}))
    settings = pod_settings(launch, {}, "http://statsforge:8082")
    assert "STATSFORGE_GIT" not in settings["environment"]
    assert settings["environment"]["STATSFORGE_DATA_URL"] == "http://statsforge:8082"
    assert [volume["name"] for volume in settings["volumes"]] == ["home", "team", "scratch"]


def test_readers_get_a_read_only_team_folder():
    def team_mount(launch):
        return next(mount for mount in pod_settings(launch, {})["volume_mounts"] if mount["name"] == "team")

    assert team_mount(make())["readOnly"] is True
    assert team_mount(dataclasses.replace(make(), can_write=True))["readOnly"] is False


def without_image(launch):
    return dataclasses.replace(launch, pack=dataclasses.replace(launch.pack, image=""))


def test_a_pack_with_its_own_image_runs_from_it():
    settings = pod_settings(make(), {"image": "example.test/statsforge:1"})
    assert (settings["image"], settings["cmd"]) == (
        "example.test/data-science:0.1.0",
        ["python", "-m", "statsforge_session", "jupyterhub-singleuser"],
    )
    assert "PATH" not in settings["environment"]


def test_other_packs_run_from_the_application_image():
    settings = pod_settings(without_image(make()), {"image": "example.test/statsforge:1"})
    folder = "/app/.pixi/envs/data-science/bin"
    assert (settings["image"], settings["cmd"]) == (
        "example.test/statsforge:1",
        [f"{folder}/python", "-m", "statsforge_session", f"{folder}/jupyterhub-singleuser"],
    )
    assert settings["environment"]["PATH"].split(":")[0] == folder
    moved = pod_settings(without_image(make()), {"environments_dir": "/srv/envs/"})
    assert moved["cmd"][-1] == "/srv/envs/data-science/bin/jupyterhub-singleuser"


def start_session(monkeypatch, tmp_path, containers, options=None, launch=None):
    """Start a session with a stand-in for the cluster, and return the image and pull secrets it used."""
    monkeypatch.setattr("kubespawner.spawner.load_config", lambda **_: None)
    monkeypatch.setattr("kubespawner.spawner.shared_client", lambda *_: None)
    (tmp_path / "namespace").write_text("statsforge\n")
    monkeypatch.setattr("statsforge_spawners.kubernetes.NAMESPACE_FILE", tmp_path / "namespace")
    monkeypatch.setenv("HOSTNAME", "statsforge-abc")
    asked = []

    class Cluster:
        async def read_namespaced_pod(self, name, namespace):
            asked.append((name, namespace))
            found = [SimpleNamespace(name=key, image=value) for key, value in containers.items()]
            return SimpleNamespace(
                spec=SimpleNamespace(containers=found, image_pull_secrets=[SimpleNamespace(name="registry")])
            )

        async def create_namespaced_persistent_volume_claim(self, namespace, body):
            pass

    async def started(spawner):
        return spawner.image, spawner.image_pull_secrets

    monkeypatch.setattr("kubespawner.KubeSpawner.start", started)
    spawner = TeamKubeSpawner(_mock=True, namespace="statsforge")
    spawner.api = Cluster()
    settings = SimpleNamespace(
        **LOGS, kubernetes=options or {}, data={}, projects_for=lambda team: PROJECTS, git_for=lambda team: None
    )
    spawner.apply_launch(launch or without_image(make()), settings)
    return asyncio.run(spawner.start()), asked


def test_the_hub_finds_its_own_image(monkeypatch, tmp_path):
    ours = "registry.example.test/statsforge@sha256:1"
    asked = [("statsforge-abc", "statsforge")]
    # An injected helper container, such as a service mesh's, doesn't confuse it.
    found = start_session(monkeypatch, tmp_path, {"mesh": "example.test/mesh:1", "hub": ours})
    assert found == ((ours, ["registry"]), asked)
    # A chart can name the only container anything it likes.
    assert start_session(monkeypatch, tmp_path, {"main": ours}) == ((ours, ["registry"]), asked)
    with pytest.raises(RuntimeError, match=r"kubernetes\.image"):
        start_session(monkeypatch, tmp_path, {"main": ours, "mesh": "example.test/mesh:1"})


def test_a_session_gets_its_own_name_and_certificate(monkeypatch, tmp_path):
    """And the hub needs no Secret or Service for each one, so it doesn't need the right to make them."""
    monkeypatch.setattr("kubespawner.spawner.load_config", lambda **_: None)
    monkeypatch.setattr("kubespawner.spawner.shared_client", lambda *_: None)
    certificates.make(tmp_path / "from")
    known = SimpleNamespace(data={}, package_gateway={}, kubernetes={}, hub={"spawner": "kubernetes"})
    certificates.issue(known, tmp_path / "from", tmp_path / "to")
    monkeypatch.setenv("STATSFORGE_CERTIFICATES", str(tmp_path / "to" / "hub"))
    during = []

    async def started(spawner):
        during.append(spawner.internal_ssl)
        return "https://" + spawner.session_hosts()[0] + ":8888"

    monkeypatch.setattr("kubespawner.KubeSpawner.start", started)
    settings = SimpleNamespace(
        **LOGS, kubernetes={}, data={}, projects_for=lambda team: PROJECTS, git_for=lambda team: None
    )
    spawner = TeamKubeSpawner(_mock=True, namespace="statsforge", internal_ssl=True)
    spawner.api = Storage()
    names = set()
    for _ in range(2):  # the hub keeps the spawner when someone starts their session again
        spawner.apply_launch(make(), settings)
        asyncio.run(spawner.create_certs())
        address = asyncio.run(spawner.start())
        host = address.removeprefix("https://").removesuffix(":8888")
        assert host.startswith("fraud-analytics-") and host.endswith(".statsforge-sessions")
        given = x509.load_pem_x509_certificate(spawner._certificate.encode())
        listed = given.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        assert listed.get_values_for_type(x509.DNSName) == [host]
        names.add(host)
    assert during == [False, False] and spawner.internal_ssl and len(names) == 2

    # After a restart, all the hub has is the pod.
    fresh = TeamKubeSpawner(_mock=True, namespace="statsforge", internal_ssl=True)
    port = {"name": "notebook-port", "containerPort": 8888}
    spec = {**spawner.extra_pod_config, "containers": [{"ports": [port]}]}
    assert fresh._get_pod_url({"spec": spec, "metadata": {"name": "x"}}) == address


def test_a_named_image_needs_no_lookup(monkeypatch, tmp_path):
    named = {"image": "example.test/statsforge:1"}
    assert start_session(monkeypatch, tmp_path, {}, named)[0][0] == "example.test/statsforge:1"
    (image, _), asked = start_session(monkeypatch, tmp_path, {}, launch=make())
    assert (image, asked) == ("example.test/data-science:0.1.0", [])


def test_turning_projects_off_leaves_only_the_packs_python():
    only_python = "--KernelSpecManager.allowed_kernelspecs=python3"
    assert only_python in pod_settings(make(), {})["args"]
    assert only_python not in pod_settings(make(), {}, projects=PROJECTS)["args"]


@pytest.mark.parametrize("kind", [LocalTeamSpawner, TeamKubeSpawner])
def test_a_session_remembers_what_it_can_write_when_the_hub_restarts(kind, monkeypatch):
    monkeypatch.setattr("kubespawner.spawner.load_config", lambda **_: None)
    monkeypatch.setattr("kubespawner.spawner.shared_client", lambda *_: None)

    def restarted(state):
        spawner = kind(_mock=True) if kind is TeamKubeSpawner else kind()
        spawner.user = SimpleNamespace(name="ana", id=1, url="/user/ana/", escaped_name="ana")
        spawner.load_state(state)
        return spawner

    running = restarted({})
    assert running.can_write is None  # started before sessions kept a record
    for given in (True, False):
        running.can_write = given
        assert restarted(running.get_state()).can_write is given
    running.clear_state()
    assert "can_write" not in running.get_state()


def test_a_session_knows_when_its_longest_time_ends():
    launch = make()
    timed = dataclasses.replace(launch, team=dataclasses.replace(launch.team, idle_hours=0, max_hours=8))
    environment = pod_settings(timed, {})["environment"]
    assert environment["STATSFORGE_IDLE_HOURS"] == "0"
    assert abs(int(environment["STATSFORGE_STOP_AT"]) - time.time() - 8 * 3600) < 60


class Storage:
    """A cluster that knows some claims, and may refuse to make more."""

    def __init__(self, *existing, refuses=False):
        self.claims, self.refuses, self.made = set(existing), refuses, []

    async def create_namespaced_persistent_volume_claim(self, namespace, body):
        if self.refuses:  # Kubernetes looks at quotas and rights before it looks for the name
            raise ApiException(status=403, reason="exceeded quota")
        if body.metadata.name in self.claims:
            raise ApiException(status=409)
        self.claims.add(body.metadata.name)
        self.made.append(body)

    async def read_namespaced_persistent_volume_claim(self, name, namespace):
        if name not in self.claims:
            raise ApiException(status=404)


def start_on(monkeypatch, storage, options=None, team=None):
    monkeypatch.setattr("kubespawner.spawner.load_config", lambda **_: None)
    monkeypatch.setattr("kubespawner.spawner.shared_client", lambda *_: None)

    async def started(spawner):
        return "started"

    monkeypatch.setattr("kubespawner.KubeSpawner.start", started)
    spawner = TeamKubeSpawner(_mock=True, namespace="statsforge")
    spawner.api = storage
    launch = make()
    launch = dataclasses.replace(launch, team=dataclasses.replace(launch.team, **(team or {})))
    settings = SimpleNamespace(
        **LOGS, kubernetes=options or {}, data={}, projects_for=lambda team: PROJECTS, git_for=lambda team: None
    )
    spawner.apply_launch(launch, settings)
    return asyncio.run(spawner.start())


TEAM_CLAIM = "team-retail-banking--fraud-analytics"


def test_a_teams_first_session_makes_its_folder(monkeypatch):
    storage = Storage()
    options = {"home_storage_class": "shared-files"}
    assert start_on(monkeypatch, storage, options, {"storage_size": "200Gi"}) == "started"
    (claim,) = storage.made
    assert (claim.metadata.name, claim.spec.storage_class_name) == (TEAM_CLAIM, "shared-files")
    assert claim.spec.access_modes == ["ReadWriteMany"]
    assert claim.spec.resources.requests == {"storage": "200Gi"}
    assert start_on(monkeypatch, storage, options) == "started" and len(storage.made) == 1

    storage = Storage()
    start_on(monkeypatch, storage, {**options, "team_storage_class": "bigger"})
    assert storage.made[0].spec.storage_class_name == "bigger"
    storage = Storage()
    start_on(monkeypatch, storage)
    assert storage.made[0].spec.storage_class_name is None  # the cluster's default, not "no class"


def test_a_folder_that_exists_is_enough(monkeypatch):
    assert start_on(monkeypatch, Storage(TEAM_CLAIM, refuses=True)) == "started"


def test_a_folder_that_cannot_be_made_is_explained(monkeypatch):
    with pytest.raises(NoTeamFolder) as problem:
        start_on(monkeypatch, Storage(refuses=True))
    assert "shared folder" in problem.value.jupyterhub_message


def test_the_hub_never_deletes_a_folder():
    assert TeamKubeSpawner.delete_pvc is False


def test_an_app_reads_the_team_folder_and_has_limits_of_its_own():
    launch = make(user="job:retail-banking:fraud-analytics")
    team = dataclasses.replace(launch.team, jobs=JobAccount("a", apps=AppLimits(mem_limit="512M", cpu_limit=0.1)))
    settings = pod_settings(dataclasses.replace(launch, team=team, job="ab12", kind="app"), {})
    assert next(one for one in settings["volume_mounts"] if one["name"] == "team")["readOnly"] is True
    assert (settings["mem_limit"], settings["cpu_limit"]) == ("512M", 0.1)
    assert (settings["mem_guarantee"], settings["cpu_guarantee"]) == ("512M", 0.1)
    assert settings["environment"]["STATSFORGE_APP"] == "1" and settings["environment"]["STATSFORGE_JOB"] == "ab12"
    assert settings["extra_labels"]["statsforge.dev/app-run"] == "ab12"


def test_a_job_starts_with_an_empty_home_and_no_idle_limit():
    settings = pod_settings(dataclasses.replace(make(user="job:retail-banking:fraud-analytics"), job="ab12"), {})
    home = next(volume for volume in settings["volumes"] if volume["name"] == "home")
    assert home == {"name": "home", "emptyDir": {"sizeLimit": "10Gi"}} and settings["storage_pvc_ensure"] is False
    assert settings["environment"]["STATSFORGE_JOB"] == "ab12" and "STATSFORGE_APP" not in settings["environment"]
    assert "STATSFORGE_IDLE_HOURS" not in settings["environment"]
    # The network rules find it by this, as they do any other session.
    assert settings["extra_labels"]["statsforge.dev/component"] == "session"
    assert settings["extra_labels"]["statsforge.dev/job-run"] == "ab12"


def test_people_get_a_releases_folder_and_jobs_do_not():
    launch = make()
    with_releases = dataclasses.replace(launch.team, jobs=JobAccount("a", releasers=("ci",)))
    settings = pod_settings(dataclasses.replace(launch, team=with_releases), {})
    assert {"name": "releases", "mountPath": "/work/releases"} in settings["volume_mounts"]
    assert settings["environment"]["STATSFORGE_RELEASES"] == "/work/releases"
    for other in (launch, dataclasses.replace(launch, team=with_releases, job="ab12")):
        assert "STATSFORGE_RELEASES" not in pod_settings(other, {})["environment"]


def test_people_get_git_and_jobs_do_not():
    git = {"gateway": "https://statsforge:8083", "servers": {"github": "https://github.com"}, "connect": "https://x"}
    environment = pod_settings(make(), {}, git=git)["environment"]
    assert json.loads(environment["STATSFORGE_GIT"].format()) == git  # as KubeSpawner reads it
    assert environment["GIT_CONFIG_SYSTEM"] == "/tmp/statsforge/gitconfig"  # noqa: S108
    job = pod_settings(dataclasses.replace(make(), job="ab12"), {}, git=git)["environment"]
    assert "STATSFORGE_GIT" not in job and "GIT_CONFIG_SYSTEM" not in job


def test_sessions_have_a_disk_for_large_tables():
    settings = pod_settings(make(), {"scratch_size": "5Gi"})
    assert {"name": "scratch", "emptyDir": {"sizeLimit": "5Gi"}} in settings["volumes"]
    assert {"name": "scratch", "mountPath": "/scratch"} in settings["volume_mounts"]
    found = settings["environment"]
    assert (found["STATSFORGE_SCRATCH"], found["STATSFORGE_SCRATCH_SIZE"]) == ("/scratch", "5Gi")
    assert pod_settings(make(), {})["environment"]["STATSFORGE_SCRATCH_SIZE"] == "20Gi"
