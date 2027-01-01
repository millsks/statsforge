import time

from statsforge_hub.job_store import APP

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


def session_logs(settings) -> dict[str, str]:
    """So that a session's log looks like the hub's."""
    return {"STATSFORGE_LOGS": settings.logs["format"], "STATSFORGE_ENVIRONMENT": settings.hub["environment"]}


def time_limits(launch) -> dict[str, str]:
    """Tells the session when to stop, so that it can warn people first. A job stops itself when it has ended."""
    if launch.job:
        return {"STATSFORGE_JOB": launch.job} | ({"STATSFORGE_APP": "1"} if launch.kind == APP else {})
    team = launch.team
    limits = {"STATSFORGE_IDLE_HOURS": str(team.idle_hours)}
    if team.max_hours:
        limits["STATSFORGE_STOP_AT"] = str(int(time.time() + team.max_hours * 3600))
    return limits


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
