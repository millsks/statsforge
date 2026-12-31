"""The account that a team's scheduled jobs run as. Its access comes from the identity provider, as a person's does.

Nobody is signed in when a job starts. So the hub signs in as the team's own client, with OAuth's client credentials
grant, and reads the entitlements from the signed token. Where the provider gets them, such as the groups of a service
account in Active Directory, is up to the provider.
"""

import base64
import time
from collections.abc import Callable
from urllib.parse import quote, urlencode

import jwt
from tornado.httpclient import HTTPClientError

from .claims import CLAIM_GROUP, VIEWER, EntitlementRules, as_list
from .settings import Settings, Team

PREFIX = "job:"  # nobody can sign in with a name that starts like this
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"]  # public keys only
KEYS_FOR = 3600
JOB_SECRETS = "STATSFORGE_JOB_SECRETS"  # names the folder with a client secret for each team


class JobAccessRefused(Exception):
    """The provider answered, and the job's account can't be used. The message is safe to show to the team."""


def account_name(team: Team) -> str:
    return f"{PREFIX}{team.organization}:{team.name}"


def job_secret(team: Team) -> str:
    """The name of the file with the client secret. Names can't hold two hyphens, so no two teams share one."""
    return f"{team.organization}--{team.name}"


def is_account(username: str) -> bool:
    return username.startswith(PREFIX)


def account_team(settings: Settings, username: str) -> Team | None:
    """The team behind an account, if it still has one."""
    organization, _, name = username.removeprefix(PREFIX).partition(":")
    team = settings.team(f"{organization}/{name}") if is_account(username) else None
    return team if team and team.jobs else None


def groups_for(team: Team, entries: object, rules: EntitlementRules, data_claims: set[str]) -> set[str]:
    """What the account may reach. Entitlements for any other team are ignored, so one can't be used for another."""
    roles = {item.role for item in rules.parse(entries) if item.key == team.key and item.role != VIEWER}
    if not roles:
        return set()
    teams = {team.key} | {f"{team.key}:{role}" for role in roles}
    return teams | {CLAIM_GROUP + entry for entry in as_list(entries) if entry in data_claims}


class JobSignIn:
    """Signs in as a team's client. ``fetch`` is the authenticator's own way of asking the provider."""

    def __init__(self, fetch: Callable, secret: Callable[[Team], str], scopes=(), audience: str = ""):
        self._fetch, self._secret, self.scope, self.audience = fetch, secret, " ".join(scopes), audience
        self._keys, self._keys_until = {}, 0.0

    async def entitlements(self, team: Team, claim: str, token_url: str, keys_url: str, issuer: str, basic: bool):
        """The entitlements claim from a new token. Raises HTTPClientError or OSError if the provider can't say."""
        return await self.sign_in(team.jobs.client_id, self._secret(team), claim, token_url, keys_url, issuer, basic)

    async def sign_in(self, client, secret, claim: str, token_url: str, keys_url: str, issuer: str, basic: bool):
        body = {"grant_type": "client_credentials"} | ({"scope": self.scope} if self.scope else {})
        headers = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}
        if basic:
            pair = f"{quote(client, safe='')}:{quote(secret, safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        else:
            body |= {"client_id": client, "client_secret": secret}
        answer = await self._fetch(
            token_url, "Signing in for a job", method="POST", headers=headers, body=urlencode(body)
        )
        token = answer.get("access_token") if isinstance(answer, dict) else None
        if not isinstance(token, str) or token.count(".") != 2:
            raise JobAccessRefused("The sign-in service didn't give the team's job account a signed token (JWT).")
        claims = await self.read(token, keys_url, issuer)
        for name in ("client_id", "azp"):
            if claims.get(name, client) != client:
                raise JobAccessRefused("The job account's token belongs to another client.")
        if claim not in claims:
            raise JobAccessRefused(f"The job account's token has no {claim!r} claim.")
        return claims[claim]

    async def read(self, token: str, keys_url: str, issuer: str) -> dict:
        """What a token says, if the identity provider signed it and it hasn't expired."""
        if not keys_url:
            raise JobAccessRefused("The sign-in service doesn't say where its signing keys are. Set oidc.jwks_url.")
        try:
            key = await self._key(jwt.get_unverified_header(token).get("kid"), keys_url)
            claims = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                issuer=issuer or None,
                audience=self.audience or None,
                leeway=60,
                options={"require": ["exp"], "verify_aud": bool(self.audience)},
            )
        except jwt.PyJWTError as error:
            raise JobAccessRefused(f"The job account's token can't be trusted: {error}") from error
        return claims

    async def _key(self, name, url: str):
        now = time.monotonic()
        if now > self._keys_until or name not in self._keys:  # the provider may have started using a new one
            answer = await self._fetch(url, "Reading the signing keys")
            found = jwt.PyJWKSet.from_dict(answer).keys
            self._keys = {key.key_id: key for key in found if key.public_key_use in (None, "sig")}
            self._keys_until = now + KEYS_FOR
        if name is None and len(self._keys) == 1:
            return next(iter(self._keys.values()))
        if name not in self._keys:
            raise jwt.InvalidKeyError("it was signed with a key that the sign-in service doesn't list")
        return self._keys[name]


def refused(error: HTTPClientError) -> bool:
    """Whether the provider turned the client down, and didn't only fail to answer."""
    return 400 <= error.code < 500 and error.code not in (408, 429)
