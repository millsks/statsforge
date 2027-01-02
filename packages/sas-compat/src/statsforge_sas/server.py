"""Runs when JupyterLab starts: signs Pixi in to the package gateway, stops the session when it goes unused, and
answers the data viewer. In a session for a scheduled job or a live app, it runs that instead."""

import os

from . import logo
from .sources import write_credentials


def _jupyter_server_extension_points():
    return [{"module": "statsforge_sas.server"}]


def _link_jupyter_server_extension(server):
    if logo.in_session():
        logo.use_icons(server)


def _load_jupyter_server_extension(server):
    from . import ending, usage  # it needs Jupyter Server, which people's own projects may not have

    ending.make_sure()
    usage.watch()
    if os.environ.get("STATSFORGE_JOB"):
        try:
            write_credentials()
        finally:
            from .job_runner import start

            door = None
            if os.environ.get("STATSFORGE_APP"):
                from .app_front import add_door

                door = add_door(server)
            start(server, door)
        return
    from .idle import watch  # it needs Jupyter Server, which people's own projects may not have

    watch(server)
    from . import git, releases

    git.start(server)
    releases.start(server)
    from .viewer_server import add_viewer

    add_viewer(server)
    from .course.service import add_course

    add_course(server)
    if logo.in_session():
        logo.use_logo(server)
    try:
        write_credentials()
    except OSError as error:
        server.log.warning("Projects can't use the package gateway: %s", error)
