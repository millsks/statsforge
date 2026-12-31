"""Development spawner. Every session runs as the same OS user, so it does not isolate teams."""

import json
import os
import shutil
import time
from pathlib import Path

from jupyterhub.spawner import SimpleLocalProcessSpawner
from tornado import web
from traitlets import Unicode

from . import SESSION_ENVIRONMENT, RemembersAccess, session_arguments, session_logs, time_limits
from .certificate import HasCertificate

PROXY_VARIABLES = [
    *("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"),
    *("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE"),
]


def _link(link: Path, target: Path):
    target.mkdir(parents=True, exist_ok=True)
    if not link.is_symlink():
        link.symlink_to(target)


def _forget_old(*folders: Path):
    """What jobs left behind. Kubernetes does this by itself, because the folder goes with the pod."""
    for folder in folders:
        for old in folder.glob("*"):
            if time.time() - old.lstat().st_mtime > 7 * 24 * 3600:
                shutil.rmtree(old, ignore_errors=True)


class LocalTeamSpawner(HasCertificate, RemembersAccess, SimpleLocalProcessSpawner):
    data_dir = Unicode(config=True, help="Where development homes and team folders live.")
    environments_dir = Unicode(config=True, help="Folder that holds the Pixi environments.")

    def apply_launch(self, launch, settings):
        data = Path(self.data_dir)
        environment = Path(self.environments_dir) / launch.pack.environment
        command = environment / "bin" / "jupyterhub-singleuser"
        if not command.exists():
            message = f"This pack isn't installed on this computer. Run: pixi install -e {launch.pack.environment}"
            error = web.HTTPError(500, message)
            error.jupyterhub_message = message
            raise error

        root = data / "sessions" / launch.user_slug / (launch.job or launch.team_slug)
        root.mkdir(parents=True, exist_ok=True)
        if launch.job:
            _forget_old(data / "job-homes", root.parent)
        # A job always starts with an empty home, so nothing is left over from another run.
        homes = data / "job-homes" / launch.job if launch.job else data / "homes" / launch.user_slug
        _link(root / "home", homes)
        _link(root / "team", data / "teams" / launch.team_slug)

        starters = settings.dev.get("starter_files")
        for file in sorted((settings.path.parent / starters).glob("*")) if starters and not launch.job else ():
            if not (root / "home" / file.name).exists():
                shutil.copy(file, root / "home")

        account, releases = launch.team.jobs, {}
        if account and account.releasers and not launch.job:
            releases = {"STATSFORGE_RELEASES": str(root / "releases")}
        libraries = {}
        for name, library in launch.team.libraries.items():
            if library["kind"] == "sas":
                library = {**library, "path": str((settings.path.parent / library["path"]).resolve())}
            libraries[name] = library
        self.can_write = launch.can_write
        self.cmd = [str(environment / "bin" / "python"), "-m", "statsforge_session", str(command)]
        projects = settings.projects_for(launch.team)
        self.args = session_arguments(projects)
        if os.geteuid() == 0:  # development containers often run as root
            self.args.append("--allow-root")
        self.home_dir = str(root / "home")  # as on Kubernetes, so settings files stay out of the file list
        self.notebook_dir = str(root)
        credentials = data / "run" / "sessions" / f"{launch.user_slug}--{launch.team_slug}--{self.name}.json"
        self.environment = {
            **SESSION_ENVIRONMENT,
            "PATH": f"{environment / 'bin'}:{os.defpath}",
            "STATSFORGE_TEAM": launch.team.key,
            "STATSFORGE_TEAM_FOLDER": str(root / "team"),
            "STATSFORGE_PACK": launch.pack.name,
            **time_limits(launch),
            **session_logs(settings),
            **releases,
            "STATSFORGE_LIBRARIES": json.dumps(libraries),
            "STATSFORGE_DATA_URL": settings.data.get("url", ""),
            "STATSFORGE_PROJECTS": json.dumps(projects),
            # One package cache for all the made-up users.
            "PIXI_CACHE_DIR": str(data / "cache" / "pixi"),
            "RATTLER_AUTH_FILE": str(credentials),
        }
        if (git := settings.git_for(launch.team)) and not launch.job:
            file = credentials.with_suffix(".gitconfig")
            self.environment |= {"STATSFORGE_GIT": json.dumps(git), "GIT_CONFIG_SYSTEM": str(file)}
        # A computer behind a company proxy needs these to download packages. The gateway is always local.
        self.environment |= {name: os.environ[name] for name in PROXY_VARIABLES if os.environ.get(name)}
        local = {*os.environ.get("NO_PROXY", os.environ.get("no_proxy", "")).split(","), "127.0.0.1", "localhost"}
        self.environment["NO_PROXY"] = self.environment["no_proxy"] = ",".join(sorted(local - {""}))
