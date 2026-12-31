"""Start the made-up sign-in and Git server inside the application's pod. cluster.py puts both next to this."""

import asyncio
from pathlib import Path

import devgit
import devidp

GIT = "/app/.pixi/envs/data-science/bin/git"


async def main():
    devidp.serve("http://127.0.0.1:8090", "https://127.0.0.1:8000/hub/oauth_callback", Path("/run/idp/users.json"))
    back = "https://127.0.0.1:8000/hub/git/callback"
    devgit.serve("http://127.0.0.1:8091", Path("/run/idp/git"), back, ["ana", "ben", "cam", "fay"], GIT)
    await asyncio.Event().wait()


asyncio.run(main())
