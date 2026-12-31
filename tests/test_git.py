"""Git from a session to a Git server and back, with real Git, the real gateway and a pretend GitHub."""

import asyncio
import base64
import contextlib
import io
import json
import logging
import os
import shutil
import sqlite3
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")
pytest.importorskip("aiohttp")

from jupyterhub.crypto import CryptKeeper
from statsforge import devgit
from statsforge_gateway.access import AccessDenied, Caller
from statsforge_gateway.packages import SharedSecrets, make_app, make_client
from statsforge_hub import logs
from statsforge_hub.git_accounts import GitAccounts, GitRefused, GitUnavailable, client_works
from statsforge_hub.secretfiles import SecretFiles
from statsforge_hub.settings import SettingsError, load_settings
from statsforge_sas.git import config
from tornado.httpclient import HTTPClientError, HTTPResponse
from tornado.httpserver import HTTPServer
from tornado.testing import bind_unused_port

ROOT = Path(__file__).parents[1]
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
GIT = shutil.which("git")
BACK = "http://127.0.0.1:8000/hub/git/callback"

pytestmark = pytest.mark.skipif(not GIT, reason="needs Git")


def settings_file(
    folder, url="http://127.0.0.1:8091", gateway="http://127.0.0.1:8083", more="", places='["acme-fraud"]'
):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    text = text.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    text = text.replace("http://127.0.0.1:8091", url).replace("http://127.0.0.1:8083", gateway)
    text = text.replace('client_id = "statsforge-dev-git"', f'client_id = "statsforge-dev-git"\n{more}')
    text = text.replace('git.github = ["acme-fraud"]', f"git.github = {places}")
    (folder / "statsforge.toml").write_text(text, encoding="utf-8")
    return load_settings(folder / "statsforge.toml")


class Hub:
    """The gateway's view of the hub, with the hub's real accounts behind it."""

    callers = {
        "ana": Caller("ana", FRAUD, True),
        "cam": Caller("cam", FRAUD, True),
        "fay": Caller("fay", FRAUD, False),
        "ben": Caller("ben", CREDIT, True),
        "job": Caller("job:retail-banking:fraud-analytics", FRAUD, True),
    }

    def __init__(self, accounts):
        self.accounts = accounts

    async def caller(self, token):
        if token not in self.callers:
            raise AccessDenied(401, "Your sign-in has expired.")
        return self.callers[token]

    async def git_token(self, person, server, renew):
        try:
            return await self.accounts.token(person, self.accounts.settings.git_servers[server], renew)
        except GitRefused as error:
            body = io.BytesIO(json.dumps({"message": str(error)}).encode())
            raise HTTPClientError(409, response=HTTPResponse(_request(), 409, buffer=body)) from None


def _request():
    from tornado.httpclient import HTTPRequest

    return HTTPRequest("http://hub")


class Place:
    """Everything that is running, and what a session would do with it."""

    def __init__(self, folder, settings, accounts, hub, server):
        self.folder, self.settings, self.accounts, self.hub, self.github = folder, settings, accounts, hub, server
        self.server = settings.git_servers["github"]

    async def connect(self, person):
        started = self.accounts.begin()
        address = self.accounts.address(self.server, started, BACK)
        async with make_client() as browser, browser.get(f"{address}&user={person}", allow_redirects=False) as answer:
            back = answer.headers["Location"]
        assert f"state={started['state']}" in back and back.startswith(BACK)
        code = back.partition("code=")[2].partition("&")[0]
        return await self.accounts.finish(person, self.server, code, started, BACK)

    async def git(self, person, *command, folder=None, **more):
        """Run Git as in a terminal of this person's session. Returns whether it worked, and what it said."""
        file = self.folder / f"{person}.gitconfig"
        options = {"gateway": self.settings.package_gateway["url"], "servers": {"github": self.github}}
        file.write_text(config(options, self.accounts.of(person).get("github", {})))
        usual = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        environment = usual | {"GIT_CONFIG_SYSTEM": str(file), "HOME": str(self.folder)}
        environment |= {"JUPYTERHUB_API_TOKEN": person, "GIT_TERMINAL_PROMPT": "0", **more}
        done = await asyncio.create_subprocess_exec(
            GIT, *command, cwd=folder or self.folder, env=environment, stdout=-1, stderr=subprocess.STDOUT
        )
        said = (await done.communicate())[0].decode()
        return done.returncode == 0, said


@asynccontextmanager
async def running(folder, lasts=28800, **options):
    sockets = [bind_unused_port() for _ in range(2)]
    github, gateway = (f"http://127.0.0.1:{port}" for _, port in sockets)
    settings = settings_file(folder, github, gateway, **options)
    (folder / "secrets").mkdir()
    (folder / "secrets/git-github-secret").write_text(devgit.CLIENT_SECRET)
    CryptKeeper.clear_instance()
    CryptKeeper.instance(keys=["ab" * 32])
    logger = logging.getLogger("test")
    accounts = GitAccounts(settings, SecretFiles(folder / "secrets"), f"sqlite:///{folder / 'hub.db'}", logger)
    hub, servers = Hub(accounts), []
    async with make_client() as client:
        pretend = devgit.make_app(folder / "github", BACK, ["ana", "ben", "cam", "fay"], GIT, lasts)
        ours = make_app(settings, hub, SharedSecrets(folder), client)
        for app, (socket, _) in zip((pretend, ours), sockets, strict=True):
            servers.append(HTTPServer(app))
            servers[-1].add_sockets([socket])
        try:
            yield Place(folder, settings, accounts, hub, github)
        finally:
            for server in servers:
                server.stop()
            CryptKeeper.clear_instance()
            accounts.engine.dispose()


def test_clone_commit_and_push_without_a_token_in_the_session(tmp_path, capsys, caplog, monkeypatch):
    monkeypatch.setattr(logs, "_format", "json")
    tokens = []
    caplog.set_level(logging.INFO)

    async def check():
        async with running(tmp_path) as place:
            address = f"{place.github}/acme-fraud/reports"  # what people copy from the website
            worked, said = await place.git("ana", "clone", address)
            assert not worked and "Connect your account at http://127.0.0.1:8000/hub/git" in said, said
            assert await place.connect("ana") == "ana-dev"
            worked, said = await place.git("ana", "clone", address)
            assert worked, said
            work = tmp_path / "reports"
            assert (work / "README.md").read_text() == "# acme-fraud/reports\n"
            (work / "report.py").write_text("print('hello')\n")
            for command in (["add", "-A"], ["commit", "-qm", "Add a report"], ["push"]):
                worked, said = await place.git("ana", *command, folder=work)
                assert worked, said
            # The commit has the connected account's name, and the copy still knows only the usual address.
            assert "Ana <1+ana-dev@users.noreply.127.0.0.1>" in (await place.git("ana", "log", "-1", folder=work))[1]
            assert address in (work / ".git/config").read_text()
            # A colleague gets it, also with the other way to write an address.
            await place.connect("cam")
            host = place.github.removeprefix("http://")
            worked, said = await place.git("cam", "clone", f"git@{host}:acme-fraud/reports.git", "copy")
            assert worked and (tmp_path / "copy/report.py").exists(), said
            # What the hub keeps can't be read without its key, and nothing here holds the real token.
            token = (await place.accounts.token("ana", place.server))["token"]
            assert token.startswith("ghu_")
            for file in [one for one in tmp_path.rglob("*") if one.is_file()]:
                assert token.encode() not in file.read_bytes(), file
            assert token not in caplog.text
            tokens.append(token)

    asyncio.run(check())
    said = capsys.readouterr().out
    (pushed,) = [one for one in map(json.loads, said.splitlines()) if one["event_name"] == "statsforge.git.push"]
    assert pushed["attributes"]["user.name"] == "ana" and tokens[0] not in said
    assert pushed["attributes"]["statsforge.target.name"] == "acme-fraud/reports"


def test_only_the_places_that_a_team_may_use(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(logs, "_format", "json")

    async def check():
        async with running(tmp_path) as place:
            for person in ("ana", "fay"):
                await place.connect(person)

            async def refused(person, *command, folder=None):
                worked, said = await place.git(person, *command, folder=folder)
                assert not worked, said
                return said

            # Her own account can read this one, and it still doesn't work.
            assert "can use only these here: acme-fraud" in await refused(
                "ana", "clone", f"{place.github}/acme-credit/models"
            )
            assert "no such repository" in await refused("ana", "clone", f"{place.github}/acme-fraud/missing")
            gateway = place.settings.package_gateway["url"]
            assert "can't use a Git server" in await refused("ben", "clone", f"{gateway}/git/github/acme-fraud/reports")
            for path in ("acme-fraud/../acme-credit/models", "acme-fraud/%2e%2e/acme-credit/models", "acme-fraud"):
                await refused("ana", "clone", f"{gateway}/git/github/{path}")
            # Anyone in the world could read what is pushed here.
            worked, _ = await place.git("ana", "clone", f"{place.github}/acme-fraud/notes")
            assert worked
            notes = tmp_path / "notes"
            (notes / "new.txt").write_text("x")
            for command in (["add", "-A"], ["commit", "-qm", "x"]):
                await place.git("ana", *command, folder=notes)
            assert "public, so nothing can be pushed" in await refused("ana", "push", folder=notes)
            # Readers look.
            worked, _ = await place.git("fay", "clone", f"{place.github}/acme-fraud/reports", "looks")
            assert worked
            looks = tmp_path / "looks"
            (looks / "new.txt").write_text("x")
            for command in (["add", "-A"], ["commit", "-qm", "x"]):
                await place.git("fay", *command, folder=looks)
            assert "Readers can clone and pull" in await refused("fay", "push", folder=looks)
            address = f"{place.github}/acme-fraud/notes"
            assert "Scheduled jobs can't use Git" in await refused("job", "clone", address, "by-job")

    asyncio.run(check())
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    reasons = " ".join(
        one["attributes"].get("statsforge.reason", "") for one in records if one["severity_text"] == "WARN"
    )
    for reason in ("can use only these", "can't use a Git server", "is public", "Readers can", "Scheduled jobs can't"):
        assert reason in reasons, reason


def test_a_request_made_by_hand_is_checked_too(tmp_path):
    """Skipping Git's first request must not skip a rule, and nothing else on the server can be reached."""

    async def check():
        async with running(tmp_path, more="push_limit_mb = 1") as place:
            await place.connect("ana")
            base = f"{place.settings.package_gateway['url']}/git/github"
            import aiohttp

            async def ask(method, path, person="ana", **options):
                secret = base64.b64encode(f"session:{person}".encode()).decode()
                signed = {"headers": {"Authorization": f"Basic {secret}"}} if person else {}
                async with aiohttp.ClientSession() as client:
                    async with client.request(method, f"{base}/{path}", **signed, **options) as answer:
                        return answer.status, await answer.text()

            assert (await ask("POST", "acme-fraud/notes/git-receive-pack", data=b"0000"))[0] == 403
            assert (await ask("POST", "acme-credit/models/git-upload-pack", data=b"0000"))[0] == 403
            assert (await ask("GET", "acme-fraud/reports/info/refs?service=other"))[0] == 400
            assert (await ask("GET", "acme-fraud/reports/git-upload-pack"))[0] == 400
            assert (await ask("GET", "acme-fraud/reports/info/refs?service=git-upload-pack", person=None))[0] == 401
            assert (await ask("GET", "acme-fraud/reports/info/refs?service=git-upload-pack", person="x"))[0] == 401
            status, said = await ask("POST", "acme-fraud/reports/info/lfs/objects/batch", data=b"{}")
            assert status == 404 and "Large files (Git LFS) don't work" in said
            assert (await ask("GET", "acme-fraud/reports/HEAD"))[0] == 404
            assert (await ask("GET", "login/oauth/authorize"))[0] == 404

            # Too much at once, whether or not the size is known at the start.
            async def pieces():
                for _ in range(20):
                    yield b"x" * (1 << 18)

            for data in (b"x" * (5 << 20), pieces()):
                status, said = await ask("POST", "acme-fraud/reports/git-receive-pack", data=data)
                assert status == 413 and "up to 1 MB" in said

    asyncio.run(check())


def test_a_large_push_is_refused_and_a_smaller_one_works(tmp_path):
    async def check():
        async with running(tmp_path, more="push_limit_mb = 4") as place:
            await place.connect("ana")
            await place.git("ana", "clone", f"{place.github}/acme-fraud/reports")
            work = tmp_path / "reports"
            (work / "data.bin").write_bytes(os.urandom(3 << 20))  # more than Git sends in one piece
            for command in (["add", "-A"], ["commit", "-qm", "Some"], ["push"]):
                worked, said = await place.git("ana", *command, folder=work)
                assert worked, said
            (work / "more.bin").write_bytes(os.urandom(6 << 20))
            for command in (["add", "-A"], ["commit", "-qm", "Too much"]):
                await place.git("ana", *command, folder=work)
            worked, said = await place.git("ana", "push", folder=work)
            assert not worked, said
            _, said = await place.git("ana", "ls-remote", "origin", "main", folder=work)
            assert said.split()[0] == (await place.git("ana", "rev-parse", "HEAD~1", folder=work))[1].strip()

    asyncio.run(check())


def test_tokens_are_renewed_once_and_in_time(tmp_path):
    async def check():
        # They last less than the time that is always left on one, so each use needs a new one.
        async with running(tmp_path, lasts=60) as place:
            await place.connect("ana")
            found = await asyncio.gather(*(place.accounts.token("ana", place.server) for _ in range(5)))
            assert len({one["token"] for one in found}) == 5  # GitHub accepted every renewal, so none was used twice
            worked, said = await place.git("ana", "clone", f"{place.github}/acme-fraud/reports")
            assert worked, said

    asyncio.run(check())


def test_a_connection_that_ended_on_the_other_side(tmp_path):
    async def check():
        async with running(tmp_path) as place:
            await place.connect("ana")
            address = f"{place.github}/acme-fraud/reports"
            assert (await place.git("ana", "clone", address, "one"))[0]
            # GitHub forgets the token but not the connection, and a new one is made without anyone noticing.
            token = (await place.accounts.token("ana", place.server))["token"]
            newer = await place.accounts.token("ana", place.server, renew=True)
            assert newer["token"] != token
            assert (await place.git("ana", "clone", address, "two"))[0]
            # Then she disconnects, which tells GitHub too.
            await place.accounts.forget("ana", place.server)
            assert place.accounts.of("ana") == {} and place.accounts.emails("ana") == set()
            async with make_client() as client:
                headers = {"Authorization": f"Bearer {newer['token']}"}
                async with client.get(f"{place.github}/api/v3/user", headers=headers) as answer:
                    assert answer.status == 401
            with pytest.raises(GitRefused, match="isn't connected"):
                await place.accounts.token("ana", place.server)

    asyncio.run(check())


def test_personal_tokens_for_other_servers(tmp_path):
    async def check():
        async with running(tmp_path) as place:
            await place.connect("ana")
            token = (await place.accounts.token("ana", place.server))["token"]
            # The same pretend server, as one that has no app.
            place.settings.git_servers["github"] = plain = type(place.server)("github", place.server.url)
            await place.accounts.forget("ana", plain)
            place.accounts._forget("ana", "github")
            await place.accounts.save_token("ana", plain, "ana-dev", token, "ana@example.com")
            assert place.accounts.emails("ana") == {"ana@example.com"}
            assert await place.accounts.token("ana", plain) == {"username": "ana-dev", "token": token}
            assert (await place.git("ana", "clone", f"{place.github}/acme-fraud/reports"))[0]

    asyncio.run(check())


def test_the_app_and_its_secret_are_checked(tmp_path):
    async def check():
        async with running(tmp_path) as place:
            assert await asyncio.to_thread(client_works, place.server, devgit.CLIENT_SECRET)
            assert not await asyncio.to_thread(client_works, place.server, "wrong")
            (tmp_path / "secrets/git-github-secret").write_text("wrong")
            with pytest.raises(GitRefused, match="Tell an administrator"):
                await place.connect("ana")
        with pytest.raises(GitUnavailable):
            await asyncio.to_thread(client_works, place.server, "x")

    asyncio.run(check())


def test_the_token_is_encrypted_and_useless_with_another_key(tmp_path):
    async def check():
        async with running(tmp_path) as place:
            await place.connect("ana")
            with contextlib.closing(sqlite3.connect(tmp_path / "hub.db")) as database:
                assert b"ghu_" not in database.execute("SELECT secret FROM statsforge_git_accounts").fetchone()[0]
            CryptKeeper.clear_instance()
            CryptKeeper.instance(keys=["cd" * 32])
            with pytest.raises(GitRefused, match="can't be read"):
                await place.accounts.token("ana", place.server)

    asyncio.run(check())


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"url": "http://github.example.com"}, "use https"),
        ({"places": '["https://github.com/acme"]'}, "like an organization"),
        ({"places": "[]"}, "must be a list"),
        ({"places": '["../acme"]'}, "like an organization"),
        ({"more": "push_limit_mb = 0"}, "whole number"),
        ({"more": 'public_pushes = "yes"'}, "true or false"),
        ({"more": 'token = "x"'}, "use only"),
    ],
)
def test_mistakes_in_the_settings_are_found(tmp_path, change, message):
    with pytest.raises(SettingsError, match=message):
        settings_file(tmp_path, **change)


@pytest.mark.parametrize(
    ("url", "api"),
    [
        ("https://github.com", "https://api.github.com"),
        ("https://acme.ghe.com", "https://api.acme.ghe.com"),
        ("https://git.example.com", "https://git.example.com/api/v3"),
    ],
)
def test_where_githubs_api_is(tmp_path, url, api):
    assert settings_file(tmp_path, url).git_servers["github"].api == api


def test_names_are_compared_without_upper_and_lower_case_and_as_a_whole():
    from statsforge_gateway.git import allowed

    places = ("acme-fraud", "acme-shared/macros")
    assert allowed("Acme-Fraud/Reports", places) and allowed("acme-shared/macros", places)
    assert not allowed("acme-fraud-two/reports", places) and not allowed("acme-shared/macros-two", places)


def test_a_name_cannot_change_gits_settings():
    options = {"gateway": "http://gateway", "servers": {"github": "https://github.com"}}
    person = {"name": 'x"\n[core]\n\tsshCommand = bad', "email": "x\\"}
    text = config(options, person)
    assert "\n[core]" not in text and '\\"[core]' in text and 'email = "x\\\\"' in text
