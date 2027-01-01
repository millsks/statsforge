"""The example repository works, and the guide shows its files as they are."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from statsforge import job, release

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "examples" / "team-repository"
GUIDE = ROOT / "docs" / "guides" / "staging.md"
PIPELINES = (".github/workflows/release.yml", ".gitlab-ci.yml", "Jenkinsfile")


def test_the_messages_in_the_guide_are_ones_that_people_get():
    code = "".join(p.read_text(encoding="utf-8") for p in ROOT.glob("packages/*/src/**/*.py"))
    code = re.sub(r"\{[^{}]*\}", "...", code)
    table = GUIDE.read_text(encoding="utf-8").split("## When something goes wrong")[1].split("## Checklists")[0]
    messages = [one for one in re.findall(r"^\| (.*?) \|", table, re.M) if one.startswith("`") and " " in one]
    parts = [
        part
        for one in messages
        for quoted in re.findall("`([^`]+)`", one)
        for part in re.split(r"\.\.\.|made by ", quoted)
    ]
    parts = [re.sub("'(uat|prod)'", "...", part).strip() for part in parts]
    assert len(parts) >= 9
    for part in parts:
        assert part in code, part


@pytest.mark.parametrize("name", [release.MANIFEST, *PIPELINES])
def test_the_guide_shows_the_files_as_they_are(name):
    assert (EXAMPLE / name).read_text(encoding="utf-8").strip() in GUIDE.read_text(encoding="utf-8")


def test_the_jobs_are_all_right():
    assert set(release.check(EXAMPLE)[0]) == {"load-alerts", "daily-report"}


@pytest.mark.parametrize("environment", ["dev", "sit", "uat", "prod"])
def test_the_jobs_fit_every_environment(environment):
    pytest.importorskip("cronsim", reason="The hub doesn't run here")
    from dataclasses import replace

    from statsforge_hub.job_releases import read_manifest
    from statsforge_hub.settings import load_settings

    settings = load_settings(ROOT / "statsforge.toml")
    settings = replace(settings, hub=settings.hub | {"environment": environment})
    files = {path.relative_to(EXAMPLE).as_posix(): path.read_bytes() for path in EXAMPLE.rglob("*") if path.is_file()}
    name, jobs = read_manifest(files, environment)
    assert name == "fraud-reports" and jobs["load-alerts"]["schedule"] == {"sit": "", "uat": "0 9 * * 1-5"}.get(
        environment, "0 5 * * *"
    )
    assert jobs["daily-report"]["parameters"] == {"region": "EAST", "smallest": 0 if environment == "uat" else 1000}


@pytest.mark.parametrize("name", PIPELINES)
def test_every_command_in_a_pipeline_is_one_that_exists(name):
    """Without running them, because that takes four environments."""
    import argparse

    text = (EXAMPLE / name).read_text(encoding="utf-8")
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    release.add_options(commands.add_parser("release"))
    job.add_options(commands.add_parser("job").add_subparsers(dest="action", required=True).add_parser("run"))
    found = re.findall(r"(?:statsforge |\", \"|', \")((?:release|job) (?:push|run|check)[^\n]*?)(?:\"\)|'|\n)", text)
    assert len(found) >= 4
    for line in found:
        arguments = [re.sub(r"[\"']", "", word) for word in line.split()]
        parsed = parser.parse_args(arguments)
        assert parsed.command in ("release", "job")
    for environment in ("sit", "uat", "prod"):
        assert environment in text


def test_the_pipelines_are_proper_yaml():
    yaml = pytest.importorskip("yaml")
    for name in PIPELINES[:2]:
        assert len(yaml.safe_load((EXAMPLE / name).read_text(encoding="utf-8"))) >= 5


def test_its_own_tests_pass():
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", os.devnull, "tests"]
    environment = os.environ | {"PYTHONPATH": "."}
    done = subprocess.run(command, cwd=EXAMPLE, env=environment, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
