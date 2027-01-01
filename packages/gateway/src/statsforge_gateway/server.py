"""The data gateway: the only part of Statsforge that can sign in to team databases and object storage."""

import asyncio
import json
import logging
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor

from psycopg.conninfo import make_conninfo
from statsforge_hub import audit, logs
from statsforge_hub.certificates import CertificateError
from statsforge_hub.live_settings import LiveSettings
from statsforge_hub.secretfiles import SecretError, SecretFiles
from statsforge_hub.settings import GATEWAY_PORT, storage_folder
from tornado import web
from tornado.httpclient import HTTPClientError

from .access import AccessDenied, HubClient, Turns, answers_readers, find_target, is_run, listen, record
from .database import NEW_NAME, Database
from .history import History, asked, moment
from .objects import ObjectStorage
from .repeats import Copies, Repeats, rules_for
from .rules import RequestError, View

log = logging.getLogger("statsforge.gateway")
CHUNK = 1 << 20


class Handler(web.RequestHandler):
    def initialize(self, settings, hub, stores, max_bytes, turns, history=None, repeats=None):
        self.turns = turns
        self.statsforge, self.hub, self.stores, self.max_bytes = settings.current, hub, stores, max_bytes
        self.repeats = repeats
        self.history, self.program = history, self.request.headers.get("X-Statsforge-Program", "")

    caller = None

    async def prepare(self):
        audit.begin(self.request.headers.get("traceparent"))

    def check_xsrf_cookie(self):
        pass  # requests are authenticated by a header, never by a cookie

    async def allow(self, library, write=False):
        header = self.request.headers.get("Authorization", "")
        if not header.startswith("token "):
            raise AccessDenied(401, "Sign in through a Statsforge session.")
        caller = self.caller = await self.hub.caller(header.removeprefix("token "))
        target = find_target(self.statsforge, caller, library)
        if write and not target.can_write:
            only = "A live app or a form can only read data."
            why = only if answers_readers(caller) else "You can read this library but not change it."
            raise AccessDenied(403, why)
        return caller, self.stores[target.kind], target.place

    def audit(self, event, **about):
        record(event, self.caller, self.request, target=".".join(self.path_args), **about)

    async def repeat_of(self, caller):
        return await self.repeats.of(caller) if self.repeats else None

    async def run(self, function, *arguments):
        async with self.turns.of(self.caller):
            return await asyncio.get_running_loop().run_in_executor(None, function, *arguments)

    def write_error(self, status_code, **kwargs):
        error = kwargs.get("exc_info", (None, None))[1]
        known = isinstance(error, (AccessDenied, RequestError))
        self.set_status(error.status if known else status_code)
        message = str(error) if known else "The data gateway had a problem."
        self.finish({"message": message})
        self.audit_problem(error, self.get_status(), message)

    def audit_problem(self, error, status: int, message: str):
        """What was refused, and what went wrong here. A mistake in a request is neither."""
        # A library of another team is "not there" for this one, and someone who tries should be seen.
        refused = status in (401, 403) or (status == 404 and isinstance(error, AccessDenied))
        if refused or status >= 500:
            event = {"POST": "data.read", "PUT": "data.write"}.get(self.request.method, "data.look")
            result = audit.REFUSED if refused else audit.FAILED
            self.audit(event, result=result, reason=message, status=status)

    def log_exception(self, kind, value, trace):
        if not isinstance(value, (AccessDenied, RequestError)):
            super().log_exception(kind, value, trace)


class Tables(Handler):
    async def get(self, library):
        caller, store, place = await self.allow(library)
        tables, repeat = await self.run(store.tables, caller, place), await self.repeat_of(caller)
        self.finish({"tables": sorted({*tables, *(repeat.tables(library) if repeat else ())})})


class Catalog(Handler):
    """All tables of a library with their columns, and what the team wrote about them."""

    async def get(self, library):
        caller, store, place = await self.allow(library)
        found, complete = await self.run(store.catalog, caller, place)
        written = {}
        for one in await self.hub.descriptions(caller.team, library):
            written[one["table"], one["column"]] = {name: one[name] for name in ("description", "owner", "sensitivity")}
        tables = []
        for one in found:
            name = one["table"].lower()
            columns = [
                # Only for columns that they see, so a description never says that there are others.
                {"name": column, "type": kind, "label": label} | written.get((name, column.lower()), {})
                for column, kind, label in one["columns"]
            ]
            about = {"table": one["table"], "label": one["label"], "limits": one["limits"], "columns": columns}
            tables.append(about | written.get((name, ""), {}))
        self.finish({"tables": tables, "complete": complete})


@web.stream_request_body
class Table(Handler):
    """GET describes a table, POST reads it and PUT saves it."""

    async def prepare(self):
        await super().prepare()
        self.body, self.received = None, 0
        if self.request.method == "PUT":
            # Check access before accepting any data.
            self.request.connection.set_max_body_size(self.max_bytes)
            library = self.path_args[0]
            self.access = await self.allow(library, write=True)
        self.body = tempfile.SpooledTemporaryFile(max_size=32 << 20)  # noqa: SIM115

    async def data_received(self, chunk):
        self.received += len(chunk)
        if self.received > (self.max_bytes if self.request.method == "PUT" else CHUNK):
            raise RequestError(413, "That is too much data for one request.")
        self.body.write(chunk)

    def on_finish(self):
        if self.body:
            self.body.close()

    async def get(self, library, table):
        caller, store, place = await self.allow(library)
        repeat = await self.repeat_of(caller)
        if repeat and repeat.has(library, table):
            seen = await self.run(repeat.describe_saved, caller, library, table)
        else:
            seen = await self.run(store.describe, caller, place, table)
        columns = [{"name": name, "type": kind, "label": label} for name, kind, label in seen.columns]
        self.finish({"columns": columns, "limits": seen.limits})

    async def post(self, library, table):
        caller, store, place = await self.allow(library)
        began = moment()
        self.body.seek(0)
        try:
            request = json.loads(self.body.read() or b"{}")
        except ValueError:
            raise RequestError(400, "The request isn't valid JSON.") from None
        with tempfile.SpooledTemporaryFile(max_size=32 << 20) as sink:
            rows, seen, fingerprint, more = await self.read(caller, store, place, library, table, request, sink)
            event = "data.totals" if "by" in request or "stats" in request else "data.read"
            self.audit(event, rows=rows, rules=seen.rules)
            if self.history and not answers_readers(caller):  # these make no results that someone could trace
                about = asked(request) | {"rows": rows, "fingerprint": fingerprint, "limited": bool(seen.rules)} | more
                self.history.add(caller, self.program, kind="read", at=began, library=library, table=table, **about)
            self.set_header("Content-Type", "application/vnd.apache.arrow.stream")
            self.set_header("X-Statsforge-Limits", ",".join(seen.limits))
            self.set_header("X-Statsforge-Rows", str(rows))  # so that a session can tell whether they fit
            sink.seek(0)
            while chunk := sink.read(CHUNK):
                self.write(chunk)
                await self.flush()

    async def read(self, caller, store, place, library, table, request, sink):
        """From the table, or for a repeated run from what it saved itself or from a copy."""
        repeat, rules = await self.repeat_of(caller), rules_for(self.statsforge.rules, caller, place, table)
        if repeat and isinstance(request, dict) and repeat.has(library, table):
            return *await self.run(repeat.read_saved, caller, library, table, request, sink, self.max_bytes), {}
        if repeat and isinstance(request, dict) and repeat.inputs == "then":
            read = repeat.copy_of(library, table, request, rules)
            if not self.repeats.copies:
                raise RequestError(409, "Nobody has set a place for copies any more.")
            await self.run(self.repeats.copies.load, caller.team, read["copy"], sink)
            return read["rows"], View(None, []), read["fingerprint"], {"copy": read["copy"], "rules": rules}
        rows, seen, fingerprint = await self.run(store.read, caller, place, table, request, sink, self.max_bytes)
        team, more = self.statsforge.team(caller.team), {}
        if not repeat and is_run(caller) and team.keep_inputs_days and self.repeats:
            more = {"copy": await self.run(self.repeats.copies.save, caller.team, sink), "rules": rules}
        return rows, seen, fingerprint, more

    async def put(self, library, table):
        caller, store, place = self.access
        mode = self.get_query_argument("mode", "create")
        if mode not in ("create", "append", "replace"):
            raise RequestError(400, "mode must be create, append or replace.")
        self.body.seek(0)
        repeat = await self.repeat_of(caller)
        if repeat:
            kind = self.statsforge.team(caller.team).libraries[library]["kind"]
            rows, fingerprint = await self.run(repeat.save, caller, kind, library, table, mode, self.body)
        else:
            rows, fingerprint = await self.run(store.write, caller, place, table, mode, self.body)
        self.audit("data.compare" if repeat else "data.write", mode=mode, rows=rows)
        if self.history:
            about = {"library": library, "table": table, "rows": rows, "fingerprint": fingerprint}
            about["asked"] = {"mode": mode}
            await self.history.add_and_wait(caller, self.program, kind="save", at=moment(), **about)
        self.finish({"rows": rows})


class Health(web.RequestHandler):
    def get(self):
        self.finish({"ok": True})


def make_app(
    settings, hub, stores, max_bytes=2 << 30, history=None, repeats=None, reads_per_person=4
) -> web.Application:
    context = {"settings": settings, "hub": hub, "stores": stores, "max_bytes": max_bytes, "history": history}
    context |= {"repeats": repeats, "turns": Turns(reads_per_person)}
    return web.Application(
        [
            ("/health", Health),
            (r"/v1/libraries/([^/]+)/catalog", Catalog, context),
            (r"/v1/libraries/([^/]+)/tables", Tables, context),
            (r"/v1/libraries/([^/]+)/tables/([^/]+)", Table, context),
        ]
    )


def addresses(options: dict, secrets: SecretFiles):
    """Functions that add the current password to the read and write addresses."""

    def with_password(url: str, name: str):
        if not url:
            return None
        secrets.get(name)  # stop now if it's missing, not when someone needs data
        return lambda: make_conninfo(url, password=secrets.get(name))

    if not options["database_read_url"]:
        raise SecretError("Set data.database_read_url in the settings file.")
    return (
        with_password(options["database_read_url"], "database-read-password"),
        with_password(options["database_write_url"], "database-write-password"),
    )


async def serve():
    settings = LiveSettings(os.environ["STATSFORGE_SETTINGS"])
    logs.setup(settings, "data-gateway")
    secrets = SecretFiles.from_environment()
    options = settings.data
    # A thread waits for each answer. Python's own number depends on the processors, and can be less than the
    # connections. The others are for object storage and copies.
    threads = ThreadPoolExecutor(options["max_connections"] + 32)
    asyncio.get_running_loop().set_default_executor(threads)
    database = Database(
        *addresses(options, secrets),
        max_connections=options["max_connections"],
        statement_seconds=options.get("statement_seconds", 300),
        rules=settings.rules,
    )
    stores = {"postgres": database}
    if settings.object_storage:
        names = ("object-storage-access-key", "object-storage-secret-key")
        stores["s3"] = ObjectStorage(
            settings.object_storage,
            key=lambda: tuple(secrets.get(name) for name in names),
            new_name=NEW_NAME,
            seconds=options.get("statement_seconds", 300),
        )
        for name in names:
            secrets.get(name)  # stop now if it's missing, not when someone needs data
    hub = HubClient.from_environment(settings, secrets.get("gateway-token"))
    copies = Copies(options["copies"], stores.get("s3")) if options.get("copies") else None
    repeats = Repeats(hub, copies, NEW_NAME)
    history = History(hub)
    history.start()
    most = options.get("max_transfer_mb", 2048) << 20
    app = make_app(settings, hub, stores, most, history, repeats, options["reads_per_person"])
    audit.start(settings, "data-gateway")
    listen(app, settings, options, GATEWAY_PORT)
    tidying = asyncio.ensure_future(repeats.delete_old_copies())

    async def check():
        run = asyncio.get_running_loop().run_in_executor
        try:
            await run(None, database.check_rules)
        except RequestError as error:
            log.error("The data rules couldn't be checked: %s", error)
        if "s3" in stores:
            await run(None, stores["s3"].check, [storage_folder(library) for library in settings.libraries("s3")])

    async def measure():
        """Say once a day how large each team's tables are. The first time is soon, in case that never comes."""
        pause = 60
        while True:
            await asyncio.sleep(pause)
            schemas = sorted({library["schema"] for library in settings.libraries("postgres")})
            try:
                sizes = await asyncio.get_running_loop().run_in_executor(None, database.sizes, schemas)
                await hub.sizes(dict.fromkeys(schemas, 0) | sizes)
                pause = 24 * 3600
            except (RequestError, HTTPClientError, OSError) as error:
                log.warning("The size of the tables isn't known: %s", error)
                pause = 300

    measuring = asyncio.ensure_future(measure())
    checks = set()

    def settings_changed(old, new):
        database.use_rules(new.rules)
        checks.add(task := asyncio.ensure_future(check()))
        task.add_done_callback(checks.discard)

    settings.follow(settings_changed)
    settings.watch()
    try:
        await check()
        await asyncio.Event().wait()
    finally:
        tidying.cancel()
        measuring.cancel()
        await history.stop()
        repeats.close()
        database.close()


def main():
    try:
        asyncio.run(serve())
    except (audit.AuditError, CertificateError, SecretError) as error:
        logs.stop(str(error))


if __name__ == "__main__":
    main()
