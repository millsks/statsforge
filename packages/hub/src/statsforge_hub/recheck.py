"""Recheck the access of everyone with a running session, whether or not they are doing anything."""

import asyncio
import time
from datetime import UTC, datetime, timedelta

from .job_access import is_account

AT_ONCE = 10


class AccessRecheck:
    def __init__(self, authenticator, users, clock=time.monotonic):
        self.authenticator, self.users, self.clock = authenticator, users, clock
        self.log = authenticator.log
        self._refused_since = {}
        self._next_try = {}
        self._unavailable = False

    async def run(self):
        """Check everyone who is due. Someone the hub checked recently for another reason isn't."""
        now, age = self.clock(), self.authenticator.auth_refresh_age
        running = [user for user in list(self.users.values()) if _sessions(user)]
        ids = {user.id for user in running}
        for remembered in (self._refused_since, self._next_try):
            for gone in set(remembered) - ids:
                del remembered[gone]
        due = [
            user
            for user in running
            if (getattr(user, "access_unconfirmed", False) or now - (user._auth_refreshed or -age) >= age)
            and self._next_try.get(user.id, now) <= now
        ]
        slots = asyncio.Semaphore(AT_ONCE)

        async def check(user):
            async with slots:
                return await self._check(user)

        answered = await asyncio.gather(*(check(user) for user in due))
        if answered and any(answered) == self._unavailable:
            self._unavailable = not self._unavailable
            if self._unavailable:
                self.log.error("The sign-in service isn't answering. Running sessions continue, and checks will retry.")
            else:
                self.log.info("The sign-in service is answering again.")

    async def _check(self, user) -> bool:
        """Returns whether the sign-in service gave an answer."""
        try:
            refreshed = await self.authenticator.refresh_user(user)
        except Exception as error:
            if getattr(error, "status_code", None) == 503:
                return False
            self.log.exception("Couldn't recheck access for %s", user.name)
            return True
        if refreshed:
            user._auth_refreshed = self.clock()
            self._refused_since.pop(user.id, None)
            if isinstance(refreshed, dict):
                user.sync_groups(refreshed["groups"])
        else:
            self._refused(user)
        return True

    def _refused(self, user):
        """The IdP turned down a saved sign-in. It may only have expired, so the sessions get some time."""
        now = self.clock()
        since = self._refused_since.get(user.id)
        if since is None or (user._auth_refreshed or since) > since:
            since = self._refused_since[user.id] = now
            self.log.warning("The IdP refused the saved sign-in of %s, who has a session running", user.name)
        self._next_try[user.id] = now + self.authenticator.auth_refresh_age
        if now - since >= self.authenticator.expired_sign_in_hours * 3600:
            for name in _sessions(user):
                self.log.warning("Stopping a session: %s hasn't signed in again", user.name)
                self.authenticator.stop_session(user, name, "They haven't signed in again.")


def stop_long_sessions(authenticator, users, longest, now=None):
    """Stop sessions that have run for as long as their team allows, or whose team is gone from the settings.

    ``longest`` gives a team's hours. 0 is no limit, and None is no such team.
    """
    now = now or datetime.now(UTC)
    for user in list(users.values()):
        for name in _sessions(user):
            spawner = user.spawners[name]
            hours = longest((spawner.user_options or {}).get("team", ""))
            if hours is None:
                authenticator.log.warning("Stopping a session: the team of %s's is no longer set up", user.name)
                authenticator.stop_session(user, name, "The team is no longer set up.")
                continue
            if is_account(user.name):
                continue  # the scheduler has limits of its own
            started = spawner.orm_spawner.started
            if hours and started and now - started.replace(tzinfo=UTC) >= timedelta(hours=hours):
                authenticator.log.warning("Stopping a session: %s's has run for %s hours", user.name, hours)
                authenticator.stop_session(user, name, f"It has run for {hours:g} hours.")


def _sessions(user) -> list[str]:
    return [name for name, spawner in list(user.spawners.items()) if spawner.ready]
