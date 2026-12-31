"""How the hub finds the sign-in service, and proves who it is."""

import asyncio
import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("oauthenticator", reason="The hub doesn't run here")

from statsforge import devidp
from statsforge_hub.auth import ClientRefused, SignInUnavailable, StatsforgeAuthenticator
from statsforge_hub.job_access import JobAccessRefused
from statsforge_hub.job_callers import Known
from statsforge_hub.settings import load_settings
from tornado import web
from tornado.httpclient import AsyncHTTPClient, HTTPClientError
from tornado.httpserver import HTTPServer
from tornado.testing import bind_unused_port

ROOT = Path(__file__).parents[3]
POST, BASIC = "client_secret_post", "client_secret_basic"
CALLBACK = "http://127.0.0.1:8000/hub/oauth_callback"


class Describes:
    """A service that only describes itself."""

    def __init__(self, about):
        self.about, self.asked, service = about, [], self

        class Description(web.RequestHandler):
            def get(self):
                service.asked.append(self.request.path)
                if service.about is None:
                    raise web.HTTPError(503)
                self.finish(service.about)

        self.socket, port = bind_unused_port()
        self.server = HTTPServer(web.Application([("/.*", Description)]))
        self.server.add_socket(self.socket)
        self.url = f"http://127.0.0.1:{port}"


def about(**changes):
    found = {f"{name}_endpoint": f"https://sso.example.com/{name}" for name in ("authorization", "token", "userinfo")}
    return found | changes


def find(description, path="", **options):
    async def run():
        service = Describes(description)
        authenticator = StatsforgeAuthenticator(server_url=service.url + path, **options)
        try:
            await authenticator.find_addresses()
            await authenticator.find_addresses()
        finally:
            service.server.stop()
        return authenticator, service

    return asyncio.run(run())


@pytest.mark.parametrize("path", ["", "/", "/.well-known/openid-configuration"])
def test_the_addresses_are_found_once(path):
    authenticator, service = find(about(), path)
    assert authenticator.authorize_url == "https://sso.example.com/authorization"
    assert authenticator.token_url == "https://sso.example.com/token"
    assert authenticator.userdata_url == "https://sso.example.com/userinfo"
    assert service.asked == ["/.well-known/openid-configuration"]


def test_an_address_from_the_settings_is_kept():
    authenticator, _ = find(about(), userdata_url="https://other.example.com/me")
    assert authenticator.userdata_url == "https://other.example.com/me"
    assert authenticator.token_url == "https://sso.example.com/token"


@pytest.mark.parametrize(
    ("offered", "chosen", "basic"),
    [
        ([POST, BASIC], "", False),
        ([BASIC], "", True),
        ([POST], "", False),
        ([], "", False),
        ([POST, BASIC], BASIC, True),
        ([BASIC], POST, False),
    ],
)
def test_how_the_secret_is_sent(offered, chosen, basic):
    authenticator, _ = find(about(token_endpoint_auth_methods_supported=offered), token_auth_method=chosen)
    assert authenticator.basic_auth is basic


def test_the_setting_works_without_a_server_address():
    assert StatsforgeAuthenticator(token_auth_method=BASIC).basic_auth is True
    assert StatsforgeAuthenticator().basic_auth is False


@pytest.mark.parametrize(
    "wrong", [None, "not json", [], about(token_endpoint=None), about(userinfo_endpoint="ftp://x")]
)
def test_a_description_that_cannot_be_used_stops_sign_in_only(wrong):
    with pytest.raises(SignInUnavailable):
        find(wrong)


def test_the_secret_never_goes_to_an_unencrypted_address():
    authenticator = StatsforgeAuthenticator(server_url="https://sso.example.com")
    with pytest.raises(ValueError, match="https"):
        authenticator._checked({"token_endpoint": "http://sso.example.com/token"}, "token_endpoint")


def test_it_tries_again_after_an_outage():
    async def run():
        service = Describes(None)
        authenticator = StatsforgeAuthenticator(server_url=service.url)
        with pytest.raises(SignInUnavailable):
            await authenticator.find_addresses()
        service.about = about()
        await authenticator.find_addresses()
        service.server.stop()
        return authenticator.token_url

    assert asyncio.run(run()) == "https://sso.example.com/token"


@pytest.mark.parametrize("method", [POST, BASIC])
@pytest.mark.parametrize(
    ("changes", "secret", "signed_in"),
    [
        ({}, devidp.CLIENT_SECRET, True),
        ({}, "wrong", False),
        ({}, "", False),
        ({"client_id": "someone-else"}, devidp.CLIENT_SECRET, False),
    ],
)
def test_the_test_idp_checks_the_client(tmp_path, method, changes, secret, signed_in):
    """The real exchange, from the code to the person's claims."""

    async def run():
        socket, port = bind_unused_port()
        server = HTTPServer(devidp.make_app(CALLBACK, tmp_path / "users.json"))
        server.add_socket(socket)
        url = f"http://127.0.0.1:{port}"
        options = {"client_id": devidp.CLIENT_ID, "oauth_callback_url": CALLBACK, "enable_pkce": False} | changes
        authenticator = StatsforgeAuthenticator(
            server_url=url, token_auth_method=method, username_claim="sub", manage_groups=True, **options
        )
        authenticator.read_client_secret = lambda: secret
        page = f"{url}/authorize?client_id={devidp.CLIENT_ID}&redirect_uri={CALLBACK}&state=x&user=ana"
        try:
            await AsyncHTTPClient().fetch(page, follow_redirects=False)
        except HTTPClientError as error:
            code = error.response.headers["Location"].partition("code=")[2].partition("&")[0]
        handler = SimpleNamespace(get_argument=lambda name, default=None: {"code": code}.get(name, default))
        try:
            return await authenticator.authenticate(handler)
        finally:
            server.stop()

    if signed_in:
        assert asyncio.run(run())["name"] == "ana"
    else:
        with pytest.raises(ClientRefused):
            asyncio.run(run())


def test_the_test_idp_ignores_a_broken_header(tmp_path):
    async def run(value):
        socket, port = bind_unused_port()
        server = HTTPServer(devidp.make_app(CALLBACK, tmp_path / "users.json"))
        server.add_socket(socket)
        answer = await AsyncHTTPClient().fetch(
            f"http://127.0.0.1:{port}/token",
            method="POST",
            body="code=x",
            headers={"Authorization": f"Basic {value}"},
            raise_error=False,
        )
        server.stop()
        return answer.code

    for value in ("", "%%%", base64.b64encode(b"\xff\xfe").decode(), base64.b64encode(b"no colon").decode()):
        assert asyncio.run(run(value)) == 401


FRAUD_JOBS = "job:retail-banking:fraud-analytics"


def sign_in_for_a_job(tmp_path, secret=devidp.JOBS_SECRET, name=FRAUD_JOBS, handler=None, grants=None, method=""):
    """What a recheck, or a launch, finds out about a job's account."""
    settings = load_settings(ROOT / "statsforge.toml")
    file = tmp_path / "users.json"

    async def run():
        socket, port = bind_unused_port()
        server = HTTPServer(devidp.make_app(CALLBACK, file))
        server.add_socket(socket)
        if grants is not None:
            file.write_text(json.dumps({"client:statsforge-dev-fraud-jobs": grants}))
        authenticator = StatsforgeAuthenticator(
            server_url=f"http://127.0.0.1:{port}", token_auth_method=method, settings=settings, manage_groups=True
        )
        authenticator.read_job_secret, seen = lambda team: secret, []
        authenticator.job_access_seen = lambda team, groups: seen.append((team.key, groups))
        authenticator.data_claims = {"pii"}
        authenticator.stop_session = lambda user, name, why: seen.append(f"stopped {name}")
        spawner = SimpleNamespace(ready=True, user_options={"team": "retail-banking/fraud-analytics"}, can_write=True)
        user = SimpleNamespace(name=name, spawners={"run-1": spawner})
        try:
            return await authenticator.refresh_user(user, handler), seen
        finally:
            server.stop()

    return asyncio.run(run())


@pytest.mark.parametrize("method", [POST, BASIC])
def test_a_job_signs_in_as_its_team(tmp_path, method):
    refreshed, seen = sign_in_for_a_job(tmp_path, method=method)
    groups = {"retail-banking/fraud-analytics", "retail-banking/fraud-analytics:member"}
    assert refreshed["groups"] == groups and seen == [("retail-banking/fraud-analytics", groups)]
    more = [
        "statsforge:retail-banking:fraud-analytics:member",
        "statsforge:commercial-banking:credit-risk:admin",
        "pii",
    ]
    assert sign_in_for_a_job(tmp_path, grants=more)[0]["groups"] == {*groups, "claim:pii"}


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"secret": "wrong"}, "refused the team's job account"),
        ({"grants": []}, "no entitlement for the team"),
        ({"grants": ["statsforge:commercial-banking:credit-risk:member"]}, "no entitlement for the team"),
        ({"name": "job:retail-banking:gone"}, "no job account any more"),
    ],
)
def test_a_job_without_access_stops(tmp_path, options, message):
    refreshed, seen = sign_in_for_a_job(tmp_path, **options)
    assert refreshed["groups"] == set() and "stopped run-1" in seen
    with pytest.raises(web.HTTPError, match=message) as refused:
        sign_in_for_a_job(tmp_path, handler=object(), **options)
    assert refused.value.status_code == 403


def test_a_job_that_becomes_a_reader_stops_and_an_outage_stops_nothing(tmp_path, monkeypatch):
    _, seen = sign_in_for_a_job(tmp_path, grants=["statsforge:retail-banking:fraud-analytics:reader"])
    assert "stopped run-1" in seen
    monkeypatch.setattr(devidp.Signer, "sign", lambda self, claims: 1 / 0)  # the service answers with a 500
    with pytest.raises(SignInUnavailable):
        sign_in_for_a_job(tmp_path, handler=None)


def test_nobody_can_sign_in_as_a_job():
    authenticator = StatsforgeAuthenticator(server_url="http://127.0.0.1:1")
    allowed = [asyncio.run(authenticator.check_allowed(name, {"groups": {"x"}})) for name in ("ana", FRAUD_JOBS)]
    assert allowed == [True, False]


def scheduler_signs_in(tmp_path, allowed=("statsforge-dev-scheduler",), by="secret", client="statsforge-dev-scheduler"):
    """A company's own scheduler, with its secret or with a token that it got for that."""
    settings = load_settings(ROOT / "statsforge.toml")

    async def run():
        socket, port = bind_unused_port()
        server = HTTPServer(devidp.make_app(CALLBACK, tmp_path / "users.json"))
        server.add_socket(socket)
        url = f"http://127.0.0.1:{port}"
        authenticator = StatsforgeAuthenticator(server_url=url, settings=settings)
        team = settings.team("retail-banking/fraud-analytics")
        try:
            if by == "secret":
                return await authenticator.scheduler_groups(team, allowed, client=client, secret=devidp.JOBS_SECRET)
            body = f"grant_type=client_credentials&client_id={client}&client_secret={devidp.JOBS_SECRET}"
            answer = await AsyncHTTPClient().fetch(f"{url}/token", method="POST", body=body)
            token = json.loads(answer.body)["access_token"] if by == "token" else by
            return await authenticator.scheduler_groups(team, allowed, token=token)
        finally:
            server.stop()

    return asyncio.run(run())


@pytest.mark.parametrize("by", ["secret", "token"])
def test_a_companys_scheduler_signs_in(tmp_path, by):
    client, groups = scheduler_signs_in(tmp_path, by=by)
    assert client == "statsforge-dev-scheduler"
    assert groups == {"retail-banking/fraud-analytics", "retail-banking/fraud-analytics:member"}
    # Its entitlements count too. This one belongs to another team's jobs.
    other = "statsforge-dev-credit-jobs"
    assert scheduler_signs_in(tmp_path, (other,), by, other) == (other, set())


def test_a_token_for_something_else_does_not_work(tmp_path):
    """It is signed and entitled, but the team doesn't name its client."""
    with pytest.raises(JobAccessRefused, match="doesn't name 'statsforge-dev-fraud-jobs'"):
        scheduler_signs_in(tmp_path, by="token", client="statsforge-dev-fraud-jobs")
    with pytest.raises(JobAccessRefused, match="can't be trusted"):
        scheduler_signs_in(tmp_path, by="not.a.token")


def test_sign_ins_are_remembered_for_a_while():
    clock = [0]
    known = Known(lambda: clock[0])
    known.put({"x"}, "a/b", "me", "secret")
    assert known.get("a/b", "me", "secret") == {"x"}
    for other in (("a/b", "me", "wrong"), ("a/c", "me", "secret"), ("a/b", "you", "secret")):
        assert known.get(*other) is None
    clock[0] = 301
    assert known.get("a/b", "me", "secret") is None
