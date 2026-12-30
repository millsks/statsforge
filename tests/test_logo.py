"""People see Statsforge's logo and not Jupyter's, in a real browser. `pixi run check-logo` runs it."""

import os
import socket
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
OURS = ROOT / "packages/sas-compat/src/statsforge_sas/static"
JUPYTER = "[data-icon^='ui-components:jupyter']"


def test_the_copies_match_the_originals():
    originals = {file.name: file.read_bytes() for file in (ROOT / "images/svg").glob("*.svg")}
    copies = [
        *(ROOT / "packages/sas-compat/jupyter/logo/static").glob("*.svg"),
        *(ROOT / "packages/hub/src/statsforge_hub/logo").glob("*.svg"),
    ]
    assert len(copies) == 7
    for copy in copies:
        assert copy.read_bytes() == originals[copy.name], f"{copy} differs from images/svg"


@contextmanager
def lab(folder, **extra):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    folder.mkdir()
    environment = {name: value for name, value in os.environ.items() if not name.startswith("STATSFORGE_IDLE")}
    environment |= {"HOME": str(folder), **extra}
    root = ["--allow-root"] if os.geteuid() == 0 else []
    options = [f"--port={port}", "--no-browser", "--IdentityProvider.token=t", f"--ServerApp.root_dir={folder}"]
    with open(folder / "log.txt", "w") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "jupyterlab", *options, *root], env=environment, stdout=log, stderr=log
        )
    url = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            urllib.request.urlopen(f"{url}/api?token=t", timeout=2)  # noqa: S310
            break
        except OSError:
            time.sleep(0.5)
    try:
        yield url
    finally:
        process.kill()
        process.wait()


def picture(page, name):
    if folder := os.environ.get("STATSFORGE_PICTURES"):
        page.screenshot(path=f"{folder}/{name}.png")


def opened(browser, url, hold=False):
    """A new page. ``hold`` keeps the loading screen, by never answering a request that JupyterLab waits for."""
    page = browser.new_context(viewport={"width": 1100, "height": 700}).new_page()
    if hold:
        page.route("**/lab/api/workspaces/**", lambda route: None)
    page.goto(f"{url}/lab?token=t")
    return page


def background(page, selector):
    return page.locator(selector).evaluate("(node) => getComputedStyle(node).backgroundImage")


LOAD = """(url) => new Promise((done) => {
  const image = new Image();
  image.onload = () => done(image.naturalWidth > 0);
  image.onerror = () => done(false);
  image.src = url;
})"""
ADDRESS = "(link) => new URL(link.getAttribute('href'), location).href"


def loads(page, image):
    """Whether the picture behind something really loads."""
    return page.evaluate(LOAD, image.partition('url("')[2].partition('")')[0])


def test_a_session_shows_statsforge(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api", reason="run it with `pixi run check-logo`")

    with playwright.sync_playwright() as driver, lab(tmp_path / "session", STATSFORGE_IDLE_HOURS="4") as url:
        browser = driver.chromium.launch()

        # The loading screen
        page = opened(browser, url, hold=True)
        page.locator("#jupyterlab-splash").wait_for(timeout=60_000)
        image = background(page, "#jupyterlab-splash")
        assert "statsforge-logo.svg" in image and loads(page, image)
        assert not page.locator(JUPYTER).locator("visible=true").count()
        picture(page, "loading")
        page.evaluate("document.querySelector('#jupyterlab-splash').className = 'dark'")
        image = background(page, "#jupyterlab-splash")
        assert "statsforge-logo-dark.svg" in image and loads(page, image)
        picture(page, "loading-dark")

        # The corner
        page = opened(browser, url)
        page.get_by_role("menuitem", name="File").wait_for(timeout=60_000)
        corner = page.locator("#jp-MainLogo")
        corner.wait_for()
        assert corner.count() == 1 and corner.get_attribute("aria-label") == "Statsforge"
        image = background(page, "#jp-MainLogo")
        assert "statsforge-mark.svg" in image and loads(page, image)
        page.locator("#jupyterlab-splash").wait_for(state="detached")
        page.wait_for_timeout(4000)  # the question about news comes a moment later
        assert not page.locator(JUPYTER).locator("visible=true").count()
        assert not page.get_by_text("official Jupyter news").count()
        picture(page, "corner")

        # The tab
        for kind, ours in (("idle", "favicons/favicon.ico"), ("busy", "favicons/favicon-busy-1.ico")):
            address = page.locator(f"link.{kind}.favicon").evaluate(
                "(link) => new URL(link.getAttribute('href'), location).href"
            )
            assert page.request.get(address).body() == (OURS / ours).read_bytes()

        # Dark mode
        page.locator(".lm-MenuBar-item", has_text="Settings").click()
        page.locator(".lm-Menu-item", has_text="Theme").first.hover()
        page.locator(".lm-Menu-item", has_text="JupyterLab Dark").first.click()
        page.locator("body[data-jp-theme-light=false]").wait_for(state="attached")
        assert "statsforge-mark-dark.svg" in background(page, "#jp-MainLogo")
        page.wait_for_timeout(1500)
        picture(page, "corner-dark")

        # Jupyter still gets the credit it is due.
        page.locator(".lm-MenuBar-item", has_text="Help").click()
        page.locator(".lm-Menu-item", has_text="About").first.click()
        about = page.locator(".jp-Dialog")
        about.get_by_text("Project Jupyter Contributors").wait_for()
        assert about.locator(JUPYTER).count()
        picture(page, "about")
        browser.close()


def test_someones_own_jupyterlab_is_left_alone(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api", reason="run it with `pixi run check-logo`")
    with playwright.sync_playwright() as driver, lab(tmp_path / "own") as url:
        browser = driver.chromium.launch()
        page = opened(browser, url)
        page.locator(f"#jp-MainLogo {JUPYTER}").wait_for(timeout=60_000)
        assert page.locator("#jp-MainLogo").count() == 1
        address = page.locator("link.idle.favicon").evaluate(
            "(link) => new URL(link.getAttribute('href'), location).href"
        )
        assert page.request.get(address).body() != (OURS / "favicons/favicon.ico").read_bytes()
        browser.close()
