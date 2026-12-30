"""Packages of a team's own code: start one, try it, and publish versions that projects can stay on."""

import json
import os
import re
import shutil
import tempfile
import tomllib
from pathlib import Path

import requests

from .projects import KERNEL, _pixi, platform_name
from .sources import ProjectError, authority, settings, write_credentials

MODULE = '''"""{title}"""

import pandas as pd


def flag_large(table: pd.DataFrame, column: str, limit: float) -> pd.DataFrame:
    """Add a column that says whether each value is above the limit. A missing value isn't."""
    return table.assign(large=table[column].gt(limit).fillna(False).astype(bool))
'''
TEST = """import pandas as pd
from {module} import flag_large


def test_flag_large():
    table = pd.DataFrame({{"amount": [10.0, 200.0, None]}})
    assert flag_large(table, "amount", 100)["large"].tolist() == [False, True, False]
"""
PYPROJECT = """[project]
name = "{name}"
version = "0.1.0"  # raise this each time you publish
description = "{title}"
requires-python = ">=3.14"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/{module}"]
"""
MANIFEST = """[workspace]
channels = {channels}
platforms = ["{platform}"]
preview = ["pixi-build"]

[tasks]
test = "pytest"

# How to build the package. Its name and version are in pyproject.toml.
[package.build]
backend = {{ name = "pixi-build-python", version = "*" }}

[package.host-dependencies]
hatchling = "*"

# What your code needs. Projects that use the package get these too.
[package.run-dependencies]
pandas = "*"

# Only for working on it
[dependencies]
{name} = {{ path = "." }}
ipykernel = "*"
pytest = "*"
"""
README = """# {title}

Code that this team shares. Put functions in `src/{module}`, and a test for each one in `tests`.

1. Try it in `try-it.ipynb`. Restart the kernel after changing the code.
2. Run the tests in a terminal here: `pixi run test`
3. Raise the version in `pyproject.toml`.
4. In any notebook: `from statsforge_sas import publish; publish("{name}")`
"""
NOTEBOOK = (
    "import pandas as pd\nfrom {module} import flag_large\n\n"
    'flag_large(pd.DataFrame({{"amount": [10.0, 200.0, None]}}), "amount", 100)'
)


def _team_source() -> str:
    source = settings().get("sources", {}).get("team")
    if not source:
        raise ProjectError("Team packages aren't set up here. Ask an administrator, who needs [team_packages].")
    return source["address"]


def _folders(name: str) -> tuple[Path, Path]:
    """Where a package may be: your own folder, and the team's."""
    home = Path.home()
    return home / "packages" / name, home.parent / "team" / "packages" / name


def new_package(name: str, shared: bool = False) -> Path:
    """Start a package of your team's own code, with an example function and a test.

    >>> new_package("fraud-tools")

    It goes in the ``packages`` folder of your home, or of your team's folder with ``shared=True``.
    """
    options = settings()
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,48}[a-z0-9]", name):
        raise ProjectError("Use lowercase letters, numbers and dashes in the name, such as fraud-tools.")
    module = name.replace("-", "_")
    folder = _folders(name)[shared]
    try:
        folder.parent.mkdir(parents=True, exist_ok=True)
        folder.mkdir()
    except FileExistsError:
        raise ProjectError(f"{folder} already exists. Choose another name.") from None
    except OSError as error:
        raise ProjectError(f"{folder} can't be created: {error.strerror}.") from None
    title = name.replace("-", " ").capitalize()
    fill = {"name": name, "module": module, "title": title, "platform": platform_name()}
    fill["channels"] = json.dumps(options["channels"])
    cell = {"id": "start", "cell_type": "code", "metadata": {}, "execution_count": None, "outputs": []}
    cell["source"] = NOTEBOOK.format(**fill)
    notebook = {"cells": [cell], "metadata": {"kernelspec": KERNEL}, "nbformat": 4, "nbformat_minor": 5}
    files = {
        "pixi.toml": MANIFEST.format(**fill),
        "pyproject.toml": PYPROJECT.format(**fill),
        "README.md": README.format(**fill),
        ".gitignore": ".pixi\n__pycache__\n",
        "try-it.ipynb": json.dumps(notebook, indent=1),
        f"src/{module}/__init__.py": MODULE.format(**fill),
        f"tests/test_{module}.py": TEST.format(**fill),
    }
    try:
        for path, text in files.items():
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_text(text, encoding="utf-8")
        write_credentials()
        print("Installing. This can take a few minutes the first time.")
        _pixi(folder, "install")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    print(f"Ready. Your code goes in {folder.relative_to(folder.parents[2]) / 'src' / module}")
    return folder


def publish(name: str) -> str:
    """Test a package, build it, and publish it for your team. Returns the version.

    ``name`` is a package that ``new_package`` made, or a folder. A version can be published only once, so raise the
    one in ``pyproject.toml`` first.
    """
    address = _team_source()
    folder = next((one for one in (*_folders(str(name)), Path(name)) if (one / "pixi.toml").is_file()), None)
    if folder is None:
        raise ProjectError(f"There is no package called {name!r}. Start one with new_package({str(name)!r}).")
    try:
        project = tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        name, version = project["name"], project["version"]
    except (OSError, KeyError, tomllib.TOMLDecodeError) as error:
        raise ProjectError(f"pyproject.toml in {folder} needs a name and a version ({error}).") from None
    if any(one["about"]["name"] == name and one["about"]["version"] == version for one in _versions(address)):
        raise ProjectError(
            f"{name} {version} is already published, and versions never change. Raise the version in pyproject.toml."
        )
    write_credentials()
    print("Running the tests")
    _pixi(folder, "run", "test")
    print("Building")
    with tempfile.TemporaryDirectory() as made:
        _pixi(folder, "build", "--output-dir", made)
        files = list(Path(made).glob("*.conda"))
        if len(files) != 1:
            raise ProjectError(f"Pixi made {len(files)} packages, and one was expected.")
        with files[0].open("rb") as stream:
            entry = _ask("PUT", f"{address}/noarch/{files[0].name}", data=stream)
    version = entry["about"]["version"]
    print(f"Published {name} {version}. To use it in a new project:\n")
    print(f'    new_project("my-project", packages=["{name}=={version}"], sources=["team"])')
    return version


def team_packages():
    """The packages that your team has published, and those that others share with it."""
    import pandas as pd

    rows = []
    for source, about in sorted(settings().get("sources", {}).items()):
        if source != "team" and "/" not in source:
            continue
        rows += [
            {
                "package": one["about"]["name"],
                "version": one["about"]["version"],
                "source": source,
                "published": pd.Timestamp(one["published"]),
                "published_by": one["published_by"],
            }
            for one in reversed(_versions(about["address"]))
        ]
    return pd.DataFrame(rows, columns=["package", "version", "source", "published", "published_by"])


def _versions(address: str) -> list[dict]:
    return _ask("GET", f"{address}/versions")["versions"]


def _ask(method: str, address: str, **options) -> dict:
    try:
        answer = requests.request(
            method,
            address,
            auth=(os.environ.get("JUPYTERHUB_API_TOKEN", ""), ""),
            timeout=(10, 300),
            verify=authority(),
            **options,
        )
    except requests.ConnectionError:
        raise ProjectError("The package gateway isn't answering.") from None
    try:
        said = answer.json()
    except ValueError:
        said = {}
    if not answer.ok:
        raise ProjectError(said.get("message") or f"The package gateway answered {answer.status_code}.")
    return said
