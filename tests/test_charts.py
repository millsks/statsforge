"""Charts from the visualization pack, in a real browser without internet access. `pixi run check-charts` runs it."""

import json
import os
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
# What sessions get. This environment doesn't have the package that sets it.
SPAWNERS = runpy.run_path(str(ROOT / "packages/spawners/src/statsforge_spawners/__init__.py"))


@pytest.fixture
def lab(tmp_path):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    (tmp_path / "work").mkdir()
    example = (ROOT / "examples/packs/visualization.ipynb").read_text()
    (tmp_path / "work" / "charts.ipynb").write_text(example)
    library = {"fraud": {"kind": "sas", "path": str(ROOT / "examples/libraries/fraud")}}
    environment = {"HOME": str(tmp_path), "PATH": f"{PACK}/bin:{os.defpath}", **SPAWNERS["SESSION_ENVIRONMENT"]}
    environment["STATSFORGE_LIBRARIES"] = json.dumps(library)
    root = ["--allow-root"] if os.geteuid() == 0 else []
    options = [f"--port={port}", "--no-browser", "--IdentityProvider.token=t", f"--ServerApp.root_dir={tmp_path}/work"]
    with open(tmp_path / "log.txt", "w") as log:
        command = [PACK / "bin/python", "-m", "jupyterlab", *options, *root]
        process = subprocess.Popen(command, env=environment, stdout=log, stderr=log)
    url = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            urllib.request.urlopen(f"{url}/api?token=t", timeout=2)  # noqa: S310
            break
        except OSError:
            time.sleep(0.5)
    yield url
    process.kill()
    process.wait()


def test_charts_appear_without_the_internet(lab):
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_page(viewport={"width": 1100, "height": 2600})  # tall, so every cell is drawn

        def only_this_computer(route):
            local = route.request.url.startswith((lab, "data:", "blob:"))
            route.continue_() if local else route.abort()

        page.route("**/*", only_this_computer)
        page.goto(f"{lab}/lab/tree/charts.ipynb?token=t")
        page.wait_for_selector("text=/ipykernel.{1,5}Idle/", timeout=90_000)
        page.get_by_role("menuitem", name="Run", exact=True).click()
        page.get_by_text("Run All Cells", exact=True).click()

        page.wait_for_selector(".js-plotly-plot .bars path", timeout=90_000)
        page.wait_for_selector(".vega-embed svg", timeout=60_000)  # Altair
        page.wait_for_selector("text=Alerts: 3", timeout=60_000)  # Panel
        # Moving the slider runs Python again. No alert is for 1,000 or more.
        page.locator(".noUi-handle").focus()
        page.keyboard.press("End")
        page.wait_for_selector("text=Alerts: 0", timeout=30_000)
        if folder := os.environ.get("STATSFORGE_PICTURES"):
            page.screenshot(path=f"{folder}/charts.png")
        browser.close()
