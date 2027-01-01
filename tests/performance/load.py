"""How many people can one Statsforge serve? Signs many made-up people in, starts their sessions, and reads data.

The hub, the proxy, the gateways and the database are the real ones, in a copy of their own under ``.dev/load``. Most
sessions are stand-ins. They take almost no memory, and talk to the hub and the gateway as often as JupyterLab does. So
this finds the limits of what everyone shares. ``--real`` adds sessions with JupyterLab, to see what one of those needs.

    pixi run load-test --people 200
"""

import argparse
import asyncio
import json
import os
import platform
import random
import shutil
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import aiohttp.web
import jupyterhub
import psutil
import psycopg

ROOT = Path(__file__).parents[2]
SITE = ROOT / ".dev" / "load"
URL = "http://127.0.0.1:28000"
HUB = "http://127.0.0.1:28081"
GATEWAY = "http://127.0.0.1:28082"
PORTS = {8000: 28000, 8090: 28090, 8082: 28082, 8083: 28083, 5433: 25433, 8025: 28025, 8091: 28091}
TEAM_SIZE = 10
TABLE_ROWS, LARGE_ROWS = 50_000, 1_000_000
ACTIVITY = 300  # seconds between what a session tells the hub, as in JupyterHub
# What people do in a minute of work: look at a table, read a part of it, or ask for totals.
READS = {
    "look": {"limit": 500},
    "part": {"where": [["region", "=", "EAST"]]},
    "totals": {"by": ["region"], "stats": [["amount", "sum"], ["amount", "mean"]]},
}
# The local sign-in service answers at once, and a company's doesn't. Nothing else in this process serves pages.
START = """
import asyncio
from statsforge.main import main
from tornado import web

async def prepare(self):
    await asyncio.sleep({delay})

web.RequestHandler.prepare = prepare
raise SystemExit(main(["dev"]))
"""
# The database sorts a million rows for this, and hardly anything travels.
SLOW = {"by": ["account"], "stats": [["amount", "mean"]], "limit": 10}
STAND_IN = """#!/bin/sh
# A session that only says where it is. The load test answers for it.
umask 077
env > "{folder}/$$.new" && mv "{folder}/$$.new" "{folder}/$$.env"
exec sleep 1000000
"""


def spread(times: list[float]) -> dict:
    """Half were faster than ``middle``, and 95 in 100 were faster than ``p95``."""
    ordered = sorted(times)
    if not ordered:
        return {"count": 0}
    at = lambda share: round(ordered[min(len(ordered) - 1, int(len(ordered) * share))], 3)  # noqa: E731
    return {"count": len(ordered), "middle": at(0.5), "p95": at(0.95), "slowest": round(ordered[-1], 3)}


def prepare(people: int, real: int) -> dict[str, str]:
    """A copy of Statsforge with its own ports and data. Returns the team of each person."""
    shutil.rmtree(SITE, ignore_errors=True)
    (SITE / "seen").mkdir(parents=True)
    for name in (".pixi", "pixi.toml", "packs"):
        (SITE / name).symlink_to(ROOT / name)
    environments = SITE / "environments"
    stand_in = environments / "data-science" / "bin"
    stand_in.mkdir(parents=True)
    for name in ("python", "jupyterhub-singleuser"):
        (stand_in / name).write_text(STAND_IN.format(folder=SITE / "seen"))
        (stand_in / name).chmod(0o755)
    (environments / "visualization").symlink_to(ROOT / ".pixi" / "envs" / "data-science")

    text = (ROOT / "statsforge.toml").read_text()
    for old, new in PORTS.items():
        text = text.replace(f":{old}", f":{new}").replace(f"port = {old}", f"port = {new}")
    text = text.replace("[hub]\n", '[hub]\nenvironments_dir = "environments"\n', 1)
    text = text.replace(
        "recheck_access_seconds = 300", "recheck_access_seconds = 300\ninternal_port = 28081\nproxy_api_port = 28001"
    )
    text = text.replace('starter_files = "examples/notebooks"', "", 1)
    text += f'\n[organizations.load]\ntitle = "Load test"\nmax_sessions = {people + real + 1}\n'
    text += 'packs = ["data-science", "visualization"]\n'
    who, teams = {}, [f"team-{number:03}" for number in range((people + real - 1) // TEAM_SIZE + 1)]
    for team, members in zip(teams, batched(range(people + real), TEAM_SIZE, strict=False), strict=True):
        text += f'\n[organizations.load.teams.{team}]\ntitle = "{team}"\nmax_sessions = {2 * TEAM_SIZE}\n'
        text += f'libraries.data = {{ kind = "postgres", schema = "{team.replace("-", "_")}" }}\n'
        who |= {f"load{number:04}": f"load/{team}" for number in members}
    (SITE / "statsforge.toml").write_text(text)
    (SITE / ".dev").mkdir()
    grants = {name: [f"statsforge:{team.replace('/', ':')}:member"] for name, team in who.items()}
    (SITE / ".dev" / "users.json").write_text(json.dumps(grants))

    database = SITE / "examples" / "database"
    database.mkdir(parents=True)
    row = (
        "SELECT n AS id, (random() * 10000)::numeric(12, 2) AS amount, "
        "(ARRAY['EAST', 'WEST', 'NORTH', 'SOUTH', 'CENTRAL', 'ABROAD', 'ONLINE', 'BRANCH', 'PARTNER', 'OTHER'])"
        "[1 + n % 10] AS region, date '2026-01-01' + n % 365 AS opened, md5(n::text) AS account "
        "FROM generate_series(1, {}) n"
    )
    for team in teams:
        schema = team.replace("-", "_")
        made = [f"CREATE TABLE {schema}.trades AS {row.format(TABLE_ROWS)};"]
        if team == teams[0]:
            made.append(f"CREATE TABLE {schema}.large AS {row.format(LARGE_ROWS)};")
        (database / f"{schema}.sql").write_text("\n".join(made))
    return who


class Parts:
    """Memory and processor time of each part of Statsforge, and of this test."""

    NAMES = {
        "hub": "jupyterhub -f",
        "proxy": "configurable-http-proxy",
        "data gateway": "statsforge_gateway.server",
        "package gateway": "statsforge_gateway.packages",
        "database": "postgres",
    }

    def __init__(self, main: int):
        self.found = {name: [] for name in self.NAMES} | {"this test": [psutil.Process()]}
        for process in psutil.Process(main).children(recursive=True):
            command = " ".join(process.cmdline())
            for name, words in self.NAMES.items():
                if words in command and name != "database":
                    self.found[name].append(process)
        pid = next(SITE.glob(".dev/**/postmaster.pid")).read_text().split()[0]
        self.database = psutil.Process(int(pid))

    def look(self) -> dict:
        self.found["database"] = [self.database, *self.database.children()]
        seen = {}
        for name, processes in self.found.items():
            memory = seconds = 0
            for process in processes:
                try:
                    # Parts of a database share memory, which would count many times.
                    memory += getattr(process.memory_full_info(), "pss", 0) or process.memory_info().rss
                    used = process.cpu_times()
                    seconds += used.user + used.system
                except psutil.Error:
                    continue
            seen[name] = {"memory_mb": round(memory / 2**20), "seconds": seconds}
        seen["database"]["connections"] = len(self.found["database"])
        return seen | {"at": time.monotonic()}

    @staticmethod
    def between(before: dict, after: dict) -> dict:
        """``cores`` is 1 when a part kept one processor core busy. The hub and the gateway can't use more."""
        passed = after["at"] - before["at"]
        return {
            name: {
                "memory_mb": about["memory_mb"],
                "cores": round(max(0, about["seconds"] - before[name]["seconds"]) / passed, 2),
            }
            for name, about in after.items()
            if name != "at"
        }


class Person:
    def __init__(self, name: str, team: str, pack: str):
        self.name, self.team, self.pack = name, team, pack
        self.token = ""
        self.browser = aiohttp.ClientSession(
            cookie_jar=aiohttp.CookieJar(unsafe=True), timeout=aiohttp.ClientTimeout(total=300)
        )

    def cookie(self, path: str) -> str:
        found = (one for one in self.browser.cookie_jar if one.key == "_xsrf")
        return next(one.value for one in found if one["path"].rstrip("/") == path.rstrip("/"))

    async def sign_in(self):
        async with self.browser.get(f"{URL}/hub/oauth_login") as page:
            address = str(page.url)
        async with self.browser.get(f"{address}&user={self.name}") as page:
            if page.status != 200 or "/hub/" not in str(page.url):
                raise RuntimeError(f"{self.name} couldn't sign in: {page.status}")

    async def start(self, sessions: Sessions):
        """Until the session answers."""
        address = f"{URL}/hub/spawn/{self.name}"
        async with self.browser.get(address) as page:
            await page.read()
        form = {"team": self.team, f"pack:{self.team}": self.pack, "_xsrf": self.cookie("/hub/")}
        async with self.browser.post(address, data=form, allow_redirects=False) as page:
            if page.status != 302:
                raise RuntimeError(f"{self.name} couldn't start: {page.status} {(await page.text())[-500:]}")
        for _ in range(240):
            async with self.browser.get(f"{URL}/hub/api/users/{self.name}") as page:
                found = await page.json()
            server = (found.get("servers") or {}).get("") or {}
            if server.get("ready"):
                break
            await asyncio.sleep(0.25)
        else:
            raise RuntimeError(f"{self.name}'s session never became ready")
        if self.pack == "data-science":
            self.token = sessions.tokens[self.name]

    async def home(self):
        async with self.browser.get(f"{URL}/hub/home") as page:
            await page.read()
            page.raise_for_status()


class Sessions:
    """Answers for every stand-in, and does for it what JupyterLab would do by itself."""

    def __init__(self):
        self.tokens, self.runners, self.tasks, self.errors, self.answering = {}, [], [], [], []
        # As in the library, each read has a connection of its own.
        self.client = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=0, force_close=True), timeout=aiohttp.ClientTimeout(total=300)
        )

    async def watch(self):
        seen = set()
        while True:
            for file in (SITE / "seen").glob("*.env"):
                if file not in seen:
                    seen.add(file)
                    lines = (line.partition("=") for line in file.read_text().splitlines())
                    self.answering.append(asyncio.create_task(self.answer({name: value for name, _, value in lines})))
            await asyncio.sleep(0.05)

    async def answer(self, environment: dict):
        name, token = environment["JUPYTERHUB_USER"], environment["JUPYTERHUB_API_TOKEN"]

        async def reply(request):
            return aiohttp.web.json_response({}, headers={"X-JupyterHub-Version": jupyterhub.__version__})

        runner = aiohttp.web.ServerRunner(aiohttp.web.Server(reply))
        await runner.setup()
        port = urlsplit(environment["JUPYTERHUB_SERVICE_URL"]).port
        for _ in range(50):
            try:
                await aiohttp.web.TCPSite(runner, "127.0.0.1", port).start()
                break
            except OSError:  # one of our own many connections has just used it
                await asyncio.sleep(0.2)
        else:
            self.errors.append(f"{name}'s port stayed in use")
        self.runners.append(runner)
        self.tokens[name] = token
        self.tasks.append(asyncio.create_task(self.tell(name, token)))

    async def tell(self, name: str, token: str):
        headers = {"Authorization": f"token {token}"}
        await asyncio.sleep(random.uniform(0, ACTIVITY))  # noqa: S311
        while True:
            now = datetime.now(UTC).isoformat()
            body = {"servers": {"": {"last_activity": now}}, "last_activity": now}
            await self.post(f"{HUB}/hub/api/users/{name}/activity", body, headers)
            await self.post(f"{HUB}/hub/api/statsforge/usage", {"memory": 300 << 20}, headers)
            await asyncio.sleep(ACTIVITY)

    async def post(self, address, body, headers):
        try:
            async with self.client.post(address, json=body, headers=headers) as answer:
                if answer.status >= 400:
                    self.errors.append(f"{urlsplit(address).path}: {answer.status}")
        except (aiohttp.ClientError, TimeoutError) as error:
            self.errors.append(f"{urlsplit(address).path}: {type(error).__name__}")

    async def read(self, token: str, request: dict, table: str = "trades") -> tuple[float, int]:
        """Seconds and bytes."""
        began, size = time.monotonic(), 0
        address = f"{GATEWAY}/v1/libraries/data/tables/{table}"
        async with self.client.post(address, json=request, headers={"Authorization": f"token {token}"}) as answer:
            if answer.status != 200:
                raise RuntimeError(f"A read was refused: {answer.status} {await answer.text()}")
            async for chunk in answer.content.iter_any():
                size += len(chunk)
        return time.monotonic() - began, size

    async def close(self):
        for task in self.tasks:
            task.cancel()
        for runner in self.runners:
            await runner.cleanup()
        await self.client.close()


class Test:
    def __init__(self, options, main: int, who: dict[str, str]):
        self.options, self.parts, self.failed = options, Parts(main), []
        packs = ["data-science"] * options.people + ["visualization"] * options.real
        self.people = [Person(*about, pack) for about, pack in zip(who.items(), packs, strict=True)]
        self.stand_ins, self.real = self.people[: options.people], self.people[options.people :]
        self.sessions = Sessions()

    async def timed(self, work, times: list):
        began = time.monotonic()
        try:
            await work
            times.append(time.monotonic() - began)
        except (aiohttp.ClientError, RuntimeError, KeyError, TimeoutError) as error:
            self.failed.append(f"{type(error).__name__}: {error}"[:300])

    async def morning(self, people, at_once: int) -> dict:
        """Everyone signs in and starts a session, so many at a time."""
        signing, starting, turns = [], [], asyncio.Semaphore(at_once)

        async def arrive(person):
            async with turns:
                await self.timed(person.sign_in(), signing)
                await self.timed(person.start(self.sessions), starting)

        before, began = self.parts.look(), time.monotonic()
        await asyncio.gather(*(arrive(person) for person in people))
        passed = time.monotonic() - began
        return {
            "at_once": at_once,
            "seconds": round(passed, 1),
            "sessions_per_minute": round(len(starting) / passed * 60),
            "sign_in": spread(signing),
            "start": spread(starting),
            "parts": self.parts.between(before, self.parts.look()),
        }

    async def working(self, seconds: int, pause: float) -> dict:
        """Everyone reads something, thinks, and reads again. Sometimes they open the hub's page."""
        times = {name: [] for name in (*READS, "hub page", "sign in")}
        until = time.monotonic() + seconds

        async def work(person):
            await asyncio.sleep(random.uniform(0, pause))  # noqa: S311
            while time.monotonic() < until:
                kind = random.choice([*READS] * 3 + ["hub page"])  # noqa: S311
                reading = person.home() if kind == "hub page" else self.sessions.read(person.token, READS[kind])
                await self.timed(reading, times[kind])
                await asyncio.sleep(random.uniform(0.5, 1.5) * pause)  # noqa: S311

        async def arrive():
            """Someone signs in every few seconds, from another browser."""
            while time.monotonic() < until:
                known = random.choice(self.stand_ins)  # noqa: S311
                person = Person(known.name, known.team, known.pack)
                await self.timed(person.sign_in(), times["sign in"])
                await person.browser.close()
                await asyncio.sleep(3)

        before = self.parts.look()
        await asyncio.gather(arrive(), *(work(person) for person in self.stand_ins if person.token))
        parts = self.parts.between(before, self.parts.look())
        return {"pause": pause, "seconds": seconds, **{name: spread(each) for name, each in times.items()}} | {
            "parts": parts
        }

    async def rush(self, at_once: int, seconds: int, kind: str) -> dict:
        """As many reads as will go."""
        times, tokens = [], [person.token for person in self.stand_ins if person.token]
        until = time.monotonic() + seconds

        async def work():
            while time.monotonic() < until:
                await self.timed(self.sessions.read(random.choice(tokens), READS[kind]), times)  # noqa: S311

        before, began = self.parts.look(), time.monotonic()
        await asyncio.gather(*(work() for _ in range(at_once)))
        passed = time.monotonic() - began
        parts = self.parts.between(before, self.parts.look())
        return {"kind": kind, "at_once": at_once, "per_second": round(len(times) / passed, 1)} | {
            "time": spread(times),
            "parts": parts,
        }

    async def large(self, at_once: int, request: dict) -> dict:
        """A table with a million rows, whole, or a question about all of it. Someone else keeps reading a little."""
        token, sizes, times = self.stand_ins[0].token, [], []

        async def read():
            sizes.append((await self.sessions.read(token, request, "large"))[1])

        quick, going = [], True

        async def someone_else():
            while going:
                await self.timed(self.sessions.read(self.stand_ins[-1].token, READS["look"]), quick)
                await asyncio.sleep(0.5)

        before, other = self.parts.look(), asyncio.create_task(someone_else())
        most = 0

        async def watch():
            nonlocal most
            while going:
                most = max(most, self.parts.look()["data gateway"]["memory_mb"])
                await asyncio.sleep(0.5)

        watching = asyncio.create_task(watch())
        await asyncio.gather(*(self.timed(read(), times) for _ in range(at_once)))
        going = False
        await asyncio.gather(other, watching)
        parts = self.parts.between(before, self.parts.look())
        return {"rows": LARGE_ROWS, "at_once": at_once, "mb_each": round(max(sizes, default=0) / 2**20)} | {
            "time": spread(times),
            "small_reads_meanwhile": spread(quick),
            "gateway_most_memory_mb": most,
            "parts": parts,
        }

    async def jupyterlab(self) -> dict:
        """What sessions with the real JupyterLab need, without a notebook and with one that has loaded pandas."""
        started = await self.morning(self.real, 1)
        await asyncio.sleep(20)

        def memory():
            found = []
            for person in self.real:
                home, total = str(SITE / ".dev" / "sessions" / person.name), 0
                for process in psutil.process_iter():
                    try:
                        if process.environ().get("HOME", "").startswith(home):
                            total += process.memory_full_info().pss if sys.platform == "linux" else 0
                    except psutil.Error, OSError:
                        continue
                found.append(round(total / 2**20))
            return found

        alone = memory()
        for person in self.real:
            await self.notebook(person)
        return {"start": started["start"], "memory_mb": alone, "with_a_notebook_mb": memory()}

    async def notebook(self, person: Person):
        base = f"{URL}/user/{person.name}"
        async with person.browser.get(f"{base}/lab") as page:
            await page.read()
        headers = {"X-XSRFToken": person.cookie(f"/user/{person.name}/")}
        async with person.browser.post(f"{base}/api/kernels", json={"name": "python3"}, headers=headers) as page:
            page.raise_for_status()
            kernel = (await page.json())["id"]
        code = "import pandas, pyarrow, scipy.stats, statsforge_sas.procedures\nprint('loaded')"
        message = {
            "header": {"msg_id": "one", "msg_type": "execute_request", "username": "", "session": "load"},
            "parent_header": {},
            "metadata": {},
            "content": {"code": code, "silent": False},
            "channel": "shell",
        }
        async with person.browser.ws_connect(f"{base}/api/kernels/{kernel}/channels") as socket:
            await socket.send_json(message)
            async with asyncio.timeout(120):
                async for answer in socket:
                    found = answer.json()
                    if found["msg_type"] == "execute_reply":
                        if found["content"]["status"] != "ok":
                            raise RuntimeError(f"The notebook failed: {found['content']}")
                        return

    async def run(self) -> dict:
        options, found = self.options, {}

        async def part(name, work):
            print(f"{name} ...", flush=True)
            found[name] = await work
            print(json.dumps(found[name], indent=1) if options.verbose else "  done", flush=True)

        watching = asyncio.create_task(self.sessions.watch())
        try:
            await part("morning", self.morning(self.stand_ins, options.at_once))
            if not any(person.token for person in self.stand_ins):
                raise SystemExit("No session started:\n" + "\n".join(self.failed[:5]))
            await asyncio.sleep(options.seconds / 3)
            await part("working", self.working(options.seconds, options.pause))
            rushes = []
            for kind, at_once in (("look", 4), ("look", 32), ("part", 8), ("totals", 8)):
                rushes.append(self.rush(at_once, options.seconds // 3, kind))
            for number, rush in enumerate(rushes):
                await part(f"rush {number + 1}", rush)
            await part("one large read", self.large(1, {}))
            await part("four large reads", self.large(4, {}))
            await part("many slow questions", self.large(24, SLOW))
            if self.real:
                await part("jupyterlab", self.jupyterlab())
        finally:
            watching.cancel()
            await self.sessions.close()
            for person in self.people:
                await person.browser.close()
        return found


def table(found: dict) -> str:
    """The results as Markdown, for people."""
    lines = ["| | Number | Middle | 95 in 100 | Slowest |", "|---|---|---|---|---|"]

    def row(name, about):
        if about.get("count"):
            times = " | ".join(f"{about[each]} s" for each in ("middle", "p95", "slowest"))
            lines.append(f"| {name} | {about['count']} | {times} |")

    row("Sign in", found["morning"]["sign_in"])
    row("Start a session", found["morning"]["start"])
    row("Sign in while others work", found["working"]["sign in"])
    row("Open the hub's page", found["working"]["hub page"])
    row("Look at a table", found["working"]["look"])
    row("Read 5,000 rows", found["working"]["part"])
    row("Totals of a table", found["working"]["totals"])
    row("Read a million rows", found["one large read"]["time"])
    row("The same, four at once", found["four large reads"]["time"])
    row("A small read meanwhile", found["four large reads"]["small_reads_meanwhile"])
    row("24 slow questions at once", found["many slow questions"]["time"])
    row("A small read meanwhile", found["many slow questions"]["small_reads_meanwhile"])
    if "jupyterlab" in found:
        row("Start JupyterLab", found["jupyterlab"]["start"])
    lines += ["", "| Part | Memory | Cores in the morning | Cores while people work |", "|---|---|---|---|"]
    for name, about in found["working"]["parts"].items():
        busy = found["morning"]["parts"][name]["cores"]
        lines.append(f"| {name.capitalize()} | {about['memory_mb']} MB | {busy} | {about['cores']} |")
    lines += ["", "| As many reads as will go | At once | In a second | Gateway's cores |", "|---|---|---|---|"]
    for name, about in found.items():
        if name.startswith("rush"):
            cores = about["parts"]["data gateway"]["cores"]
            lines.append(f"| {about['kind']} | {about['at_once']} | {about['per_second']} | {cores} |")
    return "\n".join(lines)


def wait(process, log: Path):
    for _ in range(600):
        if "Ready at" in log.read_text():
            return
        if process.poll() is not None:
            break
        time.sleep(0.5)
    raise SystemExit("Statsforge didn't start:\n" + log.read_text()[-3000:])


def main():
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--people", type=int, default=50, help="sessions that are stand-ins")
    parser.add_argument("--real", type=int, default=0, help="sessions with JupyterLab, each with about 400 MB")
    parser.add_argument("--at-once", type=int, default=10, help="how many people start in the same moment")
    parser.add_argument("--seconds", type=int, default=60, help="how long people work")
    parser.add_argument("--pause", type=float, default=30, help="seconds between the reads of one person")
    parser.add_argument("--sign-in-delay", type=float, default=0.2, help="seconds the sign-in service takes")
    parser.add_argument("--verbose", action="store_true", help="show every number")
    options = parser.parse_args()
    if options.people < 1:
        parser.error("--people has to be at least 1")
    who = prepare(options.people, options.real)
    path = SITE / "log.txt"
    with path.open("w") as log:
        command = [sys.executable, "-c", START.format(delay=options.sign_in_delay)]
        process = subprocess.Popen(command, cwd=SITE, stdout=log, stderr=log)  # noqa: S603
    try:
        wait(process, path)
        address = "postgresql://postgres@127.0.0.1:25433/statsforge"
        password = (SITE / ".dev/run/password_postgres").read_text().strip()
        with psycopg.connect(address, password=password, autocommit=True) as database:
            database.execute("ANALYZE")

        async def run():
            test = Test(options, process.pid, who)
            return await test.run(), test.failed + test.sessions.errors

        found, errors = asyncio.run(run())
    finally:
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(120)
        except subprocess.TimeoutExpired:
            process.kill()
    memory = round(psutil.virtual_memory().total / 2**30)
    about = {"when": datetime.now(UTC).isoformat(timespec="seconds"), "cores": os.cpu_count(), "memory_gb": memory}
    about |= {"system": platform.platform(), **vars(options)}
    result = {"about": about, "errors": len(errors), "examples": errors[:10], **found}
    file = SITE.parent / "performance" / f"load-{options.people}.json"
    file.parent.mkdir(exist_ok=True)
    file.write_text(json.dumps(result, indent=1))
    print(f"\n{options.people} people, on {about['cores']} cores with {memory} GB\n\n{table(found)}\n")
    print(f"{len(errors)} errors. Everything is in {file.relative_to(ROOT)}.")
    for error in errors[:10]:
        print(" ", error)
    raise SystemExit(1 if errors else 0)


if __name__ == "__main__":
    main()
