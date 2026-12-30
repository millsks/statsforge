import os
import time
from pathlib import Path

from statsforge_hub import certificates

# Packs decide what is installed, so JupyterLab doesn't add extensions or contact outside sites for updates and news.
# Settings for packages that come with the packs.
SESSION_ENVIRONMENT = {
    "SPARK_LOCAL_IP": "127.0.0.1",  # or Spark's own web page is open to the network, without a password
    "PANEL_INLINE": "true",  # Panel otherwise fetches its browser code from the internet
    "DO_NOT_TRACK": "1",  # dbt otherwise reports its use to its maker
}
_ARGUMENTS = (
    "--LabApp.extension_manager=readonly",
    "--LabApp.check_for_updates_class=jupyterlab.handlers.announcements.NeverCheckForUpdate",
    "--LabApp.news_url=None",
)


def session_arguments(projects: dict | None) -> list[str]:
    """Arguments for JupyterLab. Without projects, the pack's own Python is the only kernel offered."""
    return [*_ARGUMENTS, *(() if projects else ("--KernelSpecManager.allowed_kernelspecs=python3",))]


def time_limits(team) -> dict[str, str]:
    """Tells the session when to stop, so that it can warn people first."""
    limits = {"STATSFORGE_IDLE_HOURS": str(team.idle_hours)}
    if team.max_hours:
        limits["STATSFORGE_STOP_AT"] = str(int(time.time() + team.max_hours * 3600))
    return limits


class HasCertificate:
    """Gives each session a new certificate, in its environment beside its token.

    JupyterHub would keep them in files, and on Kubernetes in a Secret for each session. The hub would then need the
    right to create and delete Secrets.
    """

    _certificate = ""

    def session_hosts(self) -> list[str]:
        """Where the proxy and the hub find this session."""
        return list(certificates.HERE)

    async def create_certs(self):
        folder = Path(os.environ[certificates.FOLDER])
        self._certificate = certificates.for_session(folder, f"session {self._log_name}", self.session_hosts())
        return {}

    async def move_certs(self, paths):
        return paths

    def get_env(self):
        environment = super().get_env()
        if self._certificate:
            environment["STATSFORGE_SESSION_CERTIFICATE"] = self._certificate
        return environment


class RemembersAccess:
    """Keeps what a session was given, so the hub can tell when it is more than its owner should have.

    JupyterHub saves a spawner's state, so this survives a restart of the hub.
    """

    can_write = None

    def get_state(self):
        state = super().get_state()
        if self.can_write is not None:
            state["can_write"] = self.can_write
        return state

    def load_state(self, state):
        super().load_state(state)
        self.can_write = state.get("can_write")

    def clear_state(self):
        super().clear_state()
        self.can_write = None
