"""Runs when JupyterLab starts: signs Pixi in to the package gateway, and stops the session when it goes unused."""

from .sources import write_credentials


def _jupyter_server_extension_points():
    return [{"module": "statsforge_sas.server"}]


def _load_jupyter_server_extension(server):
    from .idle import watch  # it needs Jupyter Server, which people's own projects may not have

    watch(server)
    try:
        write_credentials()
    except OSError as error:
        server.log.warning("Projects can't use the package gateway: %s", error)
