"""OIDC sign-in where team membership comes only from IdP claims."""

import asyncio
from contextvars import ContextVar
from weakref import WeakValueDictionary

from jupyterhub.utils import maybe_future
from oauthenticator.generic import GenericOAuthenticator
from tornado import web
from tornado.httpclient import HTTPClientError
from tornado.ioloop import PeriodicCallback
from traitlets import Callable, Float, Instance, Set, Unicode

from .claims import CLAIM_GROUP, EntitlementRules, as_list
from .launch import has_write_role
from .recheck import AccessRecheck, stop_long_sessions

# Set while a sign-in is being refreshed. It collects failures that say nothing about the person.
_outages: ContextVar[list | None] = ContextVar("outages", default=None)


class SignInUnavailable(web.HTTPError):
    """The sign-in service can't be reached or isn't working, so nobody's access can be confirmed or refused."""

    def __init__(self):
        super().__init__(503, "The sign-in service isn't answering, so your access can't be checked.")
        self.jupyterhub_message = (
            "The sign-in service isn't answering, so new sessions can't start. Try again in a few minutes."
        )


def _is_refusal(error: Exception) -> bool:
    """Whether the sign-in service answered and turned the request down."""
    if isinstance(error, HTTPClientError):
        return 400 <= error.code < 500 and error.code not in (408, 429)
    return isinstance(error, web.HTTPError) and error.status_code == 403


class StatsforgeAuthenticator(GenericOAuthenticator):
    entitlements_claim = Unicode("entitlements", config=True, help="Claim that lists entitlements.")
    entitlements = Instance(EntitlementRules, args=(), config=True, help="How entitlements name team roles.")
    data_claims = Set(config=True, help="Entries in the entitlements claim that data rules mention.")
    expired_sign_in_hours = Float(
        24, min=0, config=True, help="How long sessions keep running once the IdP refuses their owner's sign-in."
    )

    longest_session = Callable(lambda team: 0, config=True, help="Hours a team's sessions may run. 0 is no limit.")
    read_client_secret = Callable(config=True, help="Returns the client secret, read again for each sign-in.")

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._stopping = set()
        self._refreshing = WeakValueDictionary()

    def get_handlers(self, app):
        # JupyterHub has no startup hook for an authenticator. This runs once, inside its event loop.
        if self.auth_refresh_age:
            recheck = AccessRecheck(self, app.users)
            seconds = max(1, min(30, self.auth_refresh_age))
            self._timer = PeriodicCallback(recheck.run, seconds * 1000)
            self._timer.start()
        self._clock = PeriodicCallback(lambda: stop_long_sessions(self, app.users, self.longest_session), 60_000)
        self._clock.start()
        return super().get_handlers(app)

    async def get_user_groups(self, auth_state):
        claims = auth_state.get(self.user_auth_state_key) or {}
        entries = claims.get(self.entitlements_claim)
        found = self.entitlements.parse(entries)
        if not found:
            return set()  # a claim for a data rule alone doesn't let anyone sign in
        # Each team appears twice: once for belonging, and once with the role.
        teams = {name for item in found for name in (item.key, f"{item.key}:{item.role}")}
        return teams | {CLAIM_GROUP + entry for entry in as_list(entries) if entry in self.data_claims}

    async def check_allowed(self, username, auth_model):
        if auth_model is None:
            return True
        return bool(auth_model.get("groups"))

    async def authenticate(self, handler, data=None, **kwargs):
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

    async def _refresh(self, user, handler, **kwargs):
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
        return await self._noting_outages(super().get_token_info(handler, params))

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
                self.stop_session(user, name)
            # Folders are attached at launch, so a session that can write has to stop to lose that. One that
            # doesn't say what it can do is treated as if it can write.
            elif getattr(spawner, "can_write", None) is not False and not has_write_role(team, groups):
                self.log.warning("Stopping a session: %s can no longer write to %s", user.name, team)
                self.stop_session(user, name)

    def stop_session(self, user, name):
        task = asyncio.ensure_future(user.stop(name))
        self._stopping.add(task)
        task.add_done_callback(self._stopping.discard)
