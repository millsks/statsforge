"""Git for sessions, as part of the package gateway. It passes requests on to the Git server, with the person's token.

A session signs in with its own token, so it never holds one for the Git server. Which places a team may reach is
decided here on every request, because whoever can push somewhere can also send data there.
"""

import asyncio
import base64
import binascii
import json
import logging
import re
import time
from urllib.parse import quote

import aiohttp
from statsforge_hub import audit
from statsforge_hub.settings import GitServer
from tornado import web
from tornado.httpclient import HTTPClientError

from .access import ACCOUNT, AccessDenied, record

log = logging.getLogger("statsforge.git")
CHUNK = 1 << 18
MOST_ASKED = 64 << 20  # what a clone or fetch may send. It lists commits, and never files.
MOST_DROPPED = 256 << 20
FETCH, PUSH = "git-upload-pack", "git-receive-pack"
SENT = ("Accept", "Accept-Encoding", "Content-Type", "Content-Encoding", "Content-Length", "Git-Protocol")
RETURNED = ("Content-Type", "Content-Length", "Content-Encoding", "Cache-Control", "Expires", "Pragma")
REMEMBER_TOKEN, REMEMBER_PUBLIC = 30, 60  # seconds


class GitError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def read_token(header: str) -> str:
    """Git sends the session's token as a password, under any user name."""
    try:
        scheme, _, value = header.partition(" ")
        token = base64.b64decode(value, validate=True).decode().partition(":")[2]
    except binascii.Error, ValueError:
        token = ""
    if not token or scheme.lower() != "basic":
        raise AccessDenied(401, "Sign in through a Statsforge session.")
    return token


def repository(path: str) -> str:
    """The name of a repository, as it is compared with the settings. Refuses anything that isn't plainly one."""
    name = path.removesuffix(".git")
    parts = name.split("/")
    if len(parts) < 2 or not all(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", part) for part in parts):
        raise GitError(404, "That isn't the address of a repository.")
    return name


def allowed(name: str, places: tuple[str, ...]) -> bool:
    """Servers ignore upper and lower case in names, so this does too."""
    return any(f"{name.lower()}/".startswith(f"{place}/") for place in places)


class Accounts:
    """Asks the hub for people's tokens, and GitHub whether a repository is public."""

    def __init__(self, hub, client: aiohttp.ClientSession):
        self.hub, self.client = hub, client
        self._tokens, self._public = {}, {}

    @staticmethod
    def _recent(kept: dict, key):
        for old in [one for one, (until, _) in kept.items() if until < time.monotonic()]:
            del kept[old]
        return kept[key][1] if key in kept else None

    async def credential(self, person: str, server: GitServer, renew: bool = False) -> dict:
        key = person, server.name
        if not renew and (found := self._recent(self._tokens, key)):
            return found
        try:
            found = await self.hub.git_token(person, server.name, renew)
        except HTTPClientError as error:
            self._tokens.pop(key, None)
            try:
                message = json.loads(error.response.body)["message"]
            except AttributeError, KeyError, TypeError, ValueError:
                message = ""
            if error.code == 409:
                raise GitError(403, message) from None
            raise GitError(503, message or "The hub isn't answering. Try again shortly.") from None
        except OSError:
            raise GitError(503, "The hub isn't answering. Try again shortly.") from None
        self._tokens[key] = (time.monotonic() + REMEMBER_TOKEN, found)
        return found

    async def is_public(self, server: GitServer, name: str, token: str) -> bool:
        key = server.name, name.lower()
        found = self._recent(self._public, key)
        if found is None:
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "statsforge"}
            address = f"{server.api}/repos/{quote(name)}"
            async with self.client.get(address, headers=headers, allow_redirects=False) as answer:
                if answer.status in (301, 307, 308):
                    raise GitError(404, "This repository has a new name. Use that one.")
                if answer.status in (403, 404):
                    raise GitError(404, NOT_THERE)
                about = json.loads(await answer.text()) if answer.status == 200 else None
            if not isinstance(about, dict) or not isinstance(about.get("private"), bool):
                raise GitError(502, "The Git server can't say whether this repository is public, so nothing was sent.")
            found = not about["private"]
            self._public[key] = (time.monotonic() + REMEMBER_PUBLIC, found)
        return found


NOT_THERE = (
    "There is no such repository, or you can't see it. If it exists, an owner may have to install the Statsforge app "
    "for it, or you may have to sign in to your company's single sign-on and connect your account again."
)


@web.stream_request_body
class Git(web.RequestHandler):
    """The three requests that Git needs. The first lists branches, and the others send and receive commits."""

    sending = asking = None

    def initialize(self, settings, hub, accounts, client):
        self.statsforge, self.hub, self.accounts, self.client = settings, hub, accounts, client

    async def prepare(self):
        audit.begin(self.request.headers.get("traceparent"))
        self.received = 0
        name, path, action = self.path_args
        self.caller = await self.hub.caller(read_token(self.request.headers.get("Authorization", "")))
        self.server = self.statsforge.git_servers.get(name)
        team = self.statsforge.team(self.caller.team)
        places = team.git.get(name) if team and self.server else None
        if not places:
            raise AccessDenied(404, f"Your team can't use a Git server called {name!r}.")
        if self.caller.username.startswith(ACCOUNT):
            raise GitError(403, "Scheduled jobs can't use Git. Send their code in a release.")
        self.repository = repository(path)
        self.service = self.get_query_argument("service", "") if action == "info/refs" else action
        listing = action == "info/refs"
        if self.service not in (FETCH, PUSH) or (self.request.method == "GET") != listing:
            raise GitError(400, "Only Git itself can use this address.")
        self.pushing = self.service == PUSH
        if not allowed(self.repository, places):
            raise GitError(403, f"Your team can use only these here: {', '.join(places)}.")
        if self.pushing and not self.caller.can_write:
            raise GitError(403, "Readers can clone and pull, but not push.")
        self.most = self.server.push_limit_mb << 20 if self.pushing else MOST_ASKED
        # A little too much is read to the end and dropped. Git shows why only if it could send everything.
        self.request.connection.set_max_body_size(self.most + MOST_DROPPED)
        self.too_much = False
        if int(self.request.headers.get("Content-Length") or 0) > self.most:
            self.too_much = True
            return
        self.credential = await self.find_credential()
        if self.pushing and self.server.client_id and not self.server.public_pushes:
            if await self.accounts.is_public(self.server, self.repository, self.credential["token"]):
                raise GitError(403, "This repository is public, so nothing can be pushed to it from here.")
        if not listing:
            self.sending = asyncio.Queue(maxsize=8)
            self.asking = asyncio.ensure_future(self.ask("POST", action, self.body()))

    async def find_credential(self, renew: bool = False) -> dict:
        try:
            return await self.accounts.credential(self.caller.username, self.server, renew)
        except GitError as error:
            if error.status == 403:
                connect = self.statsforge.hub["public_url"].rstrip("/") + "/hub/git"
                raise GitError(403, f"{error} Connect your account at {connect}, then try again.") from None
            raise

    async def data_received(self, chunk):
        self.received += len(chunk)
        if self.received > self.most and not self.too_much:
            self.too_much = True
            self._stop()  # without its end, the server throws away what it got
        if self.too_much:
            return
        if self.sending is None:
            raise GitError(400, "Only Git itself can use this address.")
        putting = asyncio.ensure_future(self.sending.put(chunk))
        # If the server has already answered, nobody takes the rest anymore.
        await asyncio.wait([putting, self.asking], return_when=asyncio.FIRST_COMPLETED)
        if not putting.done():
            putting.cancel()

    async def body(self):
        while (chunk := await self.sending.get()) is not None:
            yield chunk

    async def ask(self, method: str, action: str, body=None):
        about = self.credential
        secret = base64.b64encode(f"{about['username'] or 'git'}:{about['token']}".encode()).decode()
        headers = {name: self.request.headers[name] for name in SENT if name in self.request.headers}
        headers |= {"Authorization": f"Basic {secret}", "User-Agent": "git/statsforge"}
        address = f"{self.server.url}/{quote(self.repository)}.git/{action}"
        return await self.client.request(method, address, headers=headers, data=body, allow_redirects=False)

    async def get(self, *_):
        action = f"info/refs?service={self.service}"
        answer = await self.ask("GET", action)
        if answer.status == 401 and self.server.client_id:  # maybe it was revoked, or replaced a moment ago
            answer.release()
            self.credential = await self.find_credential(renew=True)
            answer = await self.ask("GET", action)
        await self.pass_on(answer)

    async def post(self, *_):
        if self.too_much:
            limit = f"{self.most >> 20} MB"
            raise GitError(413, f"One push can hold up to {limit}. Keep data out of Git, and in a library.")
        if not self.asking.done():
            putting = asyncio.ensure_future(self.sending.put(None))
            await asyncio.wait([putting, self.asking], return_when=asyncio.FIRST_COMPLETED)
        answer = await self.asking
        if answer.status == 200:
            self.audit(bytes=self.received)
        await self.pass_on(answer)

    async def pass_on(self, answer):
        async with answer:
            if answer.status in (301, 302, 303, 307, 308):
                raise GitError(404, "This repository has a new name or address. Use that one.")
            if answer.status == 401:
                raise GitError(403, "The Git server didn't accept your account. Disconnect it, and connect it again.")
            if answer.status == 404:
                raise GitError(404, NOT_THERE)
            if answer.status != 200:
                log.warning("%s answered %s for %s", self.server.url, answer.status, self.repository)
                plain = answer.headers.get("Content-Type", "").startswith("text/plain")
                said = (await answer.content.read(4096)).decode(errors="replace").strip() if plain else ""
                status = answer.status if 400 <= answer.status < 500 else 502
                raise GitError(status, said or f"The Git server answered with an error, {answer.status}.")
            for name in RETURNED:
                if name in answer.headers:
                    self.set_header(name, answer.headers[name])
            async for chunk in answer.content.iter_chunked(CHUNK):
                self.write(chunk)
                await self.flush()

    caller, pushing = None, False

    def audit(self, **about):
        name, path, _ = self.path_args
        event = "git.push" if self.pushing else "git.fetch"
        record(event, self.caller, self.request, target=path.removesuffix(".git"), server=name, **about)

    def _stop(self):
        if self.asking and not self.asking.done():
            self.asking.cancel()

    def on_connection_close(self):
        self._stop()

    def on_finish(self):
        self._stop()

    def write_error(self, status_code, **kwargs):
        error = kwargs.get("exc_info", (None, None))[1]
        known = isinstance(error, (AccessDenied, GitError))
        if isinstance(error, (aiohttp.ClientError, TimeoutError)):
            status_code, message = 502, "The Git server isn't answering."
        else:
            message = str(error) if known else "The Git gateway had a problem."
        self.clear()
        self.set_status(error.status if known else status_code)
        if self.get_status() == 401:
            self.set_header("WWW-Authenticate", 'Basic realm="Statsforge"')  # Git asks without a token first
        self.set_header("Content-Type", "text/plain; charset=utf-8")  # Git shows people only plain text
        self.finish(message + "\n")
        status = self.get_status()
        challenge = status == 401 and "Authorization" not in self.request.headers
        if not challenge and (status in (401, 403) or isinstance(error, AccessDenied)):
            self.audit(result=audit.FAILED if status >= 500 else audit.REFUSED, reason=message)

    def log_exception(self, kind, value, trace):
        if isinstance(value, (aiohttp.ClientError, TimeoutError)):
            log.warning("A Git server didn't answer: %s", type(value).__name__)
        elif not isinstance(value, (AccessDenied, GitError)):
            super().log_exception(kind, value, trace)


class NotGit(web.RequestHandler):
    """Everything else under /git, such as large files."""

    def prepare(self):
        self.set_status(404)
        self.set_header("Content-Type", "text/plain; charset=utf-8")
        large = "Large files (Git LFS) don't work here. " if "/info/lfs" in self.request.path else ""
        self.finish(f"{large}Only cloning, pulling and pushing go through Statsforge.\n")


def routes(settings, hub, client) -> list:
    if not settings.git_servers:
        return []
    context = {"settings": settings, "hub": hub, "accounts": Accounts(hub, client), "client": client}
    return [
        (r"/git/([a-z0-9-]+)/([^?]+?)/(info/refs|git-upload-pack|git-receive-pack)", Git, context),
        (r"/git/.*", NotGit),
    ]
