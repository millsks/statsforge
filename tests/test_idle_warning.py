"""The warning before a session stops, in a real browser. `pixi run check-warning` runs it."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

playwright = pytest.importorskip("playwright.sync_api", reason="run it with `pixi run check-warning`")

SECONDS = 40  # so the warning comes after 30
KERNEL = {"name": "python3", "display_name": "Python 3"}
NOTEBOOK = {"cells": [], "metadata": {"kernelspec": KERNEL}, "nbformat": 4, "nbformat_minor": 5}


@pytest.fixture
def lab(tmp_path):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "notes.ipynb").write_text(json.dumps(NOTEBOOK))
    environment = {**os.environ, "STATSFORGE_IDLE_HOURS": str(SECONDS / 3600), "HOME": str(tmp_path)}
    root = ["--allow-root"] if os.geteuid() == 0 else []
    options = [f"--port={port}", "--no-browser", "--IdentityProvider.token=t", f"--ServerApp.root_dir={tmp_path}/work"]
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
    yield url, process, tmp_path / "work" / "notes.ipynb"
    process.kill()
    process.wait()


def test_an_open_tab_is_warned_and_a_click_keeps_the_session(lab):
    url, process, notebook = lab
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_page(viewport={"width": 1100, "height": 700})
        problems = []
        page.on("console", lambda line: problems.append(line.text) if "tatsforge" in line.text else None)
        page.goto(f"{url}/lab/tree/notes.ipynb?token=t")
        page.wait_for_selector(".jp-Notebook-footer", timeout=60_000)
        page.click(".jp-Notebook .cm-content")
        page.keyboard.type("kept = 'typed but never saved'")

        # Nobody touches it, although the notebook, its kernel and the tab are all open.
        warning = page.get_by_text("Nobody has used this session for a while")
        warning.first.wait_for(timeout=(2 * SECONDS + 15) * 1000)
        if folder := os.environ.get("STATSFORGE_PICTURES"):
            page.screenshot(path=f"{folder}/idle-warning.png")
        page.get_by_role("button", name="Keep it running").first.click()
        page.wait_for_timeout(1500)
        assert not page.locator(".Toastify__toast").get_by_text("Nobody has used").is_visible()
        time.sleep(12)  # it would have stopped by now
        assert process.poll() is None

        # The next time, nobody comes back.
        assert process.wait(2 * SECONDS + 20) == 0
        assert "typed but never saved" in notebook.read_text()
        assert not problems, problems
        browser.close()
