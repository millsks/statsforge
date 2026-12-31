"""The package gateway: fetches conda and Python packages for sessions.

It holds the shared repository account, so sessions never see it. Which team may use a source is decided
here on every request. Personal tokens come with the request, and are only sent to the source they are for.
"""

import asyncio
import base64
import binascii
import html
import json
import logging
import os
import re
import zlib
from contextlib import asynccontextmanager
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

import aiohttp
from statsforge_hub import audit, logs
from statsforge_hub.certificates import CertificateError
from statsforge_hub.live_settings import LiveSettings
from statsforge_hub.secretfiles import SecretError, SecretFiles
from statsforge_hub.settings import PACKAGES_PORT, Source
from tornado import web
from yarl import URL

from . import git
from .access import RUN, AccessDenied, HubClient, is_run, listen, record
from .kept_packages import GONE, KeptPackages
from .team_packages import MOST_BYTES, PackageError, TeamPackages, repodata

log = logging.getLogger("statsforge.packages")
CHUNK = 1 << 18
MAX_INDEX = 64 << 20
JSON_INDEX = "application/vnd.pypi.simple.v1+json"
SENT = ("Accept", "If-None-Match", "If-Modified-Since", "Range", "If-Range")
RETURNED = (
    *("Content-Type", "Content-Length", "Content-Encoding", "Content-Range", "Accept-Ranges"),
    *("ETag", "Last-Modified", "Cache-Control"),
)
LINK_DETAILS = re.compile(r"data-[a-z-]+")


class SourceError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def check_path(path: str) -> str:
    """Refuse anything that could leave the source's own address."""
    for segment in path.split("/"):
        plain = unquote(segment)
        if plain in ("", ".", "..") or not re.fullmatch(r"[A-Za-z0-9._+!~=@,-]+", plain):
            raise SourceError(404, "That isn't a package address.")
    return path


def read_credentials(header: str) -> tuple[str, dict[str, str]]:
    """Pixi sends the session's token as the user name, and any personal tokens as the password."""
    try:
        scheme, _, value = header.partition(" ")
        token, _, password = base64.b64decode(value, validate=True).decode().partition(":")
        personal = json.loads(base64.urlsafe_b64decode(password)) if password else {}
    except binascii.Error, ValueError:
        raise AccessDenied(401, "Sign in through a Statsforge session.") from None
    if scheme.lower() != "basic" or not token or not isinstance(personal, dict):
        raise AccessDenied(401, "Sign in through a Statsforge session.")
    return token, personal


def authorization(source: Source, shared: SharedSecrets, personal: dict) -> str | None:
    if source.sign_in == "none":
        return None
    if source.sign_in == "shared":
        secret, username = shared.get(source.name), source.username
    else:
        saved = personal.get(source.name)
        if not isinstance(saved, dict) or not isinstance(saved.get("token"), str) or not saved["token"]:
            raise SourceError(403, f"Save your token for {source.name!r} first, with save_token({source.name!r}).")
        secret, username = saved["token"], str(saved.get("username") or "")
    if any(character in f"{username}{secret}" for character in "\r\n"):
        raise SourceError(403, "That token isn't valid.")
    if username:
        return "Basic " + base64.b64encode(f"{username}:{secret}".encode()).decode()
    return f"Bearer {secret}"


class Index:
    """Translate the file addresses in a Python index, so files are fetched through the gateway too."""

    def __init__(self, source: Source, address: str):
        self.source, self.address = source, address
        self.base = source.url.rpartition("/")[0] + "/"

    def ours(self, link: str, page: str) -> str | None:
        target, fragment = urldefrag(urljoin(page, link))
        if target.startswith(self.base):
            path = f"-/{target.removeprefix(self.base)}"
        elif any(target.startswith(prefix) for prefix in self.source.files):
            parts = urlsplit(target)
            path = f"{parts.netloc}{parts.path}"
        else:
            return None
        try:
            check_path(path.partition("/")[2])
        except SourceError:
            return None
        return f"{self.address.removesuffix('/simple')}/files/{path}" + (f"#{fragment}" if fragment else "")

    def theirs(self, path: str) -> str:
        host, _, rest = path.partition("/")
        check_path(rest)
        if host == "-":
            return self.base + rest
        for prefix in self.source.files:
            parts = urlsplit(prefix)
            target = f"{parts.scheme}://{host}/{rest}"
            if parts.netloc == host and target.startswith(prefix):
                return target
        raise SourceError(404, "That isn't a file from this source.")

    def translate(self, body: bytes, kind: str, page: str) -> bytes:
        if "json" in kind:
            data = json.loads(body)
            files = [{**file, "url": self.ours(file["url"], page)} for file in data.get("files", [])]
            return json.dumps({**data, "files": [file for file in files if file["url"]]}).encode()
        links = _Links()
        links.feed(body.decode())
        lines = ['<!DOCTYPE html><html><head><meta name="pypi:repository-version" content="1.0"></head><body>']
        for details, text in links.found:
            if address := self.ours(details.pop("href"), page):
                extra = "".join(f' {name}="{html.escape(value or "")}"' for name, value in details.items())
                lines.append(f'<a href="{html.escape(address)}"{extra}>{html.escape(text)}</a><br>')
        return "\n".join([*lines, "</body></html>"]).encode()


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found, self._open = [], None

    def handle_starttag(self, tag, attributes):
        details = dict(attributes)
        if tag == "a" and details.get("href"):
            kept = {name: value for name, value in details.items() if name == "href" or LINK_DETAILS.fullmatch(name)}
            self._open = (kept, [])

    def handle_data(self, data):
        if self._open:
            self._open[1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._open:
            self.found.append((self._open[0], "".join(self._open[1]).strip()))
            self._open = None


def follow(target: str, location: str, credential: str | None) -> tuple[str, str | None]:
    """The next address, and the credential to send there. It never goes to another server."""
    following = urljoin(target, location)
    if _origin(following) == _origin(target):
        return following, credential
    if urlsplit(following).scheme != "https":
        raise SourceError(502, "The package source sent an unsafe redirect.")
    return following, None


@asynccontextmanager
async def ask(client, source: Source, target: str, credential: str | None, headers: dict, method: str = "GET"):
    """The source's answer, and the address that it came from in the end."""
    # Asks Artifactory to send files itself, so the gateway needs no access to its cloud storage.
    headers = headers | {"Accept-Encoding": "identity", "X-JFrog-Download-Redirect-To": "None"}
    for _ in range(6):
        sent = headers | ({"Authorization": credential} if credential else {})
        # Storage services sign the exact address, so it has to be sent without being re-encoded.
        address = URL(target, encoded=True)
        async with client.request(method, address, headers=sent, allow_redirects=False) as answer:
            if answer.status not in (301, 302, 303, 307, 308) or "Location" not in answer.headers:
                yield answer, target
                return
            # Repositories often keep files in a storage service. The credential must not follow.
            target, credential = follow(target, answer.headers["Location"], credential)
    raise SourceError(502, f"The source {source.name!r} redirected too many times.")


def place_of(settings, source: Source, path: str, credential: str | None) -> tuple[str, str | None]:
    """The address of a file at its source, and the credential to send there."""
    if source.kind == "conda":
        target = f"{source.url}/{check_path(path)}"
    else:
        target = Index(source, settings.address(source)).theirs(path.removeprefix("files/"))
    return target, credential if _origin(target) == _origin(source.url) else None


def _origin(address: str) -> tuple:
    parts = urlsplit(address)
    return parts.scheme, parts.netloc


class Packages(web.RequestHandler):
    def initialize(self, settings, hub, shared, client, kept=None):
        self.statsforge, self.hub, self.shared, self.client, self.kept = settings.current, hub, shared, client, kept

    caller = None

    async def get(self, kind, name, path):
        audit.begin(self.request.headers.get("traceparent"))
        token, personal = read_credentials(self.request.headers.get("Authorization", ""))
        caller = self.caller = await self.hub.caller(token)
        source = self.statsforge.sources.get(name)
        team = self.statsforge.team(caller.team)
        allowed = source and source.kind == kind and source.open_to(caller.team)
        if not allowed or not team or not self.statsforge.projects_for(team):
            raise AccessDenied(404, f"No package source {name!r} for this team.")
        credential = authorization(source, self.shared, personal)

        index = None
        if kind == "conda" or path.startswith("files/"):
            target, credential = place_of(self.statsforge, source, path, credential)
        elif found := re.fullmatch(r"simple/([A-Za-z0-9._-]+)/?", path):
            index = Index(source, self.statsforge.address(source))
            target = f"{source.url}/{found[1]}/"
        else:
            raise SourceError(404, "That isn't a package address.")
        file = path.endswith((".conda", ".tar.bz2", ".whl", ".tar.gz", ".zip"))
        kept = self.kept.find(source, path) if self.kept and file and is_run(caller) else None
        if kept and not (await self.hub.repeat(caller.server.removeprefix(RUN)))["repeat"]:
            # A withdrawn package can be a dangerous one. Only a repeated run gets it, because that changes nothing.
            kept = None
        if self.kept and is_run(caller):
            self.kept.used(caller.server)
        from_us = await self.fetch(source, target, credential, index, kept)
        if self.get_status() == 200 and file and self.request.method == "GET":
            self.audit(**({"kept_copy": True} if from_us else {}))
        elif self.get_status() == 403:  # such as a policy that blocks unsafe packages
            self.audit(result=audit.REFUSED, reason=f"The source {name!r} doesn't allow it.")

    head = get

    def audit(self, **about):
        _, name, path = self.path_args
        record("package.download", self.caller, self.request, target=path.rpartition("/")[2], source=name, **about)

    async def fetch(self, source, target, credential, index, kept: Path | None) -> bool:
        """Whether it was our own copy, because the source doesn't have the file any more or doesn't answer."""
        headers = {name: self.request.headers[name] for name in SENT if name in self.request.headers}
        if index:
            headers = {"Accept": f"{JSON_INDEX}, text/html;q=0.5"}
        method = "GET" if index else self.request.method
        try:
            async with ask(self.client, source, target, credential, headers, method) as (answer, target):
                if not kept or answer.status not in GONE:
                    await self.pass_on(source, target, answer, index)
                    return False
        except aiohttp.ClientConnectionError:
            if not kept or self._headers_written:
                raise
        await self.send_copy(kept)
        return True

    async def send_copy(self, file: Path):
        with file.open("rb") as stream:
            self.set_header("Content-Type", "application/octet-stream")
            self.set_header("Content-Length", file.stat().st_size)
            while self.request.method != "HEAD" and (chunk := await asyncio.to_thread(stream.read, CHUNK)):
                self.write(chunk)
                await self.flush()
        await self.finish()

    async def pass_on(self, source, target, answer, index):
        if answer.status in (401, 403):
            # The address without its query, which can hold a signature.
            log.warning("The %r source answered %s for %s", source.name, answer.status, target.partition("?")[0])
        if answer.status == 401:
            if source.sign_in == "personal":
                raise SourceError(403, f"The source {source.name!r} didn't accept your token. Save a new one.")
            raise SourceError(502, f"The source {source.name!r} refused the gateway. Tell an administrator.")
        self.set_status(answer.status, answer.reason)
        if index and answer.status == 200:
            body = await answer.content.read(MAX_INDEX + 1)
            while len(body) <= MAX_INDEX and (more := await answer.content.read(MAX_INDEX)):
                body += more
            if answer.headers.get("Content-Encoding") == "gzip":  # some servers compress regardless
                body = zlib.decompressobj(31).decompress(body, MAX_INDEX + 1)
            if len(body) > MAX_INDEX:
                raise SourceError(502, "That index page is too large.")
            kind = answer.headers.get("Content-Type", "text/html")
            self.set_header("Content-Type", kind)
            translated = await asyncio.to_thread(index.translate, body, kind, target)
            return self.finish(translated)
        for name in RETURNED:
            if name in answer.headers:
                self.set_header(name, answer.headers[name])
        if self.request.method == "HEAD" or answer.status in (204, 304):
            return self.finish()
        async for chunk in answer.content.iter_chunked(CHUNK):
            self.write(chunk)
            await self.flush()
        return self.finish()

    def write_error(self, status_code, **kwargs):
        error = kwargs.get("exc_info", (None, None))[1]
        known = isinstance(error, (AccessDenied, SourceError))
        if isinstance(error, (aiohttp.ClientError, TimeoutError)):
            status_code, message = 502, "The package source isn't answering."
        else:
            message = str(error) if known else "The package gateway had a problem."
        self.clear()
        self.set_status(error.status if known else status_code)
        self.finish({"message": message})
        if _refused(error, self.get_status()):
            self.audit(result=audit.REFUSED, reason=message)

    def log_exception(self, kind, value, trace):
        if isinstance(value, (aiohttp.ClientError, TimeoutError)):
            log.warning("A source didn't answer: %s", type(value).__name__)
        elif not isinstance(value, (AccessDenied, SourceError)):
            super().log_exception(kind, value, trace)


def _refused(error, status: int) -> bool:
    return status in (401, 403) or (isinstance(error, AccessDenied) and status < 500)


class Team(web.RequestHandler):
    """One team's channel. Its members publish to it, and the settings say who else can read which packages."""

    def initialize(self, settings, hub, store):
        self.statsforge, self.hub, self.store = settings.current, hub, store

    caller = None

    async def allow(self, owner: str):
        audit.begin(self.request.headers.get("traceparent"))
        token, _ = read_credentials(self.request.headers.get("Authorization", ""))
        caller = self.caller = await self.hub.caller(token)
        team = self.statsforge.team(caller.team)
        shared = self.statsforge.shared_packages(owner, caller.team)
        if not team or not self.statsforge.projects_for(team) or shared == ():
            raise AccessDenied(404, f"No team packages at {owner!r} for this team.")
        return caller, shared

    async def run(self, function, *arguments):
        return await asyncio.to_thread(function, *arguments)

    def audit(self, event, **about):
        owner, *file = self.path_args
        record(event, self.caller, self.request, target=file[-1] if file else "", source=owner, **about)

    def write_error(self, status_code, **kwargs):
        error = kwargs.get("exc_info", (None, None))[1]
        known = isinstance(error, (AccessDenied, PackageError))
        self.clear()
        self.set_status(error.status if known else status_code)
        message = str(error) if known else "The package gateway had a problem."
        self.finish({"message": message})
        if _refused(error, self.get_status()):
            event = "package.publish" if self.request.method == "PUT" else "package.download"
            self.audit(event, result=audit.REFUSED, reason=message)

    def log_exception(self, kind, value, trace):
        if not isinstance(value, (AccessDenied, PackageError)):
            super().log_exception(kind, value, trace)


class TeamVersions(Team):
    async def get(self, owner):
        _, shared = await self.allow(owner)
        self.finish({"versions": _visible(await self.run(self.store.entries, owner), shared)})


class TeamIndex(Team):
    async def get(self, owner, subdir):
        _, shared = await self.allow(owner)
        self.finish(repodata(_visible(await self.run(self.store.entries, owner), shared), subdir))

    head = get


@web.stream_request_body
class TeamFile(Team):
    receiving = None

    async def prepare(self):
        if self.request.method == "PUT":
            # Check access before accepting any data.
            self.request.connection.set_max_body_size(MOST_BYTES)
            owner, _ = self.path_args
            await self.allow(owner)
            if self.caller.team != owner or not self.caller.can_write:
                raise PackageError(403, "Only members of a team can publish its packages, and readers can't.")
            self.receiving = await self.run(self.store.receiving)
            self.stream = self.receiving.open("wb")

    def data_received(self, chunk):
        if self.receiving is None:
            raise PackageError(400, "Only a package can be sent here.")
        self.stream.write(chunk)

    async def put(self, owner, file):
        self.stream.close()
        entry = await self.run(self.store.publish, owner, file, self.receiving, self.caller.username)
        self.audit("package.publish")
        self.finish(entry)

    def _tidy(self):
        if self.receiving is not None:
            self.stream.close()
            self.receiving.unlink(missing_ok=True)

    def on_finish(self):
        self._tidy()

    def on_connection_close(self):
        self._tidy()

    async def get(self, owner, file):
        _, shared = await self.allow(owner)
        stored, entry = await self.run(self.store.file, owner, file)
        if not _visible([entry], shared):
            raise PackageError(404, "There is no such package.")
        self.set_header("Content-Type", "application/octet-stream")
        self.set_header("Content-Length", entry["about"]["size"])
        self.set_header("ETag", f'"{entry["about"]["sha256"]}"')
        if self.request.method == "HEAD":
            return self.finish()
        with stored.open("rb") as stream:
            while chunk := await self.run(stream.read, CHUNK):
                self.write(chunk)
                await self.flush()
        self.audit("package.download")
        return self.finish()

    head = get


def _visible(entries, shared):
    """``shared`` is None for a team's own packages, or the names that others may use."""
    return entries if shared is None else [one for one in entries if one["about"]["name"] in shared]


class Health(web.RequestHandler):
    def get(self):
        self.finish({"ok": True})


class SharedSecrets:
    """The shared accounts' passwords and tokens: one file per source, named after it.

    Files are read on every request, so a changed secret takes effect without a restart.
    """

    def __init__(self, folder: Path):
        self.folder = folder

    def get(self, name: str) -> str:
        try:
            secret = (self.folder / name).read_text().strip()
        except OSError:
            secret = ""
        if not secret:
            raise SourceError(502, f"The gateway has no password for {name!r}. Tell an administrator.")
        return secret

    def warn(self, settings):
        for source in settings.sources.values():
            file = self.folder / source.name
            if source.sign_in == "shared" and not file.is_file():
                log.warning("No password for the %r source. Expected a file at %s", source.name, file)


def make_kept(settings, hub, shared, client) -> KeptPackages | None:
    folder = settings.package_gateway.get("copies")
    if not folder:
        return None

    @asynccontextmanager
    async def download(source, path):
        target, credential = place_of(settings, source, path, authorization(source, shared, {}))
        async with ask(client, source, target, credential, {}) as (answer, _):
            yield answer

    return KeptPackages(folder, settings, hub, download)


def make_app(settings, hub, shared, client, kept=None) -> web.Application:
    context = {"settings": settings, "hub": hub, "shared": shared, "client": client, "kept": kept}
    routes = [("/health", Health), (r"/(conda|pypi)/([a-z0-9-]+)/(.+)", Packages, context)]
    if settings.team_packages:
        context = {"settings": settings, "hub": hub, "store": TeamPackages(settings.team_packages["folder"])}
        owner = "/team/([a-z0-9-]+/[a-z0-9-]+)"
        routes += [
            (owner + "/versions", TeamVersions, context),
            (owner + r"/([a-z0-9-]+)/repodata\.json", TeamIndex, context),
            (owner + r"/noarch/([A-Za-z0-9_.+!-]+\.conda)", TeamFile, context),
        ]
    return web.Application([*routes, *git.routes(settings, hub, client)])


def make_client() -> aiohttp.ClientSession:
    # trust_env uses the company proxy settings, if there are any. Files are passed on exactly as received.
    timeout = aiohttp.ClientTimeout(total=None, connect=20, sock_read=120)
    return aiohttp.ClientSession(trust_env=True, auto_decompress=False, timeout=timeout)


async def serve():
    settings = LiveSettings(os.environ["STATSFORGE_SETTINGS"])
    logs.setup(settings, "package-gateway")
    options = settings.package_gateway
    hub = HubClient.from_environment(settings, SecretFiles.from_environment().get("gateway-token"))
    shared = SharedSecrets(Path(os.environ.get("STATSFORGE_SOURCE_SECRETS", "/etc/statsforge-sources")))
    shared.warn(settings)
    async with make_client() as client:
        kept = make_kept(settings, hub, shared, client)
        app = make_app(settings, hub, shared, client, kept)
        audit.start(settings, "package-gateway")
        listen(app, settings, options, PACKAGES_PORT)
        settings.follow(lambda old, new: shared.warn(new))
        settings.watch()
        looking = asyncio.create_task(kept.look_often()) if kept else None  # noqa: F841 - or it could be forgotten
        await asyncio.Event().wait()


def main():
    try:
        asyncio.run(serve())
    except (audit.AuditError, CertificateError, SecretError) as error:
        logs.stop(str(error))


if __name__ == "__main__":
    main()
