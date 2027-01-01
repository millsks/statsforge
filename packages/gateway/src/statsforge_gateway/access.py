"""Decide which tables a request may touch. Every answer comes from the hub, live.

The gateway holds the only database credential, so this check is what keeps teams apart.
"""

import asyncio
import hashlib
import json
import os
import time
from dataclasses import dataclass
from urllib.parse import quote, urlencode
from weakref import WeakValueDictionary

from statsforge_hub import audit, certificates
from statsforge_hub.claims import CLAIM_GROUP, WRITER_ROLES
from statsforge_hub.settings import Settings, storage_folder
from tornado.httpclient import AsyncHTTPClient, HTTPClientError, HTTPRequest

SERVER_SCOPE = "access:servers!server="
ASK_AT_ONCE = 100  # questions to the hub. Tornado's own limit of 10 is soon reached when the hub is busy.
ACCOUNT = "job:"  # what the hub calls the account of a team's jobs, before the team's name
RUN = "run-"  # what a job's session is called, followed by the run's ID
ONLY_READS = ("app-", "form-")  # the same for live apps and for reports that readers run


class AccessDenied(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Caller:
    username: str
    team: str
    can_write: bool
    claims: frozenset[str] = frozenset()  # only those that a data rule mentions
    server: str = ""  # which of their sessions, and since when
    started: str = ""


def is_run(caller: Caller) -> bool:
    return caller.username.startswith(ACCOUNT) and caller.server.startswith(RUN)


def answers_readers(caller: Caller) -> bool:
    """Whether this is a live app or a form. Both act as the team's account, for people who may not see its data."""
    return caller.username.startswith(ACCOUNT) and caller.server.startswith(ONLY_READS)


class Turns:
    """Lets each person do a few things at a time, so that nobody has to wait for someone else's long reads.

    Each run of a job or form, and each app, counts by itself, because one account runs all the jobs of a team.
    """

    def __init__(self, at_once: int):
        self.at_once, self._people = at_once, WeakValueDictionary()

    def of(self, caller: Caller) -> asyncio.Semaphore:
        key = caller.username, caller.server if is_run(caller) or answers_readers(caller) else ""
        return self._people.setdefault(key, asyncio.Semaphore(self.at_once))


def record(event: str, caller: Caller | None, request, **about):
    """An audit record of what a session asked a gateway for. Without a caller, nobody knows who it was."""
    if caller and is_run(caller):
        audit.in_run(caller.server.removeprefix(RUN))
    elif caller and answers_readers(caller):
        audit.in_run(caller.server.partition("-")[2])
    who = (caller.username, caller.team) if caller else ("", "")
    session = caller.server if caller else ""
    audit.write(event, *who, session=session, address=request.remote_ip or "", **about)


@dataclass(frozen=True)
class Target:
    kind: str  # postgres or s3
    place: str  # a schema, or a bucket and folder
    can_write: bool


def decide(identity: dict, user: dict) -> Caller:
    """Turn the hub's two answers into a caller, or refuse.

    ``identity`` describes the token that was presented. ``user`` is the hub's current record.
    """
    servers = {scope.removeprefix(SERVER_SCOPE) for scope in identity.get("scopes", []) if "access:servers" in scope}
    username = identity.get("name")
    if identity.get("kind") != "user" or len(servers) != 1 or user.get("name") != username:
        raise AccessDenied(403, "Only a Statsforge session can use team data.")
    owner, _, server_name = servers.pop().partition("/")
    if owner != username:
        raise AccessDenied(403, "Only a Statsforge session can use team data.")

    server = (user.get("servers") or {}).get(server_name)
    if not server or server.get("stopped") or not (server.get("ready") or server.get("pending") == "spawn"):
        raise AccessDenied(403, "This session isn't running.")
    team = (server.get("user_options") or {}).get("team")
    groups = set(user.get("groups") or [])
    if not isinstance(team, str) or team not in groups:
        raise AccessDenied(403, "You no longer have access to this team.")
    claims = frozenset(group.removeprefix(CLAIM_GROUP) for group in groups if group.startswith(CLAIM_GROUP))
    # Whoever uses an app or a form acts with the access of the team's account. So nothing they do can change data.
    only_reads = username.startswith(ACCOUNT) and server_name.startswith(ONLY_READS)
    return Caller(
        username,
        team,
        not only_reads and any(f"{team}:{role}" in groups for role in WRITER_ROLES),
        claims,
        server_name,
        str(server.get("started") or ""),
    )


def find_target(settings: Settings, caller: Caller, library: str) -> Target:
    team = settings.team(caller.team)
    found = team.libraries.get(library) if team else None
    if not found or found["kind"] not in ("postgres", "s3"):
        raise AccessDenied(404, f"No database or object storage library {library!r} for this team.")
    place = found["schema"] if found["kind"] == "postgres" else storage_folder(found)
    return Target(found["kind"], place, caller.can_write and found.get("access", "write") == "write")


def listen(app, settings: Settings, options: dict, port: int):
    folder = certificates.in_use(settings)
    tls = certificates.server_context(folder) if folder else None
    app.listen(options.get("port", port), address=options.get("listen", "127.0.0.1"), ssl_options=tls)


class HubClient:
    def __init__(self, api_url: str, token: str, cache_seconds: float = 10, tls=None):
        self.tls = tls
        self.api_url, self._token, self.cache_seconds = api_url.rstrip("/"), token, cache_seconds
        self._client = None
        self._cache: dict[bytes, tuple[float, Caller]] = {}
        self._asking: dict[bytes, asyncio.Task] = {}

    @classmethod
    def from_environment(cls, settings: Settings, token: str) -> HubClient:
        folder = certificates.in_use(settings)
        tls = certificates.client_context(folder) if folder else None
        return cls(os.environ["STATSFORGE_HUB_API_URL"], token, tls=tls)

    async def _get(self, path: str, token: str) -> dict:
        try:
            return await self._get_once(path, token)
        except HTTPClientError as error:
            if error.code == 599:  # no answer in time
                raise
        # When the hub's own database connection has just been cut, it wrongly refuses the next request. Asking
        # again is enough, and a real refusal is the same the second time.
        await asyncio.sleep(0.2)
        return await self._get_once(path, token)

    async def _get_once(self, path: str, token: str, body: dict | None = None) -> dict:
        request = HTTPRequest(
            f"{self.api_url}{path}",
            method="GET" if body is None else "POST",
            body=None if body is None else json.dumps(body),
            headers={
                "Authorization": f"token {token}",
                "Content-Type": "application/json",
                "traceparent": audit.traceparent(),
            },
            request_timeout=20,
            connect_timeout=5,
            ssl_options=self.tls,
        )
        if not self._client:
            self._client = AsyncHTTPClient(force_instance=True, max_clients=ASK_AT_ONCE)
        response = await self._client.fetch(request)
        return json.loads(response.body or b"{}")

    async def record(self, events: list[dict]):
        """What was read and saved. Only a gateway can say."""
        await self._get_once("/statsforge/history/records", self._token, {"events": events})

    async def descriptions(self, team: str, library: str) -> list[dict]:
        """What the team wrote about its tables. It can be about columns that this person may not see."""
        query = urlencode({"team": team, "library": library})
        return (await self._get(f"/statsforge/catalog?{query}", self._token))["entries"]

    async def sizes(self, schemas: dict[str, int]):
        await self._get_once("/statsforge/usage/tables", self._token, {"schemas": schemas})

    async def repeat(self, run: str) -> dict:
        """Whether a run only repeats another one, and what that one read."""
        return await self._get(f"/statsforge/history/repeats/{quote(run, safe='')}", self._token)

    async def not_needed(self, team: str, copies: list[str]) -> list[str]:
        body = {"team": team, "copies": copies}
        return (await self._get_once("/statsforge/history/copies", self._token, body))["not_needed"]

    async def packages_needed(self) -> dict:
        """The packages in the lock files of runs that have to stay repeatable."""
        return await self._get("/statsforge/history/packages", self._token)

    async def git_token(self, person: str, server: str, renew: bool) -> dict:
        """Someone's token for a Git server. Only a gateway can ask."""
        query = urlencode({"person": person, **({"renew": "1"} if renew else {})})
        return await self._get_once(f"/statsforge/git/{server}/token?{query}", self._token)

    async def caller(self, token: str) -> Caller:
        key, now = hashlib.sha256(token.encode()).digest(), time.monotonic()
        self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
        if key in self._cache:
            return self._cache[key][1]
        # Pixi sends many requests at once, so those that arrive together share one answer.
        if key not in self._asking:
            self._asking[key] = asyncio.ensure_future(self._ask(token))
            self._asking[key].add_done_callback(lambda task: self._asking.pop(key, None))
        caller = await asyncio.shield(self._asking[key])
        self._cache[key] = (time.monotonic() + self.cache_seconds, caller)
        return caller

    async def _recognizes_us(self) -> bool:
        """Without its database, the hub refuses every token. If it refuses ours too, the person's may be fine."""
        try:
            await self._get("/user", self._token)
        except HTTPClientError, OSError:
            return False
        return True

    async def _ask(self, token: str) -> Caller:
        try:
            # Asking with the session's own token also makes the hub recheck claims when they are due.
            identity = await self._get("/user", token)
        except HTTPClientError as error:
            if error.code in (401, 403) and await self._recognizes_us():
                raise AccessDenied(401, "Your sign-in has expired. Open the hub, then start again.") from None
            raise AccessDenied(503, "The hub isn't answering. Try again shortly.") from None
        except OSError:
            raise AccessDenied(503, "The hub isn't answering. Try again shortly.") from None
        try:
            user = await self._get(f"/users/{quote(str(identity.get('name')), safe='')}", self._token)
        except HTTPClientError, OSError:
            raise AccessDenied(503, "The hub isn't answering. Try again shortly.") from None
        return decide(identity, user)
