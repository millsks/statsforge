import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from statsforge_gateway.access import AccessDenied, Caller, HubClient, answers_readers, decide, find_target
from statsforge_hub.settings import load_settings
from tornado.httpclient import HTTPClientError

FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
IDENTITY = {"kind": "user", "name": "ana", "scopes": ["access:servers!server=ana/", "users:activity!user=ana"]}
USER = {
    "name": "ana",
    "groups": [FRAUD, f"{FRAUD}:member"],
    "servers": {"": {"ready": True, "stopped": False, "pending": None, "user_options": {"team": FRAUD}}},
}


def changed(source, **changes):
    result = copy.deepcopy(source)
    result.update(changes)
    return result


def server(**changes):
    return changed(USER, servers={"": changed(USER["servers"][""], **changes)})


def test_a_running_session_is_accepted():
    assert decide(IDENTITY, USER) == Caller("ana", FRAUD, True)


def test_an_app_can_only_read():
    """Whoever looks at it acts with the access of the team's account."""
    account = "job:retail-banking:fraud-analytics"
    for server, writes in (("run-ab12", True), ("app-ab12", False)):
        identity = IDENTITY | {"name": account, "scopes": [f"access:servers!server={account}/{server}"]}
        running = {"ready": True, "user_options": {"team": FRAUD}}
        found = decide(identity, changed(USER, name=account, servers={server: running}))
        assert found.can_write is writes and answers_readers(found) is not writes
    # Nobody else gets that by naming a session so.
    identity = IDENTITY | {"scopes": ["access:servers!server=ana/app-x"]}
    assert decide(identity, changed(USER, servers={"app-x": running})).can_write


def test_readers_cannot_write():
    assert decide(IDENTITY, changed(USER, groups=[FRAUD, f"{FRAUD}:reader"])).can_write is False
    # A writer role somewhere else doesn't count.
    assert decide(IDENTITY, changed(USER, groups=[FRAUD, f"{CREDIT}:member"])).can_write is False


def test_claims_for_data_rules_come_along():
    groups = [*USER["groups"], "claim:sees:accounts"]
    assert decide(IDENTITY, changed(USER, groups=groups)).claims == {"sees:accounts"}
    assert decide(IDENTITY, USER).claims == frozenset()


@pytest.mark.parametrize(
    ("identity", "user"),
    [
        (changed(IDENTITY, kind="service"), USER),
        (changed(IDENTITY, scopes=[]), USER),
        (changed(IDENTITY, scopes=["access:servers!user=ana"]), USER),
        (changed(IDENTITY, scopes=["access:servers"]), USER),
        (changed(IDENTITY, scopes=[*IDENTITY["scopes"], "access:servers!server=ana/other"]), USER),
        (changed(IDENTITY, scopes=["access:servers!server=ben/"]), USER),
        (changed(IDENTITY, scopes=["access:servers!server=ana/missing"]), USER),
        (IDENTITY, changed(USER, name="ben")),
        (IDENTITY, changed(USER, groups=[])),
        (IDENTITY, changed(USER, groups=[CREDIT, f"{FRAUD}:member"])),
        (IDENTITY, changed(USER, servers=None)),
        (IDENTITY, server(stopped=True)),
        (IDENTITY, server(ready=False, pending="stop")),
        (IDENTITY, server(user_options={"team": CREDIT})),
        (IDENTITY, server(user_options=None)),
        (IDENTITY, server(user_options={"team": ["x"]})),
        ({}, {}),
    ],
)
def test_anything_else_is_refused(identity, user):
    with pytest.raises(AccessDenied):
        decide(identity, user)


def test_libraries_belong_to_teams():
    settings = load_settings(Path(__file__).parents[3] / "statsforge.toml")
    assert find_target(settings, Caller("ana", FRAUD, True), "warehouse").place == "fraud"
    assert find_target(settings, Caller("ben", CREDIT, False), "warehouse").place == "credit"
    assert find_target(settings, Caller("ben", CREDIT, False), "warehouse").can_write is False
    for name in ("fraud", "missing", "credit", ""):
        with pytest.raises(AccessDenied):
            find_target(settings, Caller("ana", FRAUD, True), name)


@pytest.mark.parametrize(
    ("answers", "refused", "asked"),
    [
        ([200, 200], None, 2),
        ([403, 200, 200], None, 3),  # the hub's database connection was cut, so it refused by mistake
        ([200, 500, 200], None, 3),
        ([403, 403, 200], 401, 3),  # the last one is the gateway's own token
        ([403, 403, 403, 403], 503, 4),  # without its database, the hub refuses every token
        ([599], 503, 1),
    ],
)
def test_a_refusal_has_to_be_repeated(monkeypatch, answers, refused, asked):
    calls = []

    class Client:
        def __init__(self, **options):
            assert options["max_clients"] > 10  # Tornado's own limit, which is soon reached

        async def fetch(self, request):
            code = answers[len(calls)]
            calls.append(request.url)
            if code != 200:
                raise HTTPClientError(code)
            body = json.dumps(USER if request.url.endswith("/users/ana") else IDENTITY).encode()
            return SimpleNamespace(body=body)

    monkeypatch.setattr("statsforge_gateway.access.AsyncHTTPClient", Client)
    hub = HubClient("http://hub/hub/api", "gateway")
    if refused is None:
        assert asyncio.run(hub.caller("session")).username == "ana"
    else:
        with pytest.raises(AccessDenied) as denied:
            asyncio.run(hub.caller("session"))
        assert denied.value.status == refused
    assert len(calls) == asked
