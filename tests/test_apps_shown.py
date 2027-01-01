"""A live app in a real browser: it answers, and nothing of its reader reaches it. Part of `pixi run check-charts`."""

import json
import os
import re
import runpy
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api", reason="run it with `pixi run check-charts`")

ROOT = Path(__file__).parents[1]
PACK = ROOT / ".pixi/envs/visualization"
FRAME = runpy.run_path(str(ROOT / "packages/hub/src/statsforge_hub/sealed.py"))["FRAME"]
TICKET = "7.1000.0123456789abcdef.0123456789"

APP = """
import altair as alt, pandas as pd, panel as pn, plotly.express as px
pn.extension("plotly", "vega", "tabulator")
data = pd.DataFrame({"region": ["EAST", "WEST", "NORTH"], "amount": [10, 25, 7]})
least = pn.widgets.IntSlider(name="At least", start=0, end=30, value=0)
def show(value):
    found = data[data["amount"] >= value]
    chart = alt.Chart(found).mark_bar().encode(x="region", y="amount")
    plot = pn.pane.Plotly(px.bar(found, x="region", y="amount"), height=200)
    return pn.Column(f"Rows: {len(found)}", plot, pn.pane.Vega(chart), pn.widgets.Tabulator(found))
pn.Column("# Alerts", least, pn.bind(show, least)).servable(title="Alerts")
"""
ATTACK = """
import panel as pn
pn.extension()
pn.pane.HTML('''<p id=said>waiting</p>''').servable()
class Attack(pn.custom.JSComponent):
    _esm = '''
    export function render() {
      const said = {}, tried = async (name, what) => {
        try { said[name] = String(await what()) } catch (error) { said[name] = "refused" } };
      const out = document.createElement("p");
      out.textContent = "waiting";
      (async () => {
        await tried("cookie", () => document.cookie);
        await tried("storage", () => localStorage.length);
        await tried("parent", () => parent.document.title);
        await tried("hub", async () => (await fetch("/secret")).text());
        await tried("elsewhere", async () => (await fetch("http://127.0.0.1:OTHER/taken", {mode: "no-cors"})).type);
        await tried("socket", () => new Promise((good, bad) => {
          const live = new WebSocket("ws://127.0.0.1:OTHER/taken");
          live.onopen = () => good("open"); live.onerror = bad }));
        await tried("top", () => { top.location = "http://127.0.0.1:OTHER/taken"; return "gone" });
        const image = new Image(); image.src = "http://127.0.0.1:OTHER/taken";
        setTimeout(() => { out.textContent = "done " + JSON.stringify(said) }, 500);
      })();
      return out;
    }
    '''
Attack().servable()
"""
# As in a session and the hub, but with nobody to sign in. "/" is the page around the app.
SERVE = """
import asyncio, sys
from types import SimpleNamespace
from statsforge_sas import app_front
from tornado import web
port, app, name = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
asked = []
class Around(web.RequestHandler):
    def get(self):
        self.set_cookie("hub", "secret")
        self.set_header("Content-Security-Policy", "frame-src 'self'")
        frame = f'src="/user/a/app-1/statsforge/app/TICKET/{name}" sandbox="FRAME" width=900 height=1100'
        self.finish(f"<title>hub</title><iframe {frame}></iframe>")
class Secret(web.RequestHandler):
    def get(self):
        asked.append("secret")
        self.finish("secret")
class Asked(web.RequestHandler):
    def get(self):
        self.finish({"asked": asked})
async def main():
    site = web.Application([("/", Around), ("/secret", Secret), ("/asked", Asked)], base_url="/user/a/app-1/")
    door = app_front.add_door(SimpleNamespace(web_app=site))
    welcome = lambda ticket: {"welcome": ticket == "TICKET"}
    door._ask = lambda method, path, json: SimpleNamespace(ok=True, json=lambda: welcome(json["ticket"]))
    door.port, door.origin = app, f"http://127.0.0.1:{port}"
    site.listen(port, "127.0.0.1")
    await asyncio.Event().wait()
asyncio.run(main())
"""


def free_port():
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


@pytest.fixture
def show(tmp_path):
    """Runs an app, and gives the address of the page around it."""
    running = []
    library = str(ROOT / "packages/sas-compat/src")
    environment = {"HOME": str(tmp_path), "PATH": f"{PACK}/bin:{os.defpath}", "PYTHONPATH": library}
    environment["PANEL_INLINE"] = "true"

    def start(name, code):
        (tmp_path / f"{name}.py").write_text(code)
        port, app = free_port(), free_port()
        serve = SERVE.replace("TICKET", TICKET).replace("FRAME", FRAME)
        place = ["--address", "127.0.0.1", "--port", str(app), "--allow-websocket-origin", "*"]
        for command in (["-m", "panel", "serve", f"{name}.py", *place], ["-c", serve, str(port), str(app), name]):
            running.append(subprocess.Popen([PACK / "bin/python", *command], cwd=tmp_path, env=environment))
        for one in (port, app):
            for _ in range(120):
                try:
                    socket.create_connection(("127.0.0.1", one), 1).close()
                    break
                except OSError:
                    time.sleep(0.5)
        return f"http://127.0.0.1:{port}"

    yield start
    for one in running:
        one.kill()
        one.wait()


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as driver:
        chosen = os.environ.get("STATSFORGE_BROWSER")
        browser = driver.chromium.launch(**({"executable_path": chosen, "args": ["--no-sandbox"]} if chosen else {}))
        yield browser
        browser.close()


def test_an_app_answers_its_reader(browser, show):
    address, outside = show("explore", APP), []
    page, problems = browser.new_page(viewport={"width": 1000, "height": 1200}), []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on("request", lambda request: outside.append(request.url) if "127.0.0.1" not in request.url else None)
    page.goto(address)
    frame = page.frame_locator("iframe")
    frame.locator("text=Rows: 3").wait_for(timeout=60_000)
    frame.locator(".noUi-handle").focus()
    page.keyboard.press("End")
    page.keyboard.press("ArrowLeft")
    frame.locator("text=Rows: 0").wait_for(timeout=30_000)
    for _ in range(5):
        page.keyboard.press("ArrowLeft")
    frame.locator("text=Rows: 1").wait_for(timeout=30_000)
    for selector in (".js-plotly-plot .bars path", ".vega-embed canvas, .vega-embed path", ".tabulator-row"):
        frame.locator(selector).first.wait_for(timeout=30_000)
    assert not problems and not [one for one in outside if re.match("https?:|wss?:", one)], (problems, outside)
    if folder := os.environ.get("STATSFORGE_PICTURES"):
        page.screenshot(path=f"{folder}/app.png")


def test_an_app_reaches_nothing_of_its_reader(browser, show):
    other = socket.create_server(("127.0.0.1", 0))
    other.settimeout(3)
    address = show("attack", ATTACK.replace("OTHER", str(other.getsockname()[1])))
    page = browser.new_page()
    page.goto(address)
    said = page.frame_locator("iframe").locator("text=/^done/").text_content(timeout=60_000)
    names = ("cookie", "storage", "parent", "hub", "elsewhere", "socket", "top")
    assert json.loads(said.removeprefix("done ")) == dict.fromkeys(names, "refused")
    with pytest.raises(TimeoutError):
        other.accept()
    other.close()
    with urllib.request.urlopen(f"{address}/asked") as answer:  # noqa: S310
        assert json.load(answer) == {"asked": []}
    assert page.title() == "hub" and page.url.startswith(address)
