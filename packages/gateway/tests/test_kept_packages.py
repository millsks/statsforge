"""Packages stay available to old runs after their source has deleted them, and to nobody else."""

import asyncio
import base64
import hashlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import unquote

import pytest

pytest.importorskip("aiohttp")

import aiohttp
from statsforge_gateway.access import Caller
from statsforge_gateway.kept_packages import locate
from statsforge_gateway.packages import SharedSecrets, make_app, make_client, make_kept
from statsforge_hub.settings import load_settings
from tornado import web
from tornado.httpserver import HTTPServer
from tornado.testing import bind_unused_port

ROOT = Path(__file__).parents[3]
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
SOURCES = """
[package_gateway]
url = "http://gateway:8083"
copies = "kept"

[package_sources.internal]
kind = "conda"
url = "{upstream}/conda/internal"
sign_in = "shared"
username = "robot"
teams = ["retail-banking/fraud-analytics"]

[package_sources.licensed]
kind = "conda"
url = "{upstream}/conda/licensed"
sign_in = "personal"

[package_sources.python]
kind = "pypi"
url = "{upstream}/pypi/python/simple"
files = ["{upstream}/files"]
"""


class Hub:
    def __init__(self):
        self.answer = {"complete": True, "packages": []}

    async def caller(self, token):
        run = token.startswith("run-")
        team = CREDIT if "credit" in token else FRAUD
        return Caller("job:x" if run else "ana", team, True, frozenset(), token if run else "")

    async def repeat(self, run):
        return {"repeat": run != "scheduled"}

    async def packages_needed(self):
        return self.answer


class Upstream(web.RequestHandler):
    def initialize(self, files, seen):
        self.files, self.seen = files, seen

    def get(self, path):
        self.seen.append((path, self.request.headers.get("Authorization")))
        status = self.files.get(path, 404)
        if isinstance(status, int):
            raise web.HTTPError(status)
        self.finish(status)

    head = get

    def log_exception(self, *_):
        pass


def basic(username, password):
    return "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()


def sha(content):
    return hashlib.sha256(content).hexdigest()


@asynccontextmanager
async def running(folder):
    files, seen, hub = {}, [], Hub()
    socket, port = bind_unused_port()
    upstream = f"http://127.0.0.1:{port}"
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8").partition("# --- Packages")[0]
    text = text.replace("git.github = ", "# ")
    text = text.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    (folder / "statsforge.toml").write_text(text + SOURCES.format(upstream=upstream), encoding="utf-8")
    settings = load_settings(folder / "statsforge.toml")
    (folder / "secrets").mkdir()
    (folder / "secrets/internal").write_text("hush")
    shared = SharedSecrets(folder / "secrets")
    source = HTTPServer(web.Application([("/(.*)", Upstream, {"files": files, "seen": seen})]))
    source.add_socket(socket)
    socket, port = bind_unused_port()
    async with make_client() as client, aiohttp.ClientSession(trust_env=False) as browser:
        kept = make_kept(settings, hub, shared, client)
        gateway = HTTPServer(make_app(settings, hub, shared, client, kept))
        gateway.add_socket(socket)

        async def get(path, token="run-1", method="GET"):  # noqa: S107
            address = aiohttp.client.URL(f"http://127.0.0.1:{port}/{path}", encoded=True)
            async with browser.request(method, address, headers={"Authorization": basic(token, "")}) as answer:
                return answer.status, await answer.read()

        get.files, get.seen, get.hub, get.kept, get.source, get.upstream = files, seen, hub, kept, source, upstream
        yield get
        gateway.stop()
        source.stop()


def go(folder, scenario):
    async def all_of_it():
        async with running(folder) as get:
            await scenario(get)

    asyncio.run(all_of_it())


def need(get, *paths, keep=True):
    """As the hub would, with what the source has now."""
    get.hub.answer["packages"] = [
        {"url": f"{get.upstream}/{path}", "sha256": sha(get.files[unquote(path)]), "keep": keep} for path in paths
    ]


CONDA, WHEEL = "conda/internal/noarch/a-1.conda", "files/ab/torch-1%2Bcpu.whl"


def test_a_run_still_gets_what_the_source_has_deleted(tmp_path):
    async def scenario(get):
        get.files |= {CONDA: b"conda", unquote(WHEEL): b"wheel", "pypi/python/packages/b-1.whl": b"near"}
        need(get, CONDA, WHEEL, "pypi/python/packages/b-1.whl")
        await get.kept.look()
        assert (CONDA, "Basic " + base64.b64encode(b"robot:hush").decode()) in get.seen
        ours = {
            "conda/internal/noarch/a-1.conda": b"conda",
            f"pypi/python/files/{get.upstream.removeprefix('http://')}/{WHEEL}": b"wheel",
            "pypi/python/files/-/packages/b-1.whl": b"near",
        }
        before = len(get.seen)
        await get.kept.look()
        assert len(get.seen) == before  # each one only once
        get.files.clear()
        for path, content in ours.items():
            assert await get(path) == (200, content), path
            assert await get(path, method="HEAD") == (200, b"")
            assert (await get(path, "ana"))[0] == 404  # a withdrawn package is gone for everyone else
            assert (await get(path, "run-scheduled"))[0] == 404
        assert (await get("conda/internal/noarch/a-1.conda", "run-credit"))[0] == 404  # not a source of theirs
        assert (await get("conda/internal/noarch/a-2.conda"))[0] == 404
        # A company can block a package. Then our copy is no way around it.
        get.files[CONDA] = 403
        assert (await get(CONDA))[0] == 403
        get.files[CONDA] = b"new"  # the source always comes first
        assert await get(CONDA) == (200, b"new")
        get.source.stop()
        await get.source.close_all_connections()
        assert await get(CONDA) == (200, b"conda")

    go(tmp_path, scenario)


def test_copies_go_when_no_run_needs_them(tmp_path):
    async def scenario(get):
        other = "conda/internal/noarch/b-1.conda"
        get.files |= {CONDA: b"a", other: b"b"}
        need(get, CONDA, other)
        await get.kept.look()
        need(get, CONDA, keep=False)  # its team turned it off
        get.hub.answer["complete"] = False
        await get.kept.look()
        assert len(get.kept._have()) == 2
        get.hub.answer["complete"] = True
        (tmp_path / "kept/internal/noarch/left.part").write_text("half")
        await get.kept.look()
        assert [file.name.rpartition(".")[0] for file in get.kept._have()] == ["a-1.conda"]
        assert not (tmp_path / "kept/internal/noarch/left.part").exists()

    go(tmp_path, scenario)


def test_what_cannot_be_kept_is_said_once(tmp_path, caplog):
    caplog.set_level(logging.WARNING, "statsforge.packages")

    async def scenario(get):
        get.files[CONDA] = b"right"
        need(get, CONDA)
        get.files[CONDA] = b"wrong"
        more = ("https://elsewhere.example/x.conda", f"{get.upstream}/conda/internal/noarch/gone.conda")
        get.hub.answer["packages"] += [{"url": url, "sha256": "0" * 64, "keep": True} for url in more]
        no_hash = {"url": f"{get.upstream}/conda/internal/noarch/none.conda", "sha256": "", "keep": True}
        climbs = {"url": f"{get.upstream}/conda/internal/../../x.conda", "sha256": "0" * 64, "keep": True}
        team = {"url": "http://gateway:8083/team/a/b/noarch/x.conda", "sha256": "0" * 64, "keep": True}
        get.hub.answer["packages"] += [no_hash, climbs, team]
        for _ in range(2):
            await get.kept.look()
        assert get.kept._have() == set() and len(get.seen) == 2

    go(tmp_path, scenario)
    said = caplog.text
    assert len([one for one in caplog.records if one.name == "statsforge.packages"]) == 4, said
    for part in ("isn't what the lock file says", "isn't from a package source", "answered 404", "no SHA-256"):
        assert part in said
    assert "hush" not in said


def test_a_new_run_is_noticed_at_once(tmp_path):
    async def scenario(get):
        get.files[CONDA] = b"a"
        looking = asyncio.create_task(get.kept.look_often())
        await asyncio.sleep(0.1)
        need(get, CONDA)
        await get(CONDA, "ana")
        assert not get.kept._used.is_set()
        await get(CONDA)
        where = get.kept.settings.sources["internal"], "noarch/a-1.conda"
        for _ in range(100):
            if get.kept.find(*where):  # _have() deletes unfinished files
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("No copy was made")
        looking.cancel()

    go(tmp_path, scenario)


def test_addresses_in_lock_files(tmp_path):
    async def scenario(get):
        settings = get.kept.settings

        def found(address):
            place = locate(settings, address)
            return place and (place[0].name, place[1])

        assert found("http://gateway:8083/conda/internal/noarch/a.conda") == ("internal", "noarch/a.conda")
        assert found("http://gateway:8083/pypi/python/files/-/packages/b.whl#x") == ("python", "files/-/packages/b.whl")
        host = get.upstream.removeprefix("http://")
        assert found(f"{get.upstream}/files/c.whl") == ("python", f"files/{host}/files/c.whl")
        assert found(f"{get.upstream}/conda/internal-2/a.conda") is None
        assert found(f"{get.upstream}/conda/licensed/a.conda") is None

    go(tmp_path, scenario)
