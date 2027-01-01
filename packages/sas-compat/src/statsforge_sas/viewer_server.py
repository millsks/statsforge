"""The addresses that the data viewer in JupyterLab asks."""

import asyncio
import json
import os
import sys
import time
from contextlib import suppress

from jupyter_server.base.handlers import APIHandler
from jupyter_server.utils import url_path_join
from tornado import web

from . import saved_tasks
from .catalog import WRITTEN, find, write
from .database import DataError
from .jobs import JobError
from .tasks import forms

KINDS = {"sas": "SAS files", "postgres": "Database", "s3": "Object storage"}
MOST_SECONDS = 120
TASK_SECONDS = 300  # a task reads every row, and not only the first ones
INDEX_SECONDS = 300
MOST_FOUND = 100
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

    async def _ask(self, request: dict, seconds: float = MOST_SECONDS) -> dict:
        pipe = asyncio.subprocess.PIPE
        async with self.turns:
            if getattr(self, "gone", False):
                return {}
            self.process = await asyncio.create_subprocess_exec(
                *(sys.executable, "-m", "statsforge_sas.viewer"), stdin=pipe, stdout=pipe, stderr=pipe
            )
            try:
                answer, problem = await asyncio.wait_for(
                    self.process.communicate(json.dumps(request).encode()), seconds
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
            if self.process.returncode == -9:  # how a container ends a program that takes too much
                raise web.HTTPError(
                    413, "That needed more memory than your session has. Add a filter, or work from disk in a notebook."
                ) from None
            self.log.error("The data viewer failed: %s", problem.decode(errors="replace")[-2000:])
            raise web.HTTPError(500, "This table can't be shown. The session's log says why.") from None

    async def _answer(self, request: dict, **options):
        answer = await self._ask(request, **options)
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


class TasksHandler(DataHandler):
    """The forms that write Python, and their results."""

    @web.authenticated
    async def get(self):
        self.finish({"tasks": forms()})

    @web.authenticated
    async def post(self):
        asked = self.get_json_body() or {}
        named = ("library", "table", "task")
        if not isinstance(asked, dict) or not all(isinstance(asked.get(one), str) for one in named):
            raise web.HTTPError(400, "Say which library, table and task.")
        choices, where, joins = asked.get("choices") or {}, asked.get("where") or [], asked.get("joins") or []
        if not isinstance(choices, dict) or not isinstance(where, list) or not isinstance(joins, list):
            raise web.HTTPError(400, "The choices can't be read.")
        request = {one: asked[one] for one in named} | {"choices": choices, "where": where, "joins": joins}
        await self._answer(request, seconds=TASK_SECONDS)


class ColumnsHandler(DataHandler):
    """The columns of another table, for joining it."""

    @web.authenticated
    async def get(self):
        named = {one: self.get_query_argument(one) for one in ("library", "table")}
        await self._answer(named | {"columns": True})


class SavedTasksHandler(APIHandler):
    """Tasks that someone kept for later. They are files, which may be on a shared drive, so a thread reads them."""

    @web.authenticated
    async def get(self):
        found = await asyncio.to_thread(saved_tasks.saved)
        self.finish(found | {"share": saved_tasks.can_share()})

    @web.authenticated
    async def post(self):
        given = self.get_json_body() or {}
        if not isinstance(given, dict) or not isinstance(given.get("name"), str):
            raise web.HTTPError(400, "Give the task a name.")
        name, shared = given["name"], given.get("shared") is True
        try:
            if given.get("remove") is True:
                await asyncio.to_thread(saved_tasks.remove, name, shared)
            else:
                await asyncio.to_thread(saved_tasks.save, name, shared, given, given.get("replace") is True)
        except DataError as error:
            self.set_status(409 if isinstance(error, saved_tasks.Taken) else 400)
            self.finish({"message": str(error)})
            return
        self.finish({})


class Index:
    """What the catalog knows, kept for a few minutes so that a search answers at once."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.found, self.until, self.turn = clock, None, 0.0, asyncio.Lock()

    async def get(self, ask, again: bool = False) -> dict:
        async with self.turn:
            if again or self.found is None or self.clock() > self.until:
                answer = await ask({"index": True})
                if "tables" not in answer:
                    return answer
                self.found = answer
                # The rest of a long list comes with the next search.
                self.until = self.clock() + (INDEX_SECONDS if answer["complete"] else 0)
            return self.found

    def forget(self):
        self.found = None


class SearchHandler(DataHandler):
    def initialize(self, turns, index):
        super().initialize(turns)
        self.index = index

    @web.authenticated
    async def get(self):
        found = await self.index.get(self._ask, again=self.get_query_argument("again", "") == "1")
        if getattr(self, "gone", False):
            return
        if "tables" not in found:
            self.set_status(400)
            self.finish(found)
            return
        matches = find(found["tables"], self.get_query_argument("words", ""))
        shown = [{**one, "columns": len(one["columns"])} for one in matches[:MOST_FOUND]]
        self.finish(
            {"tables": shown, "more": len(matches) - len(shown), "complete": found["complete"], "notes": found["notes"]}
        )


class AboutHandler(SearchHandler):
    """What is known about one table, and a way to describe it."""

    @web.authenticated
    async def get(self):
        found = await self.index.get(self._ask)
        if getattr(self, "gone", False):
            return
        wanted = self.get_query_argument("library"), self.get_query_argument("table").lower()
        about = next((one for one in found.get("tables", []) if (one["library"], one["table"].lower()) == wanted), {})
        self.finish({"about": about, "sensitivity": found.get("sensitivity", [])})

    @web.authenticated
    async def post(self):
        given = self.get_json_body() or {}
        entry = {name: str(given[name]) for name in ("library", "table", *WRITTEN) if name in given}
        try:
            await asyncio.to_thread(write, [entry])
        except JobError as error:
            self.set_status(400)
            self.finish({"message": str(error)})
            return
        self.index.forget()
        self.finish({})


def add_viewer(server):
    base, turns = server.web_app.settings["base_url"], {"turns": asyncio.Semaphore(AT_ONCE)}
    index = turns | {"index": Index()}
    server.web_app.add_handlers(
        ".*$",
        [
            (url_path_join(base, "statsforge", "libraries"), LibrariesHandler),
            (url_path_join(base, "statsforge", "tables"), TablesHandler, turns),
            (url_path_join(base, "statsforge", "rows"), RowsHandler, turns),
            (url_path_join(base, "statsforge", "tasks"), TasksHandler, turns),
            (url_path_join(base, "statsforge", "columns"), ColumnsHandler, turns),
            (url_path_join(base, "statsforge", "saved-tasks"), SavedTasksHandler),
            (url_path_join(base, "statsforge", "search"), SearchHandler, index),
            (url_path_join(base, "statsforge", "about"), AboutHandler, index),
        ],
    )
