"""The data gateway: the only part of Statsforge that can sign in to team databases and object storage."""

import asyncio
import json
import logging
import os
import tempfile

from psycopg.conninfo import make_conninfo
from statsforge_hub.certificates import CertificateError
from statsforge_hub.secretfiles import SecretError, SecretFiles
from statsforge_hub.settings import GATEWAY_PORT, load_settings, storage_folder
from tornado import web

from .access import AccessDenied, HubClient, find_target, listen
from .database import NEW_NAME, Database
from .history import History, asked, moment
from .objects import ObjectStorage
from .rules import RequestError

log = logging.getLogger("statsforge.gateway")
CHUNK = 1 << 20


class Handler(web.RequestHandler):
    def initialize(self, settings, hub, stores, max_bytes, history=None):
        self.statsforge, self.hub, self.stores, self.max_bytes = settings, hub, stores, max_bytes
        self.history, self.program = history, self.request.headers.get("X-Statsforge-Program", "")

    def check_xsrf_cookie(self):
        pass  # requests are authenticated by a header, never by a cookie

    async def allow(self, library, write=False):
        header = self.request.headers.get("Authorization", "")
        if not header.startswith("token "):
            raise AccessDenied(401, "Sign in through a Statsforge session.")
        caller = await self.hub.caller(header.removeprefix("token "))
        target = find_target(self.statsforge, caller, library)
        if write and not target.can_write:
            self.audit(caller, "write-refused", library=library)
            raise AccessDenied(403, "You can read this library but not change it.")
        return caller, self.stores[target.kind], target.place

    def audit(self, caller, event, **details):
        log.info("audit %s", json.dumps({"event": event, "user": caller.username, "team": caller.team, **details}))

    async def run(self, function, *arguments):
        return await asyncio.get_running_loop().run_in_executor(None, function, *arguments)

    def write_error(self, status_code, **kwargs):
        error = kwargs.get("exc_info", (None, None))[1]
        known = isinstance(error, (AccessDenied, RequestError))
        self.set_status(error.status if known else status_code)
        self.finish({"message": str(error) if known else "The data gateway had a problem."})

    def log_exception(self, kind, value, trace):
        if not isinstance(value, (AccessDenied, RequestError)):
            super().log_exception(kind, value, trace)


class Tables(Handler):
    async def get(self, library):
        caller, store, place = await self.allow(library)
        self.finish({"tables": await self.run(store.tables, caller, place)})


@web.stream_request_body
class Table(Handler):
    """GET describes a table, POST reads it and PUT saves it."""

    async def prepare(self):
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
            rows, seen, fingerprint = await self.run(store.read, caller, place, table, request, sink, self.max_bytes)
            event = "totals" if "by" in request or "stats" in request else "read"
            self.audit(caller, event, library=library, table=table, rows=rows, rules=seen.rules)
            if self.history:
                about = asked(request) | {"rows": rows, "fingerprint": fingerprint, "limited": bool(seen.rules)}
                self.history.add(caller, self.program, kind="read", at=began, library=library, table=table, **about)
            self.set_header("Content-Type", "application/vnd.apache.arrow.stream")
            self.set_header("X-Statsforge-Limits", ",".join(seen.limits))
            sink.seek(0)
            while chunk := sink.read(CHUNK):
                self.write(chunk)
                await self.flush()

    async def put(self, library, table):
        caller, store, place = self.access
        mode = self.get_query_argument("mode", "create")
        if mode not in ("create", "append", "replace"):
            raise RequestError(400, "mode must be create, append or replace.")
        self.body.seek(0)
        try:
            rows, fingerprint = await self.run(store.write, caller, place, table, mode, self.body)
        except RequestError as error:
            if error.status == 403:
                self.audit(caller, "write-refused", library=library, table=table, mode=mode)
            raise
        self.audit(caller, "write", library=library, table=table, mode=mode, rows=rows)
        if self.history:
            about = {"library": library, "table": table, "rows": rows, "fingerprint": fingerprint}
            about["asked"] = {"mode": mode}
            await self.history.add_and_wait(caller, self.program, kind="save", at=moment(), **about)
        self.finish({"rows": rows})


class Health(web.RequestHandler):
    def get(self):
        self.finish({"ok": True})


def make_app(settings, hub, stores, max_bytes=2 << 30, history=None) -> web.Application:
    context = {"settings": settings, "hub": hub, "stores": stores, "max_bytes": max_bytes, "history": history}
    return web.Application(
        [
            ("/health", Health),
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
    settings, secrets = load_settings(os.environ["STATSFORGE_SETTINGS"]), SecretFiles.from_environment()
    options = settings.data
    database = Database(
        *addresses(options, secrets),
        max_connections=options.get("max_connections", 10),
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
    history = History(hub)
    history.start()
    app = make_app(settings, hub, stores, options.get("max_transfer_mb", 2048) << 20, history)
    listen(app, settings, options, GATEWAY_PORT)
    try:
        try:
            await asyncio.get_running_loop().run_in_executor(None, database.check_rules)
        except RequestError as error:
            log.error("The data rules couldn't be checked: %s", error)
        if "s3" in stores:
            folders = [storage_folder(library) for library in settings.libraries("s3")]
            await asyncio.get_running_loop().run_in_executor(None, stores["s3"].check, folders)
        await asyncio.Event().wait()
    finally:
        await history.stop()
        database.close()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        asyncio.run(serve())
    except (CertificateError, SecretError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
