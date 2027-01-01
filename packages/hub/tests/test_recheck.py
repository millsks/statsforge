import asyncio
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

pytest.importorskip("oauthenticator", reason="The hub doesn't run here")

from statsforge_hub.auth import SignInUnavailable, StatsforgeAuthenticator
from statsforge_hub.recheck import AccessRecheck, stop_long_sessions
from tornado import web
from tornado.httpserver import HTTPServer
from tornado.testing import bind_unused_port

FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
HOUR = 3600


@pytest.fixture(autouse=True)
def close_servers():
    yield
    while IdP.started:
        IdP.started.pop().socket.close()


class IdP:
    """A sign-in service whose access tokens can expire, and that accepts each refresh token once."""

    started = []

    def __init__(self):
        self.started.append(self)
        self.teams, self.role = {"ana": [FRAUD]}, "member"
        self.userinfo_status = self.token_status = 200
        self.secret, self.refusal = "secret", (401, {"error": "invalid_client"})
        self.valid, self.refresh, self.calls = "access-0", "refresh-0", 0
        idp = self

        class UserInfo(web.RequestHandler):
            async def get(self):
                idp.calls += 1
                await asyncio.sleep(0.01)
                if idp.userinfo_status != 200:
                    raise web.HTTPError(idp.userinfo_status)
                if self.request.headers["Authorization"] != f"Bearer {idp.valid}":
                    raise web.HTTPError(401)
                claims = [f"statsforge:{team.replace('/', ':')}:{idp.role}" for team in idp.teams["ana"]]
                self.finish({"sub": "ana", "entitlements": claims})

        class Token(web.RequestHandler):
            async def post(self):
                await asyncio.sleep(0.01)
                if idp.token_status != 200:
                    raise web.HTTPError(idp.token_status)
                if self.get_argument("client_secret", None) != idp.secret:
                    self.set_status(idp.refusal[0])
                    return self.finish(idp.refusal[1])
                if self.get_argument("refresh_token") != idp.refresh:
                    raise web.HTTPError(400)
                number = int(idp.refresh.split("-")[1]) + 1
                idp.valid, idp.refresh = f"access-{number}", f"refresh-{number}"
                self.finish({"access_token": idp.valid, "refresh_token": idp.refresh, "token_type": "Bearer"})

        logging.getLogger("tornado.access").setLevel(logging.CRITICAL)
        self.socket, self.port = bind_unused_port()
        self.server = HTTPServer(web.Application([("/userinfo", UserInfo), ("/token", Token)]))
        self.server.add_socket(self.socket)


class User:
    def __init__(self, stopped, teams=(FRAUD,)):
        self.id, self.name, self._auth_refreshed, self.groups = 1, "ana", None, []
        token = {"access_token": "access-0", "refresh_token": "refresh-0", "token_type": "Bearer"}
        self.state = {"refresh_token": "refresh-0", "token_response": token}
        self.spawners = {
            team: SimpleNamespace(ready=True, user_options={"team": team, "pack": "data-science"}) for team in teams
        }
        self.stopped = stopped

    async def get_auth_state(self):
        await asyncio.sleep(0)
        return self.state

    async def save_auth_state(self, state):
        await asyncio.sleep(0)
        self.state = state

    def sync_groups(self, groups):
        self.groups = sorted(groups)

    async def stop(self, name):
        self.spawners[name].ready = False
        self.stopped.append(name)


class Site:
    def __init__(self, teams=(FRAUD,)):
        self.now, self.stopped, self.idp = 1000.0, [], IdP()
        address = f"http://127.0.0.1:{self.idp.port}"
        self.authenticator = StatsforgeAuthenticator(
            userdata_url=f"{address}/userinfo",
            token_url=f"{address}/token",
            client_id="x",
            username_claim="sub",
            read_client_secret=lambda: "secret",
            enable_auth_state=True,
            manage_groups=True,
            auth_refresh_age=300,
        )
        self.user = User(self.stopped, teams)
        self.recheck = AccessRecheck(self.authenticator, {1: self.user}, clock=lambda: self.now)

    async def later(self, seconds=301):
        self.now += seconds
        await self.recheck.run()
        await asyncio.sleep(0)
        return self.stopped


def scenario(function):
    async def run():
        await function(Site())

    def test():
        asyncio.run(run())

    test.__name__ = function.__name__
    return test


@scenario
async def test_an_idle_session_stops_when_its_owner_leaves_the_team(site):
    assert await site.later() == []
    assert site.user.groups == [FRAUD, f"{FRAUD}:member"]
    await site.authenticator.pre_spawn_start(site.user, None)  # launches are allowed
    site.idp.teams["ana"] = [CREDIT]
    assert await site.later(200) == []  # not due yet
    assert await site.later(101) == [FRAUD]
    assert site.user.groups == [CREDIT, f"{CREDIT}:member"]


def test_only_the_lost_teams_sessions_stop():
    async def run():
        site = Site([FRAUD, CREDIT])
        site.idp.teams["ana"] = [CREDIT]
        assert await site.later() == [FRAUD]

    asyncio.run(run())


@pytest.mark.parametrize(
    ("started_with", "role", "stops"),
    [
        (True, "reader", True),
        (None, "reader", True),  # started before sessions kept a record
        (False, "reader", False),
        (True, "member", False),
        (True, "admin", False),
        (False, "member", False),
    ],
)
def test_a_session_that_can_write_stops_when_its_owner_becomes_a_reader(started_with, role, stops):
    async def run():
        site = Site()
        site.user.spawners[FRAUD].can_write, site.idp.role = started_with, role
        assert await site.later() == ([FRAUD] if stops else [])

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["error", "busy", "unreachable", "expired-then-down"])
def test_sessions_keep_running_while_the_service_is_down(failure):
    async def run():
        site = Site()
        assert await site.later() == []
        if failure == "unreachable":
            site.idp.server.stop()
        elif failure == "expired-then-down":
            site.idp.valid, site.idp.token_status = "something newer", 503
        else:
            site.idp.userinfo_status = {"error": 500, "busy": 429}[failure]
            site.idp.token_status = 500
        for _ in range(5):
            assert await site.later(24 * HOUR) == []
        with pytest.raises(SignInUnavailable):
            await site.authenticator.refresh_user(site.user)

        # Visits and running sessions carry on, but nothing new starts.
        assert await site.authenticator.refresh_user(site.user, handler=object()) is True
        with pytest.raises(SignInUnavailable):
            await site.authenticator.pre_spawn_start(site.user, None)

        if failure == "unreachable":
            return
        site.idp.userinfo_status = site.idp.token_status = 200
        site.idp.teams["ana"] = []
        site.user._auth_refreshed = site.now  # the hub counts a visit as a check, but nothing was confirmed
        assert await site.later(1) == [FRAUD]

    asyncio.run(run())


@scenario
async def test_an_expired_token_is_renewed_quietly(site):
    for _ in range(3):
        site.idp.valid = "expired"
        assert await site.later() == []
    assert site.user.state["refresh_token"] == site.idp.refresh == "refresh-3"


@scenario
async def test_checks_at_the_same_moment_use_a_refresh_token_once(site):
    site.idp.valid = "expired"
    results = await asyncio.gather(*(site.authenticator.refresh_user(site.user) for _ in range(5)))
    assert all(results)
    assert site.idp.refresh == "refresh-1"


@scenario
async def test_a_refused_sign_in_stops_sessions_after_a_day(site):
    assert await site.later() == []
    site.idp.valid = site.idp.refresh = "revoked"
    assert await site.later() == []
    assert await site.later(23.9 * HOUR) == []
    calls = site.idp.calls
    assert await site.later(30) == []
    assert site.idp.calls == calls  # it doesn't ask again on every round
    assert await site.later(0.1 * HOUR) == [FRAUD]


@scenario
async def test_signing_in_again_starts_the_day_over(site):
    site.idp.valid = site.idp.refresh = "revoked"
    assert await site.later() == []
    await site.later(20 * HOUR)
    site.idp.valid = "access-0"
    await site.later()
    site.idp.valid = "revoked"
    await site.later()
    assert await site.later(20 * HOUR) == []
    assert await site.later(4 * HOUR) == [FRAUD]


@scenario
async def test_a_saved_sign_in_that_cannot_be_read_counts_as_refused(site):
    site.user.state = None
    assert await site.later() == []
    assert await site.later(24 * HOUR) == [FRAUD]


@scenario
async def test_people_without_sessions_are_left_alone(site):
    site.user.spawners[FRAUD].ready = False
    await site.later()
    assert site.idp.calls == 0


def test_only_sessions_past_their_teams_longest_time_stop():
    async def run():
        site = Site([FRAUD, CREDIT])
        now = datetime(2026, 1, 5, 12, tzinfo=UTC)
        for spawner in site.user.spawners.values():
            # JupyterHub keeps this in its database, in UTC, so a restarted hub still knows it.
            spawner.orm_spawner = SimpleNamespace(started=(now - timedelta(hours=8)).replace(tzinfo=None))
        for longest, stopped in (({}, []), ({FRAUD: 9}, []), ({FRAUD: 8, CREDIT: 9}, [FRAUD])):
            stop_long_sessions(site.authenticator, {1: site.user}, lambda team, hours=longest: hours.get(team, 0), now)
            await asyncio.sleep(0.01)
            assert site.stopped == stopped

    asyncio.run(run())


def test_sessions_of_a_team_that_is_gone_from_the_settings_stop():
    async def run():
        site = Site([FRAUD, CREDIT])
        for spawner in site.user.spawners.values():
            spawner.orm_spawner = SimpleNamespace(started=None)
        stop_long_sessions(site.authenticator, {1: site.user}, {FRAUD: 0}.get)
        await asyncio.sleep(0.01)
        assert site.stopped == [CREDIT]

    asyncio.run(run())


def test_only_claims_in_data_rules_are_passed_on():
    member, extra = "statsforge:retail-banking:fraud-analytics:member", "app:sees-accounts"
    authenticator = StatsforgeAuthenticator(data_claims={extra, member})

    def groups(entries):
        return asyncio.run(
            authenticator.get_user_groups({authenticator.user_auth_state_key: {"entitlements": entries}})
        )

    teams = {FRAUD, f"{FRAUD}:member"}
    assert groups([member, extra, "app:other", 7]) == teams | {f"claim:{extra}", f"claim:{member}"}
    assert groups(member) == teams | {f"claim:{member}"}
    # Without a team, a claim for a data rule doesn't let anyone in.
    assert groups([extra]) == groups(extra) == groups(None) == groups({}) == set()


@pytest.mark.parametrize("refusal", [(401, {"error": "invalid_client"}), (400, {"error": "invalid_client"}), (401, "")])
def test_a_wrong_client_secret_is_not_held_against_anyone(refusal, caplog):
    async def run():
        site = Site()
        site.idp.valid, site.idp.secret, site.idp.refusal = "expired", "changed", refusal
        for _ in range(3):
            assert await site.later(24 * HOUR) == []
        with pytest.raises(SignInUnavailable):
            await site.authenticator.refresh_user(site.user)
        site.authenticator.read_client_secret = lambda: "changed"
        assert await site.later() == []
        assert site.user.groups == [FRAUD, f"{FRAUD}:member"]

    asyncio.run(run())
    assert "oidc-client-secret" in caplog.text


@scenario
async def test_a_refused_refresh_token_is_still_a_refusal(site):
    # Some sign-in services answer 401 here too, but they say that it's about the person's token.
    site.idp.valid, site.idp.secret, site.idp.refusal = "expired", "changed", (401, {"error": "invalid_grant"})
    assert await site.later() == []
    assert await site.later(24 * HOUR) == [FRAUD]


def test_a_recheck_leaves_room_for_people_who_sign_in():
    """Tornado's own limit is 10 requests at a time, and that is also how many a recheck makes."""
    most = now = 0

    class Slow(web.RequestHandler):
        async def get(self):
            nonlocal most, now
            now += 1
            most = max(most, now)
            await asyncio.sleep(0.3)
            now -= 1
            self.finish({})

    async def check():
        socket, port = bind_unused_port()
        server = HTTPServer(web.Application([("/", Slow)]))
        server.add_socket(socket)
        authenticator = StatsforgeAuthenticator(client_id="x")
        await asyncio.gather(*(authenticator.httpfetch(f"http://127.0.0.1:{port}/") for _ in range(40)))
        server.stop()

    asyncio.run(check())
    assert most > 30
