"""Run a job from a company's own scheduler, such as Autosys. It waits, and its exit code says how the job went.

This uses only Python itself, so it can go on a utility server that has nothing else of Statsforge.
"""

import base64
import contextlib
import json
import os
import signal
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

SUCCEEDED, FAILED, REFUSED, AWAY, TOO_LONG = 0, 1, 3, 4, 5
PATIENCE = 600  # seconds to keep trying while Statsforge restarts


class Refused(Exception):
    """Statsforge said no, and asking again won't change that."""


class Away(Exception):
    """Nobody answered for a long time."""


class Statsforge:
    def __init__(self, url: str, team: str, client: str, secret: str, token_url: str = "", ca_file: str = "", every=5):
        parts = urllib.parse.urlsplit(url)
        for address in filter(None, (url, token_url)):
            one = urllib.parse.urlsplit(address)
            if one.scheme != "https" and one.hostname not in ("127.0.0.1", "localhost"):
                raise Refused(f"{address} has to start with https://, because a secret is sent there.")
        if parts.query or team.count("/") != 1:
            raise Refused("Name the team as organization/team, such as retail-banking/fraud-analytics.")
        self.base = f"{url.rstrip('/')}/hub/api/statsforge/teams/{urllib.parse.quote(team)}"
        self.client, self.secret, self.token_url, self.every = client, secret, token_url, every
        self._token, self._token_until, self.patience = "", 0.0, PATIENCE
        self._opener = urllib.request.build_opener(
            _NoRedirects, urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=ca_file or None))
        )

    def _sign_in(self) -> str:
        pair = f"{self.client}:{self.secret}"
        if not self.token_url:
            return "Basic " + base64.b64encode(pair.encode()).decode()
        if time.monotonic() > self._token_until:
            body = {"grant_type": "client_credentials", "client_id": self.client, "client_secret": self.secret}
            answer = self._open("POST", self.token_url, urllib.parse.urlencode(body).encode(), {})
            self._token = answer["access_token"]
            self._token_until = time.monotonic() + max(0, float(answer.get("expires_in", 60)) - 30)
        return f"Bearer {self._token}"

    def _open(self, method: str, url: str, body: bytes | None, headers: dict) -> dict:
        wanted = urllib.request.Request(url, body, headers, method=method)  # noqa: S310
        with self._opener.open(wanted, timeout=60) as answer:
            return json.load(answer)

    def ask(self, method: str, path: str, body: dict | None = None) -> dict:
        """Tries again while nobody answers, because a restart of Statsforge shouldn't fail a chain of jobs."""
        ends = time.monotonic() + self.patience
        content = None if body is None else json.dumps(body).encode()
        while True:
            try:
                headers = {"Authorization": self._sign_in(), "Content-Type": "application/json"}
                return self._open(method, self.base + path, content, headers)
            except urllib.error.HTTPError as error:
                if error.code < 500 and error.code not in (408, 429):
                    raise Refused(_message(error)) from None
                problem = f"it answered {error.code}"
            except (OSError, ValueError) as error:
                problem = str(getattr(error, "reason", error))
            if time.monotonic() > ends:
                raise Away(f"Statsforge isn't answering: {problem}")
            time.sleep(self.every)

    def start(self, job: str, due: str = "", followers: bool = False) -> str:
        body = {"key": uuid.uuid4().hex, "due": due, "followers": followers}
        return self.ask("POST", f"/jobs/{urllib.parse.quote(job, safe='')}/run", body)["id"]

    def follow(self, run: str, hours: float = 0) -> dict:
        ends = time.monotonic() + hours * 3600 if hours else None
        while not (found := self.ask("GET", f"/runs/{run}"))["done"]:
            if ends and time.monotonic() > ends:
                raise TimeoutError
            time.sleep(self.every)
        return found

    def stop(self, run: str):
        self.ask("DELETE", f"/runs/{run}")


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Another address would get the secret too."""

    def redirect_request(self, *_):
        return None


def _message(error: urllib.error.HTTPError) -> str:
    try:
        found = json.load(error)
        return found.get("message") or found["error"]
    except (ValueError, KeyError, AttributeError):
        return f"it answered {error.code}"


def add_connection(parser):
    """The options for every command that asks Statsforge for something."""
    parser.add_argument("--url", default=os.environ.get("STATSFORGE_URL"), help="or set STATSFORGE_URL")
    parser.add_argument(
        "--client-id", default=os.environ.get("STATSFORGE_CLIENT_ID"), help="or set STATSFORGE_CLIENT_ID"
    )
    parser.add_argument("--secret-file", type=Path, help="holds the client secret; or set STATSFORGE_CLIENT_SECRET")
    parser.add_argument(
        "--token-url",
        default=os.environ.get("STATSFORGE_TOKEN_URL", ""),
        help="get a token here first, so that Statsforge never sees the secret; or set STATSFORGE_TOKEN_URL",
    )
    parser.add_argument("--ca-file", default="", help="your company's own certificate authority")


def connect(args) -> Statsforge:
    try:
        secret = args.secret_file.read_text(encoding="utf-8").strip() if args.secret_file else ""
    except OSError as error:
        raise Refused(f"{args.secret_file} can't be read: {error.strerror}") from None
    secret = secret or os.environ.get("STATSFORGE_CLIENT_SECRET", "")
    if not (args.url and args.client_id and secret):
        raise Refused("set --url, --client-id and --secret-file, or their variables")
    return Statsforge(args.url, args.team, args.client_id, secret, args.token_url, args.ca_file)


def add_options(parser):
    parser.add_argument("team", help="organization/team, such as retail-banking/fraud-analytics")
    parser.add_argument("job")
    add_connection(parser)
    parser.add_argument("--due", default="", help="the time that the run is for, such as 2026-12-30T17:00:00-06:00")
    parser.add_argument("--followers", action="store_true", help="also start the jobs that come after it")
    parser.add_argument("--no-wait", action="store_true", help="print the run's ID and don't wait for it")
    parser.add_argument("--hours", type=float, default=0, help="stop the run if it isn't done after this long")


def run(args) -> int:
    def say(text):
        print(text, flush=True)

    started = None

    def ended(number, _):
        raise KeyboardInterrupt(number)  # a scheduler that stops this wants the job to stop too

    before = signal.signal(signal.SIGTERM, ended)
    try:
        there = connect(args)
        started = there.start(args.job, args.due, args.followers)
        if args.no_wait:
            say(started)
            return SUCCEEDED
        say(f"Started {args.job} as run {started}")
        try:
            found = there.follow(started, args.hours)
        except TimeoutError:
            there.stop(started)
            print(f"statsforge: stopped it after {args.hours:g} hours", file=sys.stderr)
            return TOO_LONG
        say((found["hidden"] or found["log"]).rstrip("\n"))
        say(f"[{found['state']}] {found['reason']}".rstrip())
        return SUCCEEDED if found["state"] == "succeeded" else FAILED
    except KeyboardInterrupt as error:
        if started and not args.no_wait:
            there.patience = 5  # whoever ends this command won't wait long for it
            with contextlib.suppress(Refused, Away):  # it may have ended by itself
                there.stop(started)
                print("statsforge: stopped the run", file=sys.stderr)
        return 128 + (error.args[0] if error.args else signal.SIGINT)
    except Refused as error:
        print(f"statsforge: {error}", file=sys.stderr)
        return REFUSED
    except Away as error:
        print(f"statsforge: {error}", file=sys.stderr)
        return AWAY
    finally:
        signal.signal(signal.SIGTERM, before)
