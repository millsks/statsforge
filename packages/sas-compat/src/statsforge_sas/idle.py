"""Stop a session that nobody is using, after warning the person.

Kernels and terminals say whether something is running, and JupyterLab says whether someone is typing or clicking.
A browser tab that was left open doesn't count, although it keeps asking the server for things.
"""

import os
import time

import psutil
from jupyter_server.base.handlers import APIHandler
from jupyter_server.utils import url_path_join
from tornado import web
from tornado.ioloop import PeriodicCallback

WARNING = 10 * 60  # seconds before the end
SHELLS = {"sh", "bash", "dash", "zsh", "fish", "ksh", "csh", "tcsh", "pixi"}


class TimeLeft:
    def __init__(self, idle_seconds: float, stop_at: float = 0, clock=time.time):
        self.idle_seconds, self.stop_at, self.clock = idle_seconds, stop_at, clock
        self.last_use = clock()
        self.warning = min(WARNING, idle_seconds / 4) if idle_seconds else WARNING

    def use(self, when: float | None = None):
        self.last_use = max(self.last_use, when or self.clock())

    def left(self) -> tuple[float | None, str]:
        """Seconds until the session stops, and why. None means it has no limit."""
        now, ends = self.clock(), []
        if self.idle_seconds:
            ends.append((self.last_use + self.idle_seconds - now, "idle"))
        if self.stop_at:
            ends.append((self.stop_at - now, "limit"))
        return min(ends, default=(None, ""))


def look(server, limits: TimeLeft):
    """Count anything that is running, or has run since the last look."""
    kernels = server.kernel_manager
    for name in kernels.list_kernel_ids():
        kernel = kernels.get_kernel(name)
        if getattr(kernel, "execution_state", "") == "busy":
            limits.use()
        elif when := getattr(kernel, "last_activity", None):
            limits.use(when.timestamp())
    terminals = server.web_app.settings.get("terminal_manager")
    for terminal in list(getattr(terminals, "terminals", {}).values()):
        if _runs_something(terminal.ptyproc.pid):
            limits.use()


def _runs_something(shell: int) -> bool:
    """Whether a terminal has a program running. A shell inside a shell, such as `pixi shell`, only waits."""
    try:
        return any(child.name() not in SHELLS for child in psutil.Process(shell).children(recursive=True))
    except psutil.Error:
        return False


class TimeLeftHandler(APIHandler):
    def initialize(self, server, limits):
        self.server, self.limits = server, limits

    @web.authenticated
    def get(self):
        look(self.server, self.limits)
        seconds, reason = self.limits.left()
        warn = seconds is not None and seconds <= self.limits.warning
        # Ask again in time for the warning, and more often once it is showing.
        again = 60 if seconds is None else seconds / 3 if warn else seconds - self.limits.warning
        self.finish({"seconds": seconds, "reason": reason, "warn": warn, "again": max(1, min(60, again))})

    @web.authenticated
    def post(self):
        self.limits.use()
        self.get()


def watch(server):
    idle = float(os.environ.get("STATSFORGE_IDLE_HOURS") or 0) * 3600
    limits = TimeLeft(idle, float(os.environ.get("STATSFORGE_STOP_AT") or 0))
    address = url_path_join(server.web_app.settings["base_url"], "statsforge", "time-left")
    server.web_app.add_handlers(".*$", [(address, TimeLeftHandler, {"server": server, "limits": limits})])

    def saved(**_):
        # JupyterLab saves what people type every two minutes. Saves during the warning are its own.
        seconds, _ = limits.left()
        if seconds is not None and seconds > limits.warning:
            limits.use()

    server.contents_manager.register_post_save_hook(saved)

    def check():
        look(server, limits)
        seconds, reason = limits.left()
        if seconds is not None and seconds <= 0:
            server.log.warning("Stopping: %s", "nobody is using this session" if reason == "idle" else "time is up")
            timer.stop()
            server.stop()

    timer = PeriodicCallback(check, max(1, min(30, idle / 20 if idle else 30)) * 1000)
    timer.start()
