"""A pretend GitHub for local development, with a GitHub App and a few repositories. Nothing leaves this computer.

It follows GitHub's own addresses and answers, so the same code works with both. Git itself does the storing.
"""

import base64
import gzip
import json
import secrets
import subprocess
import time
from html import escape
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from tornado import web

CLIENT_ID, CLIENT_SECRET = "statsforge-dev-git", "dev-only-not-a-secret-for-git"
# Whether each is public. An organization that isn't here doesn't have the app.
REPOSITORIES = {"acme-fraud/reports": False, "acme-fraud/notes": True, "acme-credit/models": False}


def _git(git: str, *command, folder=None, data=None) -> bytes:
    return subprocess.run([git, *command], cwd=folder, input=data, check=True, capture_output=True).stdout


def prepare(folder: Path, git: str = "git"):
    """Make the repositories, each with one commit."""
    for name in REPOSITORIES:
        place = folder / f"{name}.git"
        if place.exists():
            continue
        place.mkdir(parents=True)
        _git(git, "init", "-q", "--bare", "-b", "main", ".", folder=place)
        blob = _git(git, "hash-object", "-w", "--stdin", folder=place, data=f"# {name}\n".encode()).decode().strip()
        tree = _git(git, "mktree", folder=place, data=f"100644 blob {blob}\tREADME.md\n".encode()).decode().strip()
        who = ("-c", "user.name=Statsforge", "-c", "user.email=dev@example.com")
        commit = _git(git, *who, "commit-tree", tree, "-m", "First commit", folder=place).decode().strip()
        _git(git, "update-ref", "refs/heads/main", commit, folder=place)


def make_app(folder: Path, callback_url: str, people: list[str], git: str = "git", lasts: int = 28800):
    codes, tokens, renewals = {}, {}, {}
    prepare(folder, git)

    def new_tokens(person: str) -> dict:
        token, renewal = f"ghu_{secrets.token_hex(18)}", f"ghr_{secrets.token_hex(38)}"
        tokens[token], renewals[renewal] = (person, time.time() + lasts), person
        more = {"refresh_token": renewal, "refresh_token_expires_in": 15811200, "token_type": "bearer", "scope": ""}
        return {"access_token": token, "expires_in": lasts, **more}

    def person_of(token: str) -> str | None:
        person, until = tokens.get(token, (None, 0))
        return person if until > time.time() else None

    class Handler(web.RequestHandler):
        def basic(self) -> tuple[str, str]:
            kind, _, value = self.request.headers.get("Authorization", "").partition(" ")
            if kind != "Basic":
                return "", ""
            name, _, password = base64.b64decode(value).decode().partition(":")
            return name, password

    class Authorize(Handler):
        def get(self):
            if self.get_argument("redirect_uri") != callback_url or self.get_argument("client_id") != CLIENT_ID:
                raise web.HTTPError(400, "Unknown app or redirect address")
            state, person = self.get_argument("state"), self.get_argument("user", None)
            if person not in people:
                query = {name: self.get_argument(name) for name in self.request.arguments}
                links = "".join(
                    f'<li><a href="{escape("?" + urlencode(query | {"user": name}))}">{escape(name)}</a></li>'
                    for name in people
                )
                title = "Development Git server"
                self.finish(f"<!doctype html><title>{title}</title><h1>{title}</h1><p>Allow it as</p><ul>{links}</ul>")
                return
            code = secrets.token_hex(10)
            codes[code] = person
            self.redirect(callback_url + "?" + urlencode({"code": code, "state": state}))

    class Token(Handler):
        def post(self):
            asked = json.loads(self.request.body)
            if (asked.get("client_id"), asked.get("client_secret")) != (CLIENT_ID, CLIENT_SECRET):
                self.finish({"error": "incorrect_client_credentials"})  # GitHub says so with status 200
            elif asked.get("grant_type") == "refresh_token":
                person = renewals.pop(asked.get("refresh_token"), None)
                self.finish(new_tokens(person) if person else {"error": "bad_refresh_token"})
            else:
                person = codes.pop(asked.get("code"), None)
                self.finish(new_tokens(person) if person else {"error": "bad_verification_code"})

    class User(Handler):
        def get(self):
            person = person_of(self.request.headers.get("Authorization", "").removeprefix("Bearer "))
            if not person:
                raise web.HTTPError(401)
            number = people.index(person) + 1 if person in people else 0
            self.finish({"login": f"{person}-dev", "id": number, "name": person.title(), "email": None})

    class Repository(Handler):
        def get(self, name):
            if not person_of(self.request.headers.get("Authorization", "").removeprefix("Bearer ")):
                raise web.HTTPError(401)
            if name not in REPOSITORIES:
                raise web.HTTPError(404)
            self.finish({"full_name": name, "private": not REPOSITORIES[name]})

    class App(Handler):
        """Checks a token of the app, or takes back what a person allowed."""

        def prepare(self):
            if self.basic() != (CLIENT_ID, CLIENT_SECRET):
                raise web.HTTPError(401)

        def post(self, action):
            if json.loads(self.request.body).get("access_token") not in tokens:
                raise web.HTTPError(404)
            self.finish({})

        def delete(self, action):
            person = person_of(json.loads(self.request.body)["access_token"])
            for token in [token for token, (owner, _) in tokens.items() if owner == person]:
                del tokens[token]
            for renewal in [renewal for renewal, owner in renewals.items() if owner == person]:
                del renewals[renewal]
            self.set_status(204)

    class Git(Handler):
        def allow(self, name, service):
            person = person_of(self.basic()[1])
            if not person and not (REPOSITORIES.get(name) and service == "git-upload-pack"):
                self.set_status(401)
                self.set_header("WWW-Authenticate", 'Basic realm="GitHub"')
                self.finish()
            elif name not in REPOSITORIES or service not in ("git-upload-pack", "git-receive-pack"):
                self.set_status(404)
                self.finish("Repository not found.")
            else:
                return True
            return False

        def run(self, name, service, *more, data=None) -> bytes:
            environment = {"GIT_PROTOCOL": self.request.headers.get("Git-Protocol", ""), "PATH": "/usr/bin:/bin"}
            command = [git, service.removeprefix("git-"), "--stateless-rpc", *more, str(folder / f"{name}.git")]
            return subprocess.run(command, input=data, env=environment, capture_output=True).stdout

        def get(self, name):
            service = self.get_query_argument("service", "")
            if self.allow(name, service):
                self.set_header("Content-Type", f"application/x-{service}-advertisement")
                first = f"# service={service}\n"
                refs = self.run(name, service, "--advertise-refs")
                self.finish(f"{len(first) + 4:04x}{first}0000".encode() + refs)

        def post(self, name, service):
            if self.allow(name, service):
                data = self.request.body
                if self.request.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                self.set_header("Content-Type", f"application/x-{service}-result")
                self.finish(self.run(name, service, data=data))

    class Listing(Git):
        def post(self, name):
            raise web.HTTPError(405)

    repository = "([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)"
    return web.Application(
        [
            ("/login/oauth/authorize", Authorize),
            ("/login/oauth/access_token", Token),
            ("/api/v3/user", User),
            (f"/api/v3/repos/{repository}", Repository),
            (f"/api/v3/applications/{CLIENT_ID}/(token|grant)", App),
            (rf"/{repository}(?:\.git)?/info/refs", Listing),
            (rf"/{repository}(?:\.git)?/(git-upload-pack|git-receive-pack)", Git),
        ]
    )


def serve(url: str, folder: Path, callback_url: str, people: list[str], git: str = "git"):
    parts = urlsplit(url)
    if parts.hostname != "127.0.0.1":
        raise SystemExit("The development Git server only listens on 127.0.0.1.")
    return make_app(folder, callback_url, people, git).listen(parts.port, address="127.0.0.1")
