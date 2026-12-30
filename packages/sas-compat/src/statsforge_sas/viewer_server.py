"""The addresses that the data viewer in JupyterLab asks."""

import asyncio
import json
import os
import sys
from contextlib import suppress

from jupyter_server.base.handlers import APIHandler
from jupyter_server.utils import url_path_join
from tornado import web

KINDS = {"sas": "SAS files", "postgres": "Database", "s3": "Object storage"}
MOST_SECONDS = 120
AT_ONCE = 3  # each takes memory from the same session


def libraries() -> list[dict]:
    configured = json.loads(os.environ.get("STATSFORGE_LIBRARIES", "{}"))
    return [{"name": name, "kind": KINDS.get(configured[name]["kind"], "")} for name in sorted(configured)]


class LibrariesHandler(APIHandler):
    @web.authenticated
    def get(self):
        self.finish({"libraries": libraries()})


class DataHandler(APIHandler):
    """Answers in a process of its own, which ends when the browser stops waiting."""

    process = None

    def initialize(self, turns):
        self.turns = turns

    def on_connection_close(self):
        self.gone = True
        self._stop()

    def _stop(self):
        if self.process is not None and self.process.returncode is None:
            with suppress(ProcessLookupError):
                self.process.kill()

    async def _ask(self, request: dict) -> dict:
        pipe = asyncio.subprocess.PIPE
        async with self.turns:
            if getattr(self, "gone", False):
                return {}
            self.process = await asyncio.create_subprocess_exec(
                *(sys.executable, "-m", "statsforge_sas.viewer"), stdin=pipe, stdout=pipe, stderr=pipe
            )
            try:
                answer, problem = await asyncio.wait_for(
                    self.process.communicate(json.dumps(request).encode()), MOST_SECONDS
                )
            except TimeoutError:
                raise web.HTTPError(
                    408, "That took too long and was stopped. Add a filter, or read it in a notebook."
                ) from None
            finally:
                self._stop()
        if getattr(self, "gone", False):
            return {}
        try:
            return json.loads(answer)
        except ValueError:
            self.log.error("The data viewer failed: %s", problem.decode(errors="replace")[-2000:])
            raise web.HTTPError(500, "This table can't be shown. The session's log says why.") from None

    async def _answer(self, request: dict):
        answer = await self._ask(request)
        if "message" in answer:
            self.set_status(400)
        if not getattr(self, "gone", False):
            self.finish(answer)


class TablesHandler(DataHandler):
    @web.authenticated
    async def get(self):
        await self._answer({"library": self.get_query_argument("library")})


class RowsHandler(DataHandler):
    @web.authenticated
    async def post(self):
        asked = self.get_json_body() or {}
        if not isinstance(asked, dict) or not all(isinstance(asked.get(one), str) for one in ("library", "table")):
            raise web.HTTPError(400, "Say which library and table.")
        limit = asked.get("limit", 500)
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise web.HTTPError(400, "The limit has to be a whole number.")
        request = {
            "library": asked["library"],
            "table": asked["table"],
            "where": asked.get("where") or [],
            "limit": limit,
        }
        await self._answer(request)


def add_viewer(server):
    base, turns = server.web_app.settings["base_url"], {"turns": asyncio.Semaphore(AT_ONCE)}
    server.web_app.add_handlers(
        ".*$",
        [
            (url_path_join(base, "statsforge", "libraries"), LibrariesHandler),
            (url_path_join(base, "statsforge", "tables"), TablesHandler, turns),
            (url_path_join(base, "statsforge", "rows"), RowsHandler, turns),
        ],
    )
