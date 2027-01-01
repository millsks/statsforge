"""OIDC sign-in where team membership comes only from IdP claims."""

import asyncio
import contextlib
import json
from contextvars import ContextVar
from weakref import WeakValueDictionary

from jupyterhub.utils import maybe_future
from oauthenticator.generic import GenericOAuthenticator
from oauthenticator.oauth2 import OAuthLoginHandler, OAuthLogoutHandler
from tornado import web
from tornado.httpclient import AsyncHTTPClient, HTTPClientError
from tornado.ioloop import PeriodicCallback
from traitlets import Any, Callable, Enum, Float, Instance, List, Set, Unicode, default

from . import audit
from .claims import CLAIM_GROUP, PLATFORM_GROUP, VIEWER, EntitlementRules, as_list
from .job_access import JobAccessRefused, JobSignIn, account_team, groups_for, is_account, refused
from .launch import has_write_role
from .recheck import AccessRecheck, stop_long_sessions
from .secretfiles import SecretError
from .settings import TOKEN_AUTH_METHODS

SIGN_IN_AT_ONCE = 100  # requests to the sign-in service
ADDRESSES = {
    "authorize_url": "authorization_endpoint",
    "token_url": "token_endpoint",
    "userdata_url": "userinfo_endpoint",
}

# Set while a sign-in is being refreshed. It collects failures that say nothing about the person.
_outages: ContextVar[list | None] = ContextVar("outages", default=None)
# Who the sign-in service says is signing in. JupyterHub asks in a task of its own, which can only fill what is there.
_asked_as: ContextVar[list | None] = ContextVar("asked_as", default=None)


class SignInUnavailable(web.HTTPError):
    """The sign-in service can't be reached or isn't working, so nobody's access can be confirmed or refused."""

    def __init__(self):
        super().__init__(503, "The sign-in service isn't answering, so your access can't be checked.")
        self.jupyterhub_message = (
            "The sign-in service isn't answering, so new sessions can't start. Try again in a few minutes."
        )


class ClientRefused(SignInUnavailable):
    """The sign-in service doesn't accept the hub itself, which says nothing about the person."""

    def __init__(self):
        super().__init__()
        self.jupyterhub_message = "The sign-in service doesn't accept this copy of Statsforge. Tell an administrator."


def _refuses_the_client(error: HTTPClientError) -> bool:
    try:
        reason = json.loads(error.response.body)["error"]
    except AttributeError, KeyError, TypeError, ValueError:
        return error.code == 401
    return reason == "invalid_client"


def _is_refusal(error: Exception) -> bool:
    """Whether the sign-in service answered and turned the request down."""
    if isinstance(error, HTTPClientError):
        return 400 <= error.code < 500 and error.code not in (408, 429)
    return isinstance(error, web.HTTPError) and error.status_code == 403


def _is_text(value) -> bool:
    return isinstance(value, str)


def claim_options(settings) -> dict:
    """How to read someone's claims, which can change without a restart."""
    return {
        "entitlements": settings.entitlements,
        "platform_entitlements": set(settings.platform_entitlements),
        "data_claims": {claim for rule in settings.rules for claim in rule.claims},
    }


def sign_in_options(settings) -> dict:
    """What the settings file says about the sign-in service. The check before a deployment uses the same."""
    oidc = settings.oidc
    return {
        "server_url": oidc.get("server_url", ""),
        "authorize_url": oidc.get("authorize_url", ""),
        "token_url": oidc.get("token_url", ""),
        "userdata_url": oidc.get("userinfo_url", ""),
        "jwks_url": oidc.get("jwks_url", ""),
        "issuer": oidc.get("issuer", ""),
        "token_auth_method": oidc.get("token_auth_method", ""),
        "entitlements_claim": oidc.get("entitlements_claim", "entitlements"),
        **claim_options(settings),
        "job_scopes": oidc.get("job_scopes", []),
        "job_audience": oidc.get("job_audience", ""),
    }


class LogoutHandler(OAuthLogoutHandler):
    async def default_handle_logout(self):
        if user := self.current_user:
            audit.begin(self.request.headers.get("traceparent"))
            audit.write("sign-out", user.name, address=self.request.remote_ip or "")
        await super().default_handle_logout()


class LoginHandler(OAuthLoginHandler):
    async def get(self):
        await self.authenticator.find_addresses()
        super().get()


class StatsforgeAuthenticator(GenericOAuthenticator):
    login_handler = LoginHandler
    logout_handler = LogoutHandler

    server_url = Unicode(
        config=True, help="Where the sign-in service describes itself. Its other addresses come from there."
    )
    token_auth_method = Enum(
        ["", *TOKEN_AUTH_METHODS],
        "",
        config=True,
        help="How the hub sends its secret. If empty, the sign-in service's own description decides.",
    )
    entitlements_claim = Unicode("entitlements", config=True, help="Claim that lists entitlements.")
    entitlements = Instance(EntitlementRules, args=(), config=True, help="How entitlements name team roles.")
    platform_entitlements = Set(config=True, help="Entries that make someone an administrator of the platform.")
    data_claims = Set(config=True, help="Entries in the entitlements claim that data rules mention.")
    expired_sign_in_hours = Float(
        24, min=0, config=True, help="How long sessions keep running once the IdP refuses their owner's sign-in."
    )

    longest_session = Callable(lambda team: 0, config=True, help="Hours a team's sessions may run. 0 is no limit.")
    when_ready = Callable(
        lambda app: [], config=True, help="Called once in the hub's event loop. Returns web handlers."
    )
    jwks_url = Unicode(config=True, help="Where the sign-in service lists its signing keys.")
    issuer = Unicode(config=True, help="What the sign-in service calls itself in a token.")
    settings = Any(config=True, help="Statsforge's own settings, for the accounts that jobs run as.")
    job_scopes = List(config=True, help="Scopes to ask for when the hub signs in for a job.")
    job_audience = Unicode(config=True, help="Who a job's token has to be for. If empty, that isn't checked.")
    read_job_secret = Callable(config=True, help="Returns the client secret of a team's job account.")
    job_access_seen = Callable(lambda team, groups: None, config=True, help="Told what a job account may reach now.")
    read_client_secret = Callable(config=True, help="Returns the client secret, read again for each sign-in.")

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._stopping = set()
        self._refreshing = WeakValueDictionary()
        self._finding, self._found = asyncio.Lock(), False
        self.basic_auth = self.token_auth_method == "client_secret_basic"
        self._job_sign_in = JobSignIn(
            self.httpfetch, lambda team: self.read_job_secret(team), self.job_scopes, self.job_audience
        )

    @default("http_client")
    def _default_http_client(self):
        """Tornado's own asks 10 questions at a time. A recheck can need those, and then people who sign in wait."""
        return AsyncHTTPClient(force_instance=True, max_clients=SIGN_IN_AT_ONCE)

    def get_handlers(self, app):
        # JupyterHub has no startup hook for an authenticator. This runs once, inside its event loop.
        if self.auth_refresh_age:
            recheck = AccessRecheck(self, app.users)
            seconds = max(1, min(30, self.auth_refresh_age))
            self._timer = PeriodicCallback(recheck.run, seconds * 1000)
            self._timer.start()
        self._clock = PeriodicCallback(lambda: stop_long_sessions(self, app.users, self.longest_session), 60_000)
        self._clock.start()
        self._first_look = asyncio.ensure_future(self._look_early())
        return [*super().get_handlers(app), *self.when_ready(app)]

    def use(self, old, new, users):
        """New settings. If claims are read in another way now, everyone's are looked at again soon."""
        options = claim_options(new)
        if old.oidc == new.oidc and options["data_claims"] == claim_options(old)["data_claims"]:
            return
        for name, value in options.items():
            setattr(self, name, value)
        for user in list(users.values()):
            user._auth_refreshed = None

    async def _look_early(self):
        """So that a wrong address is in the log at the start, before anyone needs it."""
        with contextlib.suppress(SignInUnavailable):
            await self.find_addresses()

    async def find_addresses(self):
        """Ask the sign-in service for its addresses, once. Until that works, nobody can sign in, but the hub runs.

        Addresses from the settings file are kept.
        """
        async with self._finding:
            if self._found or not self.server_url:
                return
            address = self.server_url
            if "/.well-known/" not in address:
                address = address.rstrip("/") + "/.well-known/openid-configuration"
            try:
                about = await self.httpfetch(address, "Finding the sign-in addresses")
                found = {
                    name: self._checked(about, field) for name, field in ADDRESSES.items() if not getattr(self, name)
                }
                methods = about.get("token_endpoint_auth_methods_supported") or []
            except Exception as error:
                self.log.error("The sign-in service's description at %s can't be used: %s", address, error)
                raise SignInUnavailable from error
            for name, value in found.items():
                setattr(self, name, value)
            self.issuer = self.issuer or str(about.get("issuer") or "")
            if not self.jwks_url and about.get("jwks_uri"):
                with contextlib.suppress(ValueError):  # only jobs need it, so people can still sign in
                    self.jwks_url = self._checked(about, "jwks_uri")
            if not self.token_auth_method:
                # The request body is the safer guess, because an ID or secret with special characters works there.
                self.basic_auth = "client_secret_post" not in methods and "client_secret_basic" in methods
            self._found = True
            how = "a header" if self.basic_auth else "the request body"
            self.log.info("Found the sign-in service at %s. The hub sends its secret in %s.", address, how)

    def _checked(self, about: dict, field: str) -> str:
        value = about.get(field)
        if not isinstance(value, str) or not value.startswith(("https://", "http://")):
            raise ValueError(f"it has no {field}")
        if self.server_url.startswith("https://") and not value.startswith("https://"):
            raise ValueError(f"its {field} doesn't use https")
        return value

    async def get_user_groups(self, auth_state):
        claims = auth_state.get(self.user_auth_state_key) or {}
        entries = claims.get(self.entitlements_claim)
        found = self.entitlements.parse(entries)
        platform = {PLATFORM_GROUP} if self.platform_entitlements & set(filter(_is_text, as_list(entries))) else set()
        if not found:
            return platform  # a claim for a data rule alone doesn't let anyone sign in
        # Each team appears twice: once for belonging, and once with the role. A viewer doesn't belong.
        teams = {f"{item.key}:{item.role}" for item in found} | {item.key for item in found if item.role != VIEWER}
        return platform | teams | {CLAIM_GROUP + entry for entry in as_list(entries) if entry in self.data_claims}

    async def get_authenticated_user(self, handler, data):
        """Every sign-in goes through here. This only writes down how it went."""
        audit.begin(handler.request.headers.get("traceparent"))
        asked_as = []
        _asked_as.set(asked_as)
        address = handler.request.remote_ip or ""

        def name() -> str:
            return asked_as[-1] if asked_as else ""

        try:
            found = await super().get_authenticated_user(handler, data)
        except Exception as error:
            result = audit.REFUSED if getattr(error, "status_code", 0) in (401, 403) else audit.FAILED
            problem = getattr(error, "log_message", "") or type(error).__name__
            audit.write("sign-in", name(), address=address, result=result, reason=problem)
            handler.audited = True
            raise
        if found:
            audit.write("sign-in", found["name"], address=address)
        else:
            problem = "No team in Statsforge fits this person's entitlements." if name() else "Not accepted."
            audit.write("sign-in", name(), address=address, result=audit.REFUSED, reason=problem)
            handler.audited = True
        return found

    async def check_allowed(self, username, auth_model):
        if (asked_as := _asked_as.get()) is not None:
            asked_as.append(username)
        if is_account(username):
            self.log.warning("Refused a sign-in: %r is a name that only jobs can have", username)
            return False
        if auth_model is None:
            return True
        return bool(auth_model.get("groups"))

    async def authenticate(self, handler, data=None, **kwargs):
        await self.find_addresses()
        self.client_secret = self.read_client_secret()
        return await super().authenticate(handler, data, **kwargs)

    async def refresh_user(self, user, handler=None, **kwargs):
        """Ask the IdP for current claims. Returns False if it refuses the saved sign-in.

        If the IdP can't say, running sessions stay usable: the hub keeps working with the last known claims, and
        only launches are refused. The timer passes no handler, and gets SignInUnavailable instead.
        """
        try:
            refreshed = await self._refresh(user, handler, **kwargs)
        except SignInUnavailable:
            user.access_unconfirmed = True
            if handler is None:
                raise
            return True
        user.access_unconfirmed = False
        return refreshed

    async def pre_spawn_start(self, user, spawner):
        # The hub refreshed this person's access a moment ago.
        if getattr(user, "access_unconfirmed", False):
            raise SignInUnavailable
        await maybe_future(super().pre_spawn_start(user, spawner))

    async def _refresh_job(self, user, handler):
        """The same as for a person, for the account of a team's jobs."""
        team, problem, groups = account_team(self.settings, user.name), "", set()
        if team is None:
            problem = "The team has no job account any more."
        else:
            try:
                groups = await self.job_groups(team)
                problem = "" if groups else "The team's job account has no entitlement for the team."
            except JobAccessRefused as error:
                problem = str(error)
        self._stop_revoked_sessions(user, groups)
        if problem:
            self.log.warning("%s can't be used: %s", user.name, problem)
            if handler is not None:  # a launch, which can say why
                error = web.HTTPError(403, problem)
                error.jupyterhub_message = problem
                raise error
        return {"name": user.name, "groups": groups, "auth_state": None}

    async def job_groups(self, team) -> set[str]:
        """What the team's job account may reach now. Raises SignInUnavailable if the service can't say."""
        await self.find_addresses()
        try:
            entries = await self._job_sign_in.entitlements(
                team, self.entitlements_claim, self.token_url, self.jwks_url, self.issuer, bool(self.basic_auth)
            )
        except HTTPClientError as error:
            if refused(error):
                raise JobAccessRefused("The sign-in service refused the team's job account.") from error
            raise SignInUnavailable from error
        except SecretError as error:
            self.log.error("Can't sign in for the jobs of %s: %s", team.key, error)
            raise JobAccessRefused("The hub has no client secret for the team's job account.") from error
        except (OSError, ValueError) as error:
            self.log.error("Can't sign in for the jobs of %s: %s", team.key, error)
            raise SignInUnavailable from error
        groups = groups_for(team, entries, self.entitlements, self.data_claims)
        self.job_access_seen(team, groups)
        return groups

    async def scheduler_groups(self, team, allowed, client="", secret="", token="") -> tuple[str, set[str]]:
        """Which client a company's scheduler or pipeline is, and what it may reach in this team."""
        await self.find_addresses()
        try:
            if token:
                claims = await self._job_sign_in.read(token, self.jwks_url, self.issuer)
                client = claims.get("client_id") or claims.get("azp")
                if client not in allowed:
                    raise JobAccessRefused(f"The team doesn't name {client!r} for this.")
                entries = claims.get(self.entitlements_claim)
            else:
                where = self.entitlements_claim, self.token_url, self.jwks_url, self.issuer, bool(self.basic_auth)
                entries = await self._job_sign_in.sign_in(client, secret, *where)
        except HTTPClientError as error:
            if refused(error):
                raise JobAccessRefused(f"The sign-in service refused {client!r}.") from error
            raise SignInUnavailable from error
        except (OSError, ValueError) as error:
            self.log.error("Can't check a scheduler: %s", error)
            raise SignInUnavailable from error
        return client, groups_for(team, entries, self.entitlements, self.data_claims)

    async def _refresh(self, user, handler, **kwargs):
        if is_account(user.name):
            return await self._refresh_job(user, handler)
        await self.find_addresses()
        self.client_secret = self.read_client_secret()
        # One at a time for each person, because many IdPs accept a refresh token only once.
        lock = self._refreshing.setdefault(user.name, asyncio.Lock())
        async with lock:
            state = await user.get_auth_state()
            if not state or not state.get("token_response"):
                return False
            outages = []
            reset = _outages.set(outages)
            try:
                refreshed = await super().refresh_user(user, handler, **kwargs)
            except Exception as error:
                if outages:
                    raise SignInUnavailable from error
                raise
            finally:
                _outages.reset(reset)
            if not refreshed and outages:
                raise SignInUnavailable
            if isinstance(refreshed, dict):
                await user.save_auth_state(refreshed["auth_state"])
        if isinstance(refreshed, dict):
            self._stop_revoked_sessions(user, set(refreshed.get("groups") or ()))
        return refreshed

    async def get_token_info(self, handler, params):
        async def ask():
            try:
                return await super(StatsforgeAuthenticator, self).get_token_info(handler, params)
            except HTTPClientError as error:
                if not _refuses_the_client(error):
                    raise
                self.log.error(
                    "The sign-in service refused the hub's client ID or secret. Check client_id and token_auth_method "
                    "under [oidc] in the settings file, and the secret called oidc-client-secret."
                )
                raise ClientRefused from error

        return await self._noting_outages(ask())

    async def token_to_user(self, token_info):
        return await self._noting_outages(super().token_to_user(token_info))

    async def _noting_outages(self, request):
        try:
            return await request
        except Exception as error:
            if (outages := _outages.get()) is not None and not _is_refusal(error):
                outages.append(error)
            raise

    def _stop_revoked_sessions(self, user, groups):
        for name, spawner in list(user.spawners.items()):
            team = (spawner.user_options or {}).get("team")
            if not spawner.ready:
                continue
            if team not in groups:
                self.log.warning("Stopping a session: %s no longer belongs to %s", user.name, team)
                self.stop_session(user, name, "They no longer belong to the team.")
            # Folders are attached at launch, so a session that can write has to stop to lose that. One that
            # doesn't say what it can do is treated as if it can write.
            elif getattr(spawner, "can_write", None) is not False and not has_write_role(team, groups):
                self.log.warning("Stopping a session: %s can no longer write to %s", user.name, team)
                self.stop_session(user, name, "They can no longer change the team's data.")

    def stop_session(self, user, name, why: str, by: str = audit.SYSTEM):
        user.spawners[name].stop_reason, user.spawners[name].stopped_by = why, by
        task = asyncio.ensure_future(user.stop(name))
        self._stopping.add(task)
        task.add_done_callback(self._stopping.discard)
