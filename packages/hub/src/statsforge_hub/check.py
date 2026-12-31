"""Find mistakes in the settings and secrets before a deployment, instead of while people wait.

    python -m statsforge_hub.check                  the settings file only, such as in a pipeline
    python -m statsforge_hub.check hub              also the hub's secrets
    python -m statsforge_hub.check hub --connect    also its database and the sign-in service

``hub``, ``gateway`` and ``packages`` each look only at that container's own secrets. Nothing is changed.
"""

import argparse
import json
import os
import sys
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

from . import certificates
from .secretfiles import SecretError, SecretFiles
from .settings import Settings, load_settings

PARTS = ("hub", "gateway", "packages")


class Problem(Exception):
    pass


def check(settings: Settings, part: str | None, connect: bool) -> Iterator[tuple[str, str | None]]:
    """What was looked at, and what is wrong with it, if anything is."""
    yield from _run([("the settings", lambda: _deployable(settings))])
    if part:
        secrets = SecretFiles.from_environment()
        yield from _run({"hub": _hub, "gateway": _gateway, "packages": _packages}[part](settings, secrets, connect))


def _run(steps) -> Iterator[tuple[str, str | None]]:
    for name, look in steps:
        try:
            look()
        except (Problem, SecretError) as error:
            yield name, str(error)
        else:
            yield name, None


def _deployable(settings: Settings):
    if not settings.oidc.get("client_id") or not (settings.oidc.get("server_url") or settings.oidc.get("token_url")):
        raise Problem("Set client_id and server_url under [oidc].")
    if not settings.hub["database_url"]:
        raise Problem("Set hub.database_url.")
    if not settings.data.get("database_read_url"):
        raise Problem("Set data.database_read_url.")
    if settings.hub.get("spawner", "local") == "kubernetes":
        address = urlsplit(settings.hub.get("public_url", ""))
        if address.scheme != "https" and address.hostname not in ("127.0.0.1", "localhost"):
            raise Problem("hub.public_url has to start with https://, because people send their sign-in there.")
        if settings.hub.get("allow_insecure_local_sessions"):
            raise Problem("Remove hub.allow_insecure_local_sessions. It's only for development.")
        if wrong := certificates.wrong_addresses(settings):
            raise Problem(f"Change {' and '.join(wrong)} to start with https://. Connections are encrypted.")


def _hub(settings: Settings, secrets: SecretFiles, connect: bool):
    from .job_access import JOB_SECRETS, job_secret  # its packages are only installed where the hub runs

    def cookie():
        try:
            bytes.fromhex(secrets.get("cookie-secret"))
        except ValueError:
            raise Problem("It isn't hexadecimal. Make one with `openssl rand -hex 32`.") from None

    def keys():
        from jupyterhub.crypto import _validate_key

        for number, key in enumerate(secrets.lines("crypt-keys"), start=1):
            try:
                _validate_key(key)
            except ValueError:
                raise Problem(f"Line {number} isn't a key. Make one with `openssl rand -hex 32`.") from None

    for name in ("hub-database-password", "oidc-client-secret", "proxy-token", "gateway-token"):
        yield f"the secret {name}", lambda name=name: secrets.get(name)
    if folder := os.environ.get("STATSFORGE_AUTHORITIES"):
        yield "the certificate authorities", lambda: _authorities(folder)
    yield "the secret cookie-secret", cookie
    yield "the secret crypt-keys", keys
    ours = SecretFiles(os.environ.get(JOB_SECRETS, "/etc/statsforge-jobs"))
    teams = [team for org in settings.organizations.values() for team in org.teams.values() if team.jobs]
    for team in teams:
        yield f"the secret for the jobs of {team.key}", lambda team=team: ours.get(job_secret(team))
    for server in settings.git_servers.values():
        if server.client_id:
            yield f"the secret {server.secret}", lambda server=server: secrets.get(server.secret)
            if connect:
                yield f"the GitHub App for {server.url}", lambda server=server: _git_app(server, secrets)
    if settings.email and settings.email.username:
        yield "the secret email-password", lambda: secrets.get("email-password")
    from .job_alerts import channel_secrets

    for channel in settings.channels.values():
        if channel.needs_secret:
            yield (
                f"the secret for the channel {channel.name}",
                lambda one=channel: _channel(one, channel_secrets()),
            )
    if connect:
        if settings.email:
            yield "the mail server", lambda: _mail(settings.email, secrets)
        yield "the hub's database", lambda: _hub_database(settings, secrets)
        if address := settings.oidc.get("server_url"):
            yield "the sign-in service", lambda: _sign_in(address)
        for team in teams:
            yield f"the job account of {team.key}", lambda team=team: _job_account(settings, team, ours)


def _authorities(folder: str):
    try:
        for name in (certificates.APPLICATION, certificates.SESSIONS):
            left = certificates.days_left(certificates.Authority(folder, name).certificate)
            if left < certificates.DAYS:
                raise Problem(f"{name} expires in {left} days. Replace both. See docs/guides/encryption.md.")
    except certificates.CertificateError as error:
        raise Problem(str(error)) from None


def _hub_database(settings: Settings, secrets: SecretFiles):
    from sqlalchemy.exc import OperationalError

    from . import database
    from .dburl import HubDatabaseError, check_schema

    try:
        url = database.hub_address(settings, secrets)
        check_schema(url, settings.hub["db_schema"])
        with database.alone(url) as connection:
            found = database.status(connection)
    except HubDatabaseError as error:
        raise Problem(str(error)) from None
    except OperationalError as error:
        raise Problem(f"It isn't answering, or refused the sign-in: {str(error.orig).strip()}") from None
    if not found.known:
        raise Problem(str(found))
    print(found)


def _sign_in(address: str):
    if "/.well-known/" not in address:
        address = address.rstrip("/") + "/.well-known/openid-configuration"
    try:
        with urllib.request.urlopen(address, timeout=15) as answer:  # noqa: S310
            about = json.load(answer)
    except (OSError, ValueError) as error:
        raise Problem(f"Its description at {address} can't be read: {error}") from None
    if not isinstance(about, dict) or not about.get("token_endpoint"):
        raise Problem(f"{address} doesn't describe a sign-in service.")


def _channel(channel, secrets: SecretFiles):
    from .settings import safe_address

    secret = secrets.get(channel.name)
    if channel.kind != "api" and not safe_address(secret):
        raise Problem("It has to be the whole address that Teams or Slack gave you, starting with https://.")


def _mail(email, secrets: SecretFiles):
    """Connects and signs in, but sends nothing."""
    import smtplib

    from .job_alerts import connect

    try:
        with connect(email, lambda: secrets.get("email-password")) as server:
            server.noop()
    except (OSError, smtplib.SMTPException) as error:
        raise Problem(f"{email.server}:{email.port} can't be used: {error}") from None


def _job_account(settings: Settings, team, secrets: SecretFiles):
    """Sign in as the scheduler would, because only the identity provider knows what the account is entitled to."""
    import asyncio

    from .auth import SignInUnavailable, StatsforgeAuthenticator, sign_in_options
    from .job_access import JobAccessRefused, job_secret

    async def ask():
        authenticator = StatsforgeAuthenticator(**sign_in_options(settings))
        authenticator.read_job_secret = lambda team: secrets.get(job_secret(team))
        return await authenticator.job_groups(team)

    try:
        groups = asyncio.run(ask())
    except SignInUnavailable:
        raise Problem("The sign-in service isn't answering, or its answer can't be used.") from None
    except JobAccessRefused as error:
        raise Problem(str(error)) from None
    if not groups:
        raise Problem("Its token has no entitlement for the team.")


def _git_app(server, secrets: SecretFiles):
    from .git_accounts import GitUnavailable, client_works

    try:
        if not client_works(server, secrets.get(server.secret)):
            raise Problem(f"{server.url} doesn't accept its client ID and secret.")
    except GitUnavailable:
        raise Problem(f"{server.url} isn't answering.") from None


def _gateway(settings: Settings, secrets: SecretFiles, connect: bool):
    yield "the secret gateway-token", lambda: secrets.get("gateway-token")
    for kind in ("read", "write"):
        address, name = settings.data.get(f"database_{kind}_url"), f"database-{kind}-password"
        if not address:
            continue
        yield f"the secret {name}", lambda name=name: secrets.get(name)
        if connect:
            yield f"the {kind} role", lambda address=address, name=name: _signs_in(address, secrets.get(name))
    if settings.object_storage:
        for name in ("object-storage-access-key", "object-storage-secret-key"):
            yield f"the secret {name}", lambda name=name: secrets.get(name)


def _signs_in(address: str, password: str):
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import OperationalError

    engine = create_engine(make_url(address).set(drivername="postgresql+psycopg2", password=password))
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except OperationalError as error:
        raise Problem(f"The database isn't answering, or refused the sign-in: {str(error.orig).strip()}") from None
    finally:
        engine.dispose()


def _packages(settings: Settings, secrets: SecretFiles, connect: bool):
    yield "the secret gateway-token", lambda: secrets.get("gateway-token")
    shared = SecretFiles(os.environ.get("STATSFORGE_SOURCE_SECRETS", "/etc/statsforge-sources"))
    for source in settings.sources.values():
        if source.sign_in == "shared":
            yield f"the password for {source.name}", lambda name=source.name: shared.get(name)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m statsforge_hub.check", description="Look for mistakes first.")
    parser.add_argument("part", nargs="?", choices=PARTS, help="also check this container's secrets")
    parser.add_argument("--connect", action="store_true", help="also try the services that it uses")
    options = parser.parse_args(argv)
    if options.connect and options.part not in ("hub", "gateway"):
        parser.error("--connect needs hub or gateway")
    path = Path(os.environ.get("STATSFORGE_SETTINGS", "statsforge.toml"))
    try:
        settings = load_settings(path)
    except FileNotFoundError:
        print(f"There is no settings file at {path}.", file=sys.stderr)
        return 1
    except ValueError as error:  # also a file that isn't TOML
        print(f"Problem with the settings: {error}", file=sys.stderr)
        return 1
    wrong = 0
    try:
        for name, problem in check(settings, options.part, options.connect):
            if problem:
                wrong += 1
                print(f"Problem with {name}: {problem}", file=sys.stderr, flush=True)
            else:
                print(f"Checked {name}", flush=True)
    except SecretError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"{wrong} to fix" if wrong else "No problems found")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
