"""The course, in a real browser. `pixi run check-viewer` runs it."""

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

playwright = pytest.importorskip("playwright.sync_api", reason="run it with `pixi run check-viewer`")


@pytest.fixture
def lab(tmp_path):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    # As in a session, where the home folder is a link inside the folder that JupyterLab shows.
    shown = tmp_path / "shown"
    shown.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (shown / "home").symlink_to(tmp_path / "elsewhere")
    environment = {**os.environ, "HOME": str(shown / "home"), "STATSFORGE_LIBRARIES": "{}"}
    root = ["--allow-root"] if os.geteuid() == 0 else []
    options = [f"--port={port}", "--no-browser", "--IdentityProvider.token=t", f"--ServerApp.root_dir={shown}"]
    with open(tmp_path / "log.txt", "w") as log:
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
    yield url
    process.kill()
    process.wait()


def picture(page, name):
    if folder := os.environ.get("STATSFORGE_PICTURES"):
        page.screenshot(path=f"{folder}/{name}.png")


def test_a_lesson_from_start_to_finish(lab):
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
        page.goto(f"{lab}/lab?token=t")
        page.get_by_role("tab", name="Learn").click(timeout=60_000)
        learn = page.locator("#statsforge-learn")
        learn.get_by_role("button", name="Your first notebook 15 minutes · 0 of 3 exercises done").click()
        notebook = page.locator(".jp-Notebook:visible")
        notebook.get_by_role("heading", name="Your first notebook").wait_for(timeout=60_000)
        picture(page, "learn")
        page.get_by_text("Python 3 (ipykernel) | Idle").wait_for(timeout=90_000)
        page.evaluate("document.querySelector('.jp-Notebook').scrollTop = 0")
        cells = notebook.locator(".jp-CodeCell")
        cells.nth(0).locator(".cm-content").click()
        page.keyboard.press("Shift+Enter")
        cells.nth(0).get_by_text("[1]:").wait_for(timeout=90_000)
        answer = notebook.locator(".jp-CodeCell", has_text='check("1.3", answer)')
        answer.scroll_into_view_if_needed()
        answer.locator(".cm-content").click()
        page.keyboard.press("ControlOrMeta+a")
        page.keyboard.type('check("1.3", 3)')
        page.keyboard.press("Shift+Enter")
        notebook.get_by_text("That's right.").wait_for(timeout=90_000)

        # Coming back to the panel shows what is finished, and the data is there.
        page.get_by_role("tab", name="Data libraries").click()
        page.locator("#statsforge-data").get_by_role("button", name="course").wait_for()
        page.get_by_role("tab", name="Learn").click()
        learn.get_by_role("button", name="1 of 3 exercises done").wait_for()

        learn.get_by_role("button", name="Look at a table").click()
        learn.get_by_label("Answer M1.1").fill("14")
        learn.get_by_role("button", name="Check").first.click()
        learn.get_by_text("Not yet.").wait_for()
        learn.get_by_label("Answer M1.1").fill("15")
        learn.get_by_role("button", name="Check").first.click()
        learn.get_by_text("That’s right.").wait_for()
        picture(page, "learn-menus")
        wide, shown = learn.evaluate("(one) => [one.scrollWidth, one.clientWidth]")
        assert wide <= shown, "the panel scrolls sideways"
        browser.close()


def test_the_menu_lesson_about_joins(lab):
    """The steps work as they are written."""
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_context(viewport={"width": 1280, "height": 1000}).new_page()
        page.goto(f"{lab}/lab?token=t")
        page.get_by_role("tab", name="Learn").click(timeout=60_000)
        page.locator("#statsforge-learn").get_by_role("button", name="Join two tables").click()
        page.get_by_role("tab", name="Data libraries").click()
        side = page.locator("#statsforge-data")
        side.get_by_role("button", name="course").click()
        side.get_by_role("button", name="payments_jan").click()
        table = page.locator(".sf-table:visible")
        table.get_by_text("rows").first.wait_for()
        table.get_by_role("button", name="Analyze").click()
        form = table.get_by_role("form", name="Task")
        form.get_by_label("Task").select_option("totals")
        form.get_by_role("button", name="Add columns from another table").click()
        added = form.get_by_role("group", name="Added table 1")
        added.get_by_label("Table", exact=True).select_option("accounts")
        added.get_by_label("Column in accounts").wait_for()
        assert added.get_by_label("Column in accounts").input_value() == "ACCT_ID"
        form.get_by_role("group", name="Group by").get_by_label("REGION").check()
        form.get_by_label("Column to add up").select_option("AMOUNT")
        form.get_by_role("button", name="Run").click()
        page.frame_locator("iframe[title=Result]").get_by_text("11771.5").wait_for()
        browser.close()
