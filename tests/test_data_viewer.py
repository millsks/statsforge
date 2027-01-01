"""The data viewer, in a real browser. `pixi run check-viewer` runs it."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

import numpy as np
import pandas as pd
import pytest

playwright = pytest.importorskip("playwright.sync_api", reason="run it with `pixi run check-viewer`")
pyreadstat = pytest.importorskip("pyreadstat")


@pytest.fixture
def lab(tmp_path):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    folder = tmp_path / "sas"
    folder.mkdir()
    (tmp_path / "work").mkdir()
    rows = 2000
    alerts = pd.DataFrame(
        {
            "ALERT": range(1, rows + 1),
            "AMOUNT": [None if n % 50 == 0 else n * 1.25 for n in range(rows)],
            "REGION": np.resize(["EAST", "WEST", "", "<img src=x onerror=alert(1)>"], rows),
            "OPENED": pd.to_datetime("2026-01-01") + pd.to_timedelta(np.arange(rows) % 300, "D"),
        }
    )
    alerts["OPENED"] = alerts["OPENED"].dt.date
    labels = {"ALERT": "Alert number", "AMOUNT": "Amount in dollars", "REGION": "Region", "OPENED": "Day it was opened"}
    pyreadstat.write_xport(alerts, folder / "alerts.xpt", column_labels=labels, file_format_version=5)
    alerts.head(3).to_parquet(folder / "small.parquet")
    alerts.head(40).rename(columns=str.lower).drop(columns="opened").to_parquet(folder / "february.parquet")
    bosses = pd.DataFrame({"region": ["EAST", "WEST", "WEST"], "boss": ["Ana", "Ben", "Cam"], "alert": [1.0, 2.0, 3.0]})
    bosses.to_parquet(folder / "bosses.parquet")
    (folder / "broken.sas7bdat").write_bytes(b"not a dataset")
    settings = {"fraud": {"kind": "sas", "path": str(folder)}, "warehouse": {"kind": "postgres"}}
    environment = {**os.environ, "HOME": str(tmp_path), "STATSFORGE_LIBRARIES": json.dumps(settings)}
    environment.pop("STATSFORGE_DATA_URL", None)
    (tmp_path / "team").mkdir()
    environment["STATSFORGE_TEAM_FOLDER"] = str(tmp_path / "team")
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
    yield url
    process.kill()
    process.wait()


def picture(page, name):
    if folder := os.environ.get("STATSFORGE_PICTURES"):
        page.screenshot(path=f"{folder}/{name}.png")


def test_browsing_and_filtering(lab):
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch()
        context = browser.new_context(viewport={"width": 1200, "height": 760})
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=lab)
        page = context.new_page()
        alarms = []
        page.on("dialog", lambda box: (alarms.append(box.message), box.dismiss()))
        page.goto(f"{lab}/lab?token=t")
        page.get_by_role("tab", name="Data libraries").click(timeout=60_000)
        side = page.locator("#statsforge-data")

        side.get_by_role("button", name="fraud").click()
        side.get_by_role("button", name="alerts").wait_for()
        search = side.get_by_label("Search tables and columns")
        search.fill("region dollars")  # a column's name and another one's label
        side.get_by_role("button", name="fraud.alerts").wait_for()
        side.get_by_text("Columns: REGION, AMOUNT").wait_for()
        side.get_by_text("warehouse can't be searched now").wait_for()
        assert not side.get_by_role("button", name="fraud.small").is_visible()
        picture(page, "viewer-search")
        search.fill("nothing like this")
        side.get_by_text("No table has all of these words.").wait_for()
        search.fill("")
        side.get_by_role("button", name="warehouse").click()
        side.get_by_text("No data gateway is configured").wait_for()

        side.get_by_role("button", name="alerts").click()
        table = page.locator(".sf-table")
        table.get_by_text("Nobody has described this table yet.").wait_for()
        table.get_by_role("button", name="Describe").click()
        table.get_by_label("Owner").fill("Fraud team")
        table.get_by_role("button", name="Save").click()
        table.get_by_text("This only works in a Statsforge session.").wait_for()  # there is no hub here
        table.get_by_role("button", name="Describe").click()
        status = table.get_by_role("status")
        page.get_by_text("The first 500 rows").wait_for()
        assert table.locator("thead th").nth(2).inner_text().split("\n") == ["AMOUNT", "Amount in dollars"]
        assert table.locator("tbody tr").nth(1).locator("td").all_inner_texts() == ["2", "1.25", "WEST", "2026-01-02"]
        picture(page, "viewer")

        table.get_by_role("button", name="Show more rows").click()
        page.get_by_text("The first 1,500 rows").wait_for()

        table.get_by_label("Column").select_option("AMOUNT")
        table.get_by_label("Condition").select_option(">=")
        table.get_by_label("Value").fill("lots")
        table.get_by_role("button", name="Add filter").click()
        table.get_by_text("AMOUNT needs a number, such as 1000 or 0.5, not 'lots'.").wait_for()
        table.get_by_label("Value").fill("2400")
        table.get_by_role("button", name="Add filter").click()
        table.get_by_text("79 rows that match").wait_for()
        table.get_by_label("Column").select_option("REGION")
        table.get_by_label("Condition").select_option("=")
        table.get_by_label("Value").fill("EAST")
        table.get_by_role("button", name="Add filter").click()
        page.wait_for_function("document.querySelectorAll('.sf-table tbody tr').length < 30")
        picture(page, "viewer-filters")

        table.get_by_role("button", name="Copy Python").click()
        page.wait_for_timeout(300)
        code = page.evaluate("navigator.clipboard.readText()")
        assert "table['AMOUNT'] >= 2400" in code and "table['REGION']" in code
        table.get_by_role("button", name="Remove the filter: AMOUNT is at least 2400").click()
        status.get_by_text("500 rows that match").wait_for()
        assert not alarms  # text from the data is only text

        side.get_by_role("button", name="broken").click()
        page.get_by_role("alert").get_by_text("isn't a SAS dataset").wait_for()
        browser.close()


def test_analyzing_without_code(lab):
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 860})
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=lab)
        page = context.new_page()
        alarms = []
        page.on("dialog", lambda box: (alarms.append(box.message), box.dismiss()))
        page.goto(f"{lab}/lab?token=t")
        page.get_by_role("tab", name="Data libraries").click(timeout=60_000)
        side = page.locator("#statsforge-data")
        side.get_by_role("button", name="fraud").click()
        side.get_by_role("button", name="alerts").click()
        table = page.locator(".sf-table")
        page.get_by_text("The first 500 rows").wait_for()
        table.get_by_role("button", name="Analyze").click()
        form, result = table.get_by_role("form", name="Task"), page.frame_locator("iframe[title=Result]")

        form.get_by_role("button", name="Run").click()
        table.get_by_text("Choose something for “Columns to summarize”.").wait_for()
        assert not form.get_by_role("group", name="Columns to summarize").get_by_label("REGION").count()
        form.get_by_role("group", name="Columns to summarize").get_by_label("AMOUNT").check()
        form.get_by_role("group", name="For each group of").get_by_label("REGION").check()
        form.get_by_role("button", name="Run").click()
        result.get_by_text("Amount in dollars").first.wait_for()
        result.get_by_text("<img src=x onerror=alert(1)>").first.wait_for()
        picture(page, "analyze-summary")

        # A filter counts for the result too, and an old result says so.
        table.get_by_label("Column", exact=True).select_option("REGION")
        table.get_by_label("Value", exact=True).fill("EAST")
        table.get_by_role("button", name="Add filter").click()
        table.get_by_text("You changed something since this ran.").wait_for()
        form.get_by_role("button", name="Run").click()
        table.get_by_text("Done.").wait_for()
        assert result.get_by_text("WEST").count() == 0 and result.get_by_text("EAST").count()

        form.get_by_label("Task").select_option("chart")
        form.get_by_label("Kind").select_option("histogram")
        assert not form.get_by_label("Numbers, or the y axis").count()
        form.get_by_label("Kind").select_option("line")
        form.get_by_label("Groups, or the x axis").select_option("OPENED")
        form.get_by_label("Numbers, or the y axis").select_option("AMOUNT")
        form.get_by_role("button", name="Run").click()
        result.get_by_role("img").first.wait_for()
        assert "Line chart of Amount in dollars" in result.get_by_role("img").first.get_attribute("alt")
        picture(page, "analyze-chart")

        form.get_by_label("Task").select_option("logistic")
        form.get_by_label("Column with the outcome").select_option("ALERT")
        form.get_by_label("Value to predict").fill("5")
        form.get_by_role("group", name="Explained by").get_by_label("AMOUNT").check()
        form.get_by_role("button", name="Run").click()
        table.get_by_text("ALERT has to have two outcomes").wait_for()
        form.get_by_label("Task").select_option("reg")
        form.get_by_label("Column to explain").select_option("AMOUNT")
        form.get_by_role("group", name="Explained by").get_by_label("ALERT").check()
        form.get_by_role("button", name="Run").click()
        result.get_by_text("Regression of Amount in dollars").wait_for(timeout=60_000)
        picture(page, "analyze-regression")
        form.get_by_label("Task").select_option("chart")
        form.get_by_role("button", name="Run").click()
        result.get_by_text("Amount in dollars by Day it was opened").wait_for()

        table.get_by_role("button", name="Copy Python").click()
        page.wait_for_timeout(300)
        code = page.evaluate("navigator.clipboard.readText()")
        assert "report.chart(" in code and "table['REGION']" in code
        table.get_by_role("button", name="Open in a notebook").click()
        cell = page.locator(".jp-Notebook .jp-CodeCell").first
        cell.get_by_text("report.chart(").wait_for(timeout=60_000)
        page.keyboard.press("Shift+Enter")
        page.locator(".jp-Notebook .jp-OutputArea img").first.wait_for(timeout=90_000)
        picture(page, "analyze-notebook")
        assert not alarms
        browser.close()


def test_saving_a_task_and_running_it_again(lab):
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_context(viewport={"width": 1280, "height": 1000}).new_page()
        page.goto(f"{lab}/lab?token=t")
        page.get_by_role("tab", name="Data libraries").click(timeout=60_000)
        side = page.locator("#statsforge-data")
        side.get_by_role("button", name="fraud").click()
        side.get_by_role("button", name="alerts").click()
        table = page.locator(".sf-table:visible")
        page.get_by_text("The first 500 rows").wait_for()
        table.get_by_label("Column", exact=True).select_option("AMOUNT")
        table.get_by_label("Condition").select_option(">")
        table.get_by_label("Value", exact=True).fill("25")
        table.get_by_role("button", name="Add filter").click()
        table.get_by_text("AMOUNT is greater than 25").wait_for()
        table.get_by_role("button", name="Analyze").click()
        form = table.get_by_role("form", name="Task")
        form.get_by_label("Task").select_option("totals")
        form.get_by_role("group", name="Group by").get_by_label("REGION").check()
        form.get_by_label("Column to add up").select_option("AMOUNT")
        form.get_by_label("Title").fill("Money by region")

        def save(name, shared=True):
            table.get_by_role("button", name="Save this task").click()
            saving = table.get_by_role("form", name="Save this task")
            saving.get_by_label("Name").fill(name)
            saving.get_by_label("Share it with the team").set_checked(shared)
            saving.get_by_role("button", name="Save", exact=True).click()

        save("Monthly money")
        line = side.get_by_role("button", name="Monthly money fraud.alerts, shared with the team")
        line.wait_for()

        # After everything is closed, one click runs it again, with its filter.
        page.goto(f"{lab}/lab?token=t&reset")
        page.get_by_role("tab", name="Data libraries").click(timeout=60_000)
        line.click()
        result = page.frame_locator("iframe[title=Result]")
        result.get_by_text("Money by region").first.wait_for(timeout=60_000)
        table.get_by_text("AMOUNT is greater than 25").wait_for()
        picture(page, "saved-task")

        # Another name that is taken asks first.
        save("Second")
        side.get_by_role("button", name="Second").wait_for()
        save("Monthly money")
        dialog = page.get_by_role("dialog")
        dialog.get_by_text("Your team already has a task called Monthly money.").wait_for()
        dialog.get_by_role("button", name="Replace").click()
        page.get_by_text("Saved. Your team finds it").last.wait_for()

        # On next month's table, whose columns are written in small letters.
        side.get_by_role("button", name="fraud", exact=False).first.click()
        side.get_by_role("button", name="february").click()
        page.get_by_text("40 rows").wait_for()
        table.get_by_role("button", name="Analyze").click()
        table.get_by_label("Saved tasks").select_option(label="Monthly money (team), from fraud.alerts")
        table.get_by_text("Done.").wait_for()
        assert "read(columns=['region', 'amount'])" in table.get_by_role("region", name="Python").inner_text()

        # A column that isn't there is said, and nothing runs without a look.
        form.get_by_label("Task").select_option("freq")
        save("Just here", shared=False)
        side.get_by_role("button", name="alerts").first.click()
        table.get_by_role("button", name="Analyze").click()
        form.get_by_label("Task").select_option("freq")
        form.get_by_label("Column to count").select_option("OPENED")
        save("By day", shared=False)
        side.get_by_role("button", name="By day").wait_for()
        side.get_by_role("button", name="february").first.click()
        table.get_by_label("Saved tasks").select_option(label="By day, from fraud.alerts")
        table.get_by_text("This table has no column OPENED of the right kind").wait_for()

        table.get_by_role("button", name="Delete").click()
        dialog.get_by_role("button", name="Delete").click()
        side.get_by_role("button", name="By day").wait_for(state="detached")
        browser.close()


def test_adding_columns_from_another_table(lab):
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_context(viewport={"width": 1280, "height": 1100}).new_page()
        page.goto(f"{lab}/lab?token=t")
        page.get_by_role("tab", name="Data libraries").click(timeout=60_000)
        side = page.locator("#statsforge-data")
        side.get_by_role("button", name="fraud").click()
        side.get_by_role("button", name="alerts").click()
        page.get_by_text("The first 500 rows").wait_for()
        table = page.locator(".sf-table:visible")
        table.get_by_role("button", name="Analyze").click()
        form = table.get_by_role("form", name="Task")
        form.get_by_label("Task").select_option("totals")
        form.get_by_role("button", name="Add columns from another table").click()
        added = form.get_by_role("group", name="Added table 1")
        added.get_by_label("Library").select_option("warehouse")
        added.get_by_text("No data gateway is configured").wait_for()
        added.get_by_label("Library").select_option("fraud")
        added.get_by_label("Table", exact=True).select_option("bosses")
        # Two columns have the same name in both, so it doesn't guess.
        added.get_by_label("Your column").wait_for()
        assert added.get_by_label("Your column").input_value() == ""
        form.get_by_role("group", name="Group by").get_by_label("boss", exact=True).check()
        form.get_by_role("button", name="Run").click()
        table.get_by_text("Choose the columns that match in bosses.").wait_for()
        added.get_by_label("Your column").select_option("REGION")
        added.get_by_label("Column in bosses").select_option("region")
        form.get_by_role("group", name="Group by").get_by_label("alert_bosses").wait_for()
        form.get_by_role("button", name="Run").click()
        result = page.frame_locator("iframe[title=Result]")
        result.get_by_text("Ana").first.wait_for()
        table.get_by_text("Done. 1,000 of 2,000 rows have a match in bosses.").wait_for()
        table.get_by_text("Some rows match more than one row in bosses").wait_for()
        assert not added.get_by_role("alert").count()
        picture(page, "join")

        # It is part of a saved task.
        table.get_by_role("button", name="Save this task").click()
        saving = table.get_by_role("form", name="Save this task")
        saving.get_by_label("Name").fill("By boss")
        saving.get_by_role("button", name="Save", exact=True).click()
        side.get_by_role("button", name="By boss").wait_for()
        added.get_by_role("button", name="Remove this table").click()
        table.get_by_text("You changed something since this ran.").wait_for()
        assert not form.get_by_label("boss", exact=True).count()
        side.get_by_role("button", name="By boss").click()
        table.get_by_text("Done. 1,000 of 2,000 rows").wait_for()
        assert added.get_by_label("Column in bosses").input_value() == "region"
        browser.close()
