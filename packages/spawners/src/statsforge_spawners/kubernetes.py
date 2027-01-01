"""Kubernetes spawner. All sessions share one namespace, so each pod gets only its team's access."""

import json
import os
import secrets
from pathlib import Path

from jupyterhub.utils import exponential_backoff
from kubernetes_asyncio.client.rest import ApiException
from kubespawner import KubeSpawner
from kubespawner.objects import make_pvc
from statsforge_hub import certificates
from statsforge_hub.settings import SESSION_PORT

from . import SESSION_ENVIRONMENT, RemembersAccess, session_arguments, session_logs, time_limits
from .certificate import HasCertificate

LABEL = "statsforge.dev"
ENVIRONMENTS = "/app/.pixi/envs"  # where deploy/images/Containerfile puts them
SESSIONS_SERVICE = "statsforge-sessions"  # gives each session a name that its certificate can hold
NAMESPACE_FILE = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")


def pod_settings(
    launch, options: dict, data_url: str = "", projects: dict | None = None, git: dict | None = None
) -> dict:
    """KubeSpawner settings for one session. Kept free of side effects so it can be tested."""
    team, pack = launch.team, launch.pack
    # A pack without its own image runs from the application's, which holds an environment for each pack.
    image, command, python, search_path = pack.image, "jupyterhub-singleuser", "python", {}
    if not image:
        image = options.get("image", "")
        folder = f"{options.get('environments_dir', ENVIRONMENTS).rstrip('/')}/{pack.environment}/bin"
        command, python, search_path = f"{folder}/{command}", f"{folder}/python", {"PATH": f"{folder}:/usr/bin:/bin"}

    scratch_size = options.get("scratch_size", "20Gi")
    home = {"persistentVolumeClaim": {"claimName": f"home-{launch.user_slug}"}}
    if launch.job:  # always an empty one, so nothing is left over from another run
        home = {"emptyDir": {"sizeLimit": options.get("home_size", "10Gi")}}
    volumes = [
        {"name": "home", **home},
        {"name": "team", "persistentVolumeClaim": {"claimName": f"team-{launch.team_slug}"}},
        # The node's own disk, for tables that are larger than the memory. It goes away with the session.
        {"name": "scratch", "emptyDir": {"sizeLimit": scratch_size}},
    ]
    mounts = [
        {"name": "home", "mountPath": "/work/home"},
        {"name": "team", "mountPath": "/work/team", "readOnly": not launch.can_write},
        {"name": "scratch", "mountPath": "/scratch"},
    ]
    releases, git_settings = {}, {}
    if git and not launch.job:
        about = json.dumps(git).replace("{", "{{").replace("}", "}}")
        git_settings = {"STATSFORGE_GIT": about, "GIT_CONFIG_SYSTEM": "/tmp/statsforge/gitconfig"}  # noqa: S108
    if team.jobs and team.jobs.releasers and not launch.job:
        volumes.append({"name": "releases", "emptyDir": {"sizeLimit": "2Gi"}})
        mounts.append({"name": "releases", "mountPath": "/work/releases"})
        releases = {"STATSFORGE_RELEASES": "/work/releases"}
    libraries = {}
    for index, (name, library) in enumerate(sorted(team.libraries.items())):
        if library["kind"] in ("postgres", "s3"):
            libraries[name] = library
            continue
        path = f"/libraries/{name}"
        volumes.append(
            {
                "name": f"library-{index}",
                "persistentVolumeClaim": {"claimName": library["claim"], "readOnly": True},
            }
        )
        mounts.append({"name": f"library-{index}", "mountPath": path, "readOnly": True})
        libraries[name] = {"kind": library["kind"], "path": path}

    return {
        "image": image,
        "cmd": [python, "-m", "statsforge_session", command],
        "args": session_arguments(projects),
        "notebook_dir": "/work",
        "port": SESSION_PORT,
        "cpu_limit": launch.limits["cpu_limit"],
        "mem_limit": launch.limits["mem_limit"],
        # Without these, Kubernetes would reserve the limits.
        "cpu_guarantee": launch.limits["cpu_request"],
        "mem_guarantee": launch.limits["mem_request"],
        "extra_labels": {
            f"{LABEL}/component": "session",
            **({f"{LABEL}/{'app' if launch.app else 'job'}-run": launch.job} if launch.job else {}),
            f"{LABEL}/organization": team.organization,
            f"{LABEL}/team": team.name,
        },
        "pvc_name": f"home-{launch.user_slug}",
        "storage_pvc_ensure": not launch.job,
        "storage_class": options.get("home_storage_class"),  # None is the cluster's default
        "storage_capacity": options.get("home_size", "10Gi"),
        "storage_access_modes": ["ReadWriteMany"],
        "volumes": volumes,
        "volume_mounts": mounts,
        "environment": {
            **SESSION_ENVIRONMENT,
            **search_path,
            "HOME": "/work/home",
            "STATSFORGE_TEAM": team.key,
            "STATSFORGE_TEAM_FOLDER": "/work/team",
            "STATSFORGE_PACK": launch.pack.name,
            "STATSFORGE_SCRATCH": "/scratch",
            "STATSFORGE_SCRATCH_SIZE": scratch_size,
            "POLARS_TEMP_DIR": "/scratch",
            **time_limits(launch),
            **releases,
            **git_settings,
            # KubeSpawner formats environment values as templates, so JSON braces are doubled.
            "STATSFORGE_LIBRARIES": json.dumps(libraries).replace("{", "{{").replace("}", "}}"),
            "STATSFORGE_DATA_URL": data_url,
            "STATSFORGE_PROJECTS": json.dumps(projects).replace("{", "{{").replace("}", "}}"),
            # Local disk, so downloads don't fill the home folder.
            "PIXI_CACHE_DIR": "/tmp/pixi-cache",  # noqa: S108
            # Holds this session's own token, so it stays in the pod.
            "RATTLER_AUTH_FILE": "/tmp/statsforge/pixi.json",  # noqa: S108
        },
        "extra_container_config": {"envFrom": [{"secretRef": {"name": f"team-{launch.team_slug}", "optional": True}}]},
        "service_account": None,
        "automount_service_account_token": False,
        # Clusters that enforce the restricted policy refuse a pod that doesn't say all of this.
        "allow_privilege_escalation": False,
        "container_security_context": {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "runAsNonRoot": True,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
    }


def team_volume(team, options: dict):
    """The claim for a team's shared folder. An existing one is used as it is, whoever made it."""
    storage_class = options.get("team_storage_class", options.get("home_storage_class"))
    return make_pvc(
        name=f"team-{team.organization}--{team.name}",
        storage_class=storage_class,
        access_modes=["ReadWriteMany"],
        selector=None,
        storage=team.storage_size,
        labels={
            f"{LABEL}/component": "team-storage",
            f"{LABEL}/organization": team.organization,
            f"{LABEL}/team": team.name,
        },
    )


class NoTeamFolder(Exception):
    jupyterhub_message = "Your team's shared folder couldn't be created. An administrator can find out why in the log."


class TeamKubeSpawner(HasCertificate, RemembersAccess, KubeSpawner):
    # The volume is chosen on every launch and never restored from an earlier session.
    remember_pvc_name = False
    # Files outlive people, sessions and teams. The hub has no right to delete volumes either.
    delete_pvc = False
    earlier_image = ""

    def apply_launch(self, launch, settings):
        self.can_write, self.earlier_image = launch.can_write, launch.image
        self.team_volume = team_volume(launch.team, settings.kubernetes)
        projects = settings.projects_for(launch.team)
        given = settings.data.get("url", ""), projects, settings.git_for(launch.team)
        for name, value in pod_settings(launch, settings.kubernetes, *given).items():
            setattr(self, name, value)
        self.environment = self.environment | session_logs(settings)
        # A new name each time, so nothing can connect to an earlier session's address by mistake.
        host = f"{launch.team.name[:40].rstrip('-')}-{secrets.token_hex(6)}"
        self.extra_pod_config = {
            "hostname": host,
            "subdomain": settings.kubernetes.get("sessions_service", SESSIONS_SERVICE),
        }

    def session_hosts(self):
        return [f"{self.extra_pod_config['hostname']}.{self.extra_pod_config['subdomain']}"]

    def _get_pod_url(self, pod):
        # Read from the pod, because the hub also asks after a restart, when it has forgotten what it chose.
        host, service = pod["spec"].get("hostname"), pod["spec"].get("subdomain")
        if not (host and service and certificates.FOLDER in os.environ):
            return super()._get_pod_url(pod)
        return f"https://{host}.{service}:{self._get_pod_port(pod)}"

    async def start(self):
        if not self.image:
            await self._use_the_hubs_image()
        if self.earlier_image:  # a run is repeated with the packages that it had
            self.image = self.earlier_image
        await self._create_the_teams_folder()
        # KubeSpawner would make a Secret and a Service for each session. This one needs neither.
        encrypted, self.internal_ssl = self.internal_ssl, False
        try:
            return await super().start()
        finally:
            self.internal_ssl = encrypted

    async def _create_the_teams_folder(self):
        name = self.team_volume.metadata.name
        try:
            await exponential_backoff(
                lambda: self._make_create_pvc_request(self.team_volume, self.k8s_api_request_timeout),
                f"Kubernetes didn't answer about {name}",
                timeout=self.k8s_api_request_retry_timeout,
            )
        except (ApiException, TimeoutError) as error:
            self.log.error("Can't create the volume claim %s: %s", name, error)
            raise NoTeamFolder(name) from error

    async def _use_the_hubs_image(self):
        """Run the session from the image the hub is running from, so nobody has to keep a second tag in step."""
        name, namespace = os.environ.get("HOSTNAME", ""), NAMESPACE_FILE.read_text().strip()
        pod = await self.api.read_namespaced_pod(name, namespace)
        containers = {container.name: container.image for container in pod.spec.containers}
        if "hub" not in containers and len(set(containers.values())) != 1:
            raise RuntimeError("Can't tell which image to use. Set kubernetes.image in the settings file.")
        self.image = containers.get("hub") or next(iter(containers.values()))
        if not self.image_pull_secrets:
            self.image_pull_secrets = [secret.name for secret in pod.spec.image_pull_secrets or []]
