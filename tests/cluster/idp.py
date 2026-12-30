"""Start the made-up sign-in inside the application's pod. cluster.py puts this next to devidp.py."""

import asyncio
from pathlib import Path

import devidp


async def main():
    devidp.serve("http://127.0.0.1:8090", "https://127.0.0.1:8000/hub/oauth_callback", Path("/run/idp/users.json"))
    await asyncio.Event().wait()


asyncio.run(main())
