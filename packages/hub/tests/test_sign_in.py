"""How the hub finds the sign-in service, and proves who it is."""

import asyncio
import base64
from types import SimpleNamespace

import pytest

pytest.importorskip("oauthenticator", reason="The hub doesn't run here")

from statsforge import devidp
from statsforge_hub.auth import ClientRefused, SignInUnavailable, StatsforgeAuthenticator
from tornado import web
from tornado.httpclient import AsyncHTTPClient, HTTPClientError
from tornado.httpserver import HTTPServer
from tornado.testing import bind_unused_port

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
