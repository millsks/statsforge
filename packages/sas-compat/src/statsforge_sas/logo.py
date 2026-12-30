"""Shows Statsforge instead of Jupyter in a Statsforge session. JupyterLab's About window still credits Jupyter.

This package can also be installed in someone's own JupyterLab, which it leaves alone.
"""

import os
from pathlib import Path

REPLACED = (
    "@jupyterlab/application-extension:logo",
    # It asks each new person about Jupyter's news, even when news is off.
    "@jupyterlab/apputils-extension:announcements",
)


def in_session() -> bool:
    return "STATSFORGE_IDLE_HOURS" in os.environ  # every spawner sets it


def use_icons(server):
    """Look here first for the browser tab's icon. This has to happen before the server starts."""
    server.extra_static_paths = [str(Path(__file__).parent / "static"), *server.extra_static_paths]


def use_logo(server):
    def install():
        settings = server.web_app.settings
        before = settings.get("page_config_hook")

        def hook(handler, page):
            page = before(handler, page) if before else page
            page["statsforge"] = True
            page["disabledExtensions"] = [*dict.fromkeys([*page.get("disabledExtensions", []), *REPLACED])]
            return page

        settings["page_config_hook"] = hook

    # JupyterHub sets its own hook after this, so wait until the server runs and then add to it.
    server.io_loop.add_callback(install)
