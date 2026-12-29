import time

# Packs decide what is installed, so JupyterLab doesn't add extensions or contact outside sites for updates and news.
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
