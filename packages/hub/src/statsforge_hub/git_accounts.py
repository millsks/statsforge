"""People's accounts at a Git server. The hub keeps what they allowed, encrypted, so that no session ever holds it.

With a GitHub App, people connect once in the browser. GitHub gives a token that lasts for hours, and another one to
renew it. Elsewhere, people save a personal token. The package gateway asks for a token each time that someone uses Git.
"""

import asyncio
import base64
import hashlib
import json
import re
import secrets as random_secrets
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import timedelta
from urllib.parse import quote, urlencode, urlsplit

from jupyterhub.crypto import EncryptionUnavailable, InvalidToken, decrypt, encrypt
from sqlalchemy import (
    Column,
    DateTime,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    insert,
    select,
)

from .job_store import now
from .settings import GitServer, Settings

PREFIX = "statsforge_git"  # the names of these tables start with this, so the hub's copy leaves them alone
RENEW_BEFORE = timedelta(minutes=15)  # long enough for a large clone
MOST_ANSWER = 1 << 20

metadata = MetaData()
ACCOUNTS = Table(
    "statsforge_git_accounts",
    metadata,
    Column("person", String(255), primary_key=True),
    Column("server", String(100), primary_key=True),
    Column("login", String(255), nullable=False),
    Column("name", String(255), nullable=False),
    Column("email", String(255), nullable=False),  # for commits
    Column("emails", Text, nullable=False),  # every address that Git may know them by
    Column("secret", LargeBinary, nullable=False),  # encrypted
    Column("connected", DateTime, nullable=False),
    Column("ends", DateTime),  # then they have to connect again; empty for a personal token
)


class GitRefused(Exception):
    """The person has to do something. The message says what."""


class GitUnavailable(Exception):
    """The Git server isn't answering, or its answer can't be used."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None  # a secret goes only where the settings say


def _ask(method: str, url: str, data: dict | None = None, token: str = "", client: tuple[str, str] | None = None):
    headers = {"Accept": "application/json", "User-Agent": "statsforge", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if client:
        headers["Authorization"] = "Basic " + base64.b64encode(":".join(client).encode()).decode()
    body = json.dumps(data).encode() if data is not None else None
    request = urllib.request.Request(url, body, headers, method=method)  # noqa: S310
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=20) as answer:
            status, found = answer.status, answer.read(MOST_ANSWER)
    except urllib.error.HTTPError as error:
        status, found = error.code, error.read(MOST_ANSWER)
    except OSError as error:
        raise GitUnavailable(type(error).__name__) from None
    try:
        found = json.loads(found) if found else {}
    except ValueError:
        found = {}
    return status, found if isinstance(found, dict) else {}


def client_works(server: GitServer, secret: str) -> bool:
    """Whether GitHub accepts the app's client ID and secret. It says "not found" about a made-up token if so."""
    status, _ = _ask(
        "POST",
        f"{server.api}/applications/{server.client_id}/token",
        {"access_token": "x"},
        client=(server.client_id, secret),
    )
    if status not in (401, 403, 404, 422):
        raise GitUnavailable(f"status {status}")
    return status in (404, 422)


class GitAccounts:
    def __init__(self, settings: Settings, secrets, db_url: str, log):
        self.settings, self.secrets, self.log = settings, secrets, log
        self.callback = settings.hub["public_url"].rstrip("/") + "/hub/git/callback"  # the app has to list this
        options = {} if db_url.startswith("sqlite") else {"pool_size": 1, "max_overflow": 2}
        self.engine = create_engine(db_url, pool_pre_ping=True, **options)
        metadata.create_all(self.engine)
        self._change(delete(ACCOUNTS).where(ACCOUNTS.c.ends < now()))
        # GitHub accepts each renewal only once, so two at the same time would lock someone out.
        self._one_at_a_time = defaultdict(asyncio.Lock)

    def _change(self, *statements):
        with self.engine.begin() as connection:
            for statement in statements:
                connection.execute(statement)

    def _row(self, person: str, server: str):
        with self.engine.connect() as connection:
            wanted = select(ACCOUNTS).where(ACCOUNTS.c.person == person, ACCOUNTS.c.server == server)
            return connection.execute(wanted).mappings().first()

    def of(self, person: str) -> dict[str, dict]:
        """What to show about someone's accounts. Never a token."""
        with self.engine.connect() as connection:
            rows = connection.execute(select(ACCOUNTS).where(ACCOUNTS.c.person == person)).mappings()
            return {row["server"]: {key: row[key] for key in ("login", "name", "email")} for row in rows}

    def emails(self, person: str) -> set[str]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(ACCOUNTS.c.emails).where(ACCOUNTS.c.person == person))
            return {email.casefold() for row in rows for email in json.loads(row[0])}

    async def _save(self, person: str, server: str, secret: dict, about: dict, ends=None):
        try:
            hidden = await encrypt(secret)
        except EncryptionUnavailable:
            raise GitUnavailable("the hub has no encryption key") from None
        values = {"secret": hidden, "connected": now(), "ends": ends, **about, "emails": json.dumps(about["emails"])}
        mine = delete(ACCOUNTS).where(ACCOUNTS.c.person == person, ACCOUNTS.c.server == server)
        self._change(mine, insert(ACCOUNTS).values(person=person, server=server, **values))

    async def save_token(self, person: str, server: GitServer, username: str, token: str, email: str):
        about = {"login": username or "a token", "name": "", "email": email, "emails": [email] if email else []}
        await self._save(person, server.name, {"username": username, "token": token}, about)

    # --- A GitHub App ---------------------------------------------------------------

    @staticmethod
    def begin() -> dict:
        return {"state": random_secrets.token_urlsafe(32), "verifier": random_secrets.token_urlsafe(48)}

    @staticmethod
    def address(server: GitServer, started: dict, callback: str) -> str:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(started["verifier"].encode()).digest()).rstrip(b"=")
        asked = {
            "client_id": server.client_id,
            "redirect_uri": callback,
            "state": started["state"],
            "code_challenge": challenge.decode(),
            "code_challenge_method": "S256",
        }
        return f"{server.url}/login/oauth/authorize?{urlencode(asked)}"

    async def _tokens(self, server: GitServer, **asked) -> dict:
        client = {"client_id": server.client_id, "client_secret": self.secrets.get(server.secret)}
        status, found = await asyncio.to_thread(_ask, "POST", f"{server.url}/login/oauth/access_token", client | asked)
        if status >= 500:
            raise GitUnavailable(f"status {status}")
        if problem := found.get("error"):  # GitHub sends these with status 200
            if problem in ("incorrect_client_credentials", "redirect_uri_mismatch", "unauthorized_client"):
                self.log.error("%s refused the app: %s", server.url, problem)
                raise GitRefused("The connection to the Git server isn't set up correctly. Tell an administrator.")
            raise GitRefused("That didn't work, or took too long. Connect your account again.")
        if status != 200 or not isinstance(found.get("access_token"), str):
            raise GitUnavailable(f"status {status}")
        return found

    @staticmethod
    def _secret(found: dict) -> tuple[dict, object]:
        """What to keep, and when the person has to connect again."""
        moment, ends = now(), None
        secret = {"username": "x-access-token", "token": found["access_token"]}
        if found.get("refresh_token"):
            secret["refresh"] = found["refresh_token"]
            secret["until"] = (moment + timedelta(seconds=int(found.get("expires_in", 28800)))).isoformat()
            ends = moment + timedelta(seconds=int(found.get("refresh_token_expires_in", 15_811_200)))
        return secret, ends

    async def finish(self, person: str, server: GitServer, code: str, started: dict, callback: str) -> str:
        found = await self._tokens(server, code=code, redirect_uri=callback, code_verifier=started["verifier"])
        status, user = await asyncio.to_thread(_ask, "GET", f"{server.api}/user", token=found["access_token"])
        if status != 200 or not user.get("login"):
            raise GitUnavailable(f"status {status}")
        login, host = str(user["login"]), urlsplit(server.url).hostname
        hidden = f"{user.get('id')}+{login}@users.noreply.{host}"  # what GitHub uses for people who hide theirs
        email = str(user.get("email") or hidden)
        about = {"login": login, "name": str(user.get("name") or login), "email": email}
        about["emails"] = sorted({email, hidden, f"{login}@users.noreply.{host}"})
        secret, ends = self._secret(found)
        await self._save(person, server.name, secret, about, ends)
        return login

    async def token(self, person: str, server: GitServer, renew: bool = False) -> dict:
        """A user name and token that work now. ``renew`` is for when the server has just refused the last one."""
        async with self._one_at_a_time[person, server.name]:
            row = self._row(person, server.name)
            if row is None:
                raise GitRefused("Your account isn't connected yet.")
            try:
                secret = await decrypt(row["secret"])
            except EncryptionUnavailable, InvalidToken:
                raise GitRefused("Your saved connection can't be read anymore.") from None
            until = secret.get("until")
            if "refresh" in secret and (renew or until < (now() + RENEW_BEFORE).isoformat()):
                try:
                    found = await self._tokens(server, grant_type="refresh_token", refresh_token=secret["refresh"])
                except GitRefused:
                    self._forget(person, server.name)
                    raise GitRefused("Your connection has ended.") from None
                secret, ends = self._secret(found)
                about = {key: row[key] for key in ("login", "name", "email")}
                await self._save(person, server.name, secret, about | {"emails": json.loads(row["emails"])}, ends)
            elif renew:
                raise GitRefused("The Git server didn't accept your connection.")
            return {"username": secret["username"], "token": secret["token"]}

    def _forget(self, person: str, server: str):
        self._change(delete(ACCOUNTS).where(ACCOUNTS.c.person == person, ACCOUNTS.c.server == server))

    async def forget(self, person: str, server: GitServer):
        """Remove it here, and tell GitHub that the app may no longer act for this person."""
        row = self._row(person, server.name)
        self._forget(person, server.name)
        if row is None or not server.client_id:
            return
        try:
            token = (await decrypt(row["secret"]))["token"]
            client = (server.client_id, self.secrets.get(server.secret))
            address = f"{server.api}/applications/{quote(server.client_id)}/grant"
            await asyncio.to_thread(_ask, "DELETE", address, {"access_token": token}, client=client)
        except Exception as error:  # it is gone here, which is what matters
            self.log.warning("Couldn't tell %s that %s disconnected: %s", server.url, person, type(error).__name__)


def valid_token(text: str) -> bool:
    return bool(re.fullmatch(r"[\x21-\x7e]{8,1000}", text))
