"""A tiny OIDC provider for local development. No passwords, so it only listens on this machine."""

import base64
import hashlib
import json
import secrets
import time
from html import escape
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from tornado import web

CLIENT_ID, CLIENT_SECRET = "statsforge-dev", "dev-only-not-a-secret"
JOBS_SECRET = "dev-only-not-a-secret-for-jobs"  # noqa: S105

USERS = {
    "ana": ["statsforge:retail-banking:fraud-analytics:member"],
    "ben": ["statsforge:commercial-banking:credit-risk:member"],
    "cam": [
        "statsforge:retail-banking:fraud-analytics:admin",
        "statsforge:commercial-banking:credit-risk:member",
    ],
    "dee": [],
    "pat": ["statsforge:platform:admin"],  # an administrator of the platform, without a team
    "vic": ["statsforge:retail-banking:fraud-analytics:viewer"],  # opens shared pages, and nothing else
    "fay": ["statsforge:retail-banking:fraud-analytics:reader"],
    "eli": ["statsforge:retail-banking:not-set-up-yet:member"],
    # What scheduled jobs sign in as. Nobody can choose one of these in a browser.
    "client:statsforge-dev-fraud-jobs": ["statsforge:retail-banking:fraud-analytics:member"],
    "client:statsforge-dev-credit-jobs": ["statsforge:commercial-banking:credit-risk:member"],
    # A company's own scheduler, which may run jobs for one team.
    "client:statsforge-dev-scheduler": ["statsforge:retail-banking:fraud-analytics:member"],
    # The pipeline that sends the team's releases.
    "client:statsforge-dev-pipeline": ["statsforge:retail-banking:fraud-analytics:member"],
}
CLIENT = "client:"


class Signer:
    """Signs the tokens of scheduled jobs, with a key that lasts until this program ends."""

    def __init__(self):
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa

        self._jwt, self._key = jwt, rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._name = secrets.token_hex(8)
        public = jwt.algorithms.RSAAlgorithm.to_jwk(self._key.public_key(), as_dict=True)
        self.public = public | {"kid": self._name, "use": "sig", "alg": "RS256"}

    def sign(self, claims: dict) -> str:
        claims = claims | {"exp": int(time.time()) + 300}
        return self._jwt.encode(claims, self._key, algorithm="RS256", headers={"kid": self._name})


def make_app(callback_url: str, users_file: Path) -> web.Application:
    codes, tokens = {}, {}
    signer = Signer()
    # An earlier copy may be from before some of them existed. Whatever someone has changed stays.
    changed = json.loads(users_file.read_text()) if users_file.exists() else {}
    users_file.write_text(json.dumps(USERS | changed, indent=2))

    def load_users():
        # Read every time, so editing the file shows what a role change does.
        return json.loads(users_file.read_text())

    class Authorize(web.RequestHandler):
        def get(self):
            if self.get_argument("redirect_uri") != callback_url or self.get_argument("client_id") != CLIENT_ID:
                raise web.HTTPError(400, "Unknown client or redirect address")
            users = {name: grants for name, grants in load_users().items() if not name.startswith(CLIENT)}
            user = self.get_argument("user", None)
            if user not in users:
                links = "".join(
                    f'<li><a href="{escape("?" + urlencode({**self._query(), "user": name}))}">{escape(name)}</a>: '
                    f"{escape(', '.join(grants) or 'no access')}</li>"
                    for name, grants in users.items()
                )
                self.finish(f"<!doctype html><title>Development sign-in</title><h1>Sign in as</h1><ul>{links}</ul>")
                return
            code = secrets.token_urlsafe()
            codes[code] = (user, self.get_argument("code_challenge", None))
            self.redirect(callback_url + "?" + urlencode({"code": code, "state": self.get_argument("state")}))

        def _query(self):
            return {name: self.get_argument(name) for name in self.request.arguments}

    class Token(web.RequestHandler):
        def check_xsrf_cookie(self):
            pass

        def _client(self) -> str | None:
            """A real sign-in service checks this, so a mistake with the secret shows up here first."""
            client, secret = self.get_argument("client_id", ""), self.get_argument("client_secret", "", strip=False)
            kind, _, value = self.request.headers.get("Authorization", "").partition(" ")
            if kind == "Basic":
                try:
                    client, _, secret = base64.b64decode(value).decode().partition(":")
                except ValueError:
                    return None
            jobs = CLIENT + client in load_users()
            expected = CLIENT_SECRET if client == CLIENT_ID else JOBS_SECRET if jobs else ""
            return client if expected and secrets.compare_digest(secret.encode(), expected.encode()) else None

        def post(self):
            client = self._client()
            if not client:
                self.set_status(401)
                self.finish({"error": "invalid_client"})
                return
            if self.get_argument("grant_type", "") == "client_credentials":
                if client == CLIENT_ID:
                    self.set_status(400)
                    self.finish({"error": "unauthorized_client"})
                    return
                here = f"{self.request.protocol}://{self.request.host}"
                claims = {"iss": here, "client_id": client, "entitlements": load_users()[CLIENT + client]}
                self.finish({"access_token": signer.sign(claims), "token_type": "Bearer", "expires_in": 300})
                return
            if self.get_argument("redirect_uri", None) != callback_url:
                raise web.HTTPError(400, "Unknown redirect address")
            user, challenge = codes.pop(self.get_argument("code"), (None, None))
            verifier = self.get_argument("code_verifier", "")
            digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if user is None or (challenge and not secrets.compare_digest(challenge, digest)):
                raise web.HTTPError(400, "Invalid code")
            token = secrets.token_urlsafe()
            tokens[token] = user
            self.finish({"access_token": token, "token_type": "Bearer", "expires_in": 86400})

    class UserInfo(web.RequestHandler):
        def get(self):
            user = tokens.get(self.request.headers.get("Authorization", "").removeprefix("Bearer "))
            if user is None:
                raise web.HTTPError(401)
            self.finish({"sub": user, "entitlements": load_users().get(user, [])})

    class Keys(web.RequestHandler):
        def get(self):
            self.finish({"keys": [signer.public]})

    class Description(web.RequestHandler):
        def get(self):
            here = f"{self.request.protocol}://{self.request.host}"
            self.finish(
                {
                    "issuer": here,
                    "authorization_endpoint": f"{here}/authorize",
                    "token_endpoint": f"{here}/token",
                    "userinfo_endpoint": f"{here}/userinfo",
                    "jwks_uri": f"{here}/keys",
                    "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
                }
            )

    description = ("/.well-known/openid-configuration", Description)
    return web.Application(
        [description, ("/authorize", Authorize), ("/token", Token), ("/userinfo", UserInfo), ("/keys", Keys)]
    )


def serve(url: str, callback_url: str, users_file: Path):
    parts = urlsplit(url)
    if parts.hostname != "127.0.0.1":
        raise SystemExit("The development IdP only listens on 127.0.0.1.")
    return make_app(callback_url, users_file).listen(parts.port, address="127.0.0.1")
