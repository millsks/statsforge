"""Build every package for PyPI, then install them somewhere empty and use them.

Run it with ``pixi run -e release package``. The publish workflow passes the tag, which has to match.
Each package gets a folder of its own in ``dist/pypi``, because each one is published by itself.
"""

import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

from conda import FOLDERS, IMPORTS, projects

ROOT = Path(__file__).parents[1]
DIST = ROOT / "dist" / "pypi"
SOURCE = {"src", "README.md", "LICENSE", "PKG-INFO", "pyproject.toml", ".gitignore"}
# What else a source package needs to build the same wheel.
MORE = {"cli": {"template", "hatch_build.py"}, "sas-compat": {"jupyter"}}
READ_SAS = """
from statsforge_sas import Library, compare
alerts = Library("fraud", sys.argv[1])["alerts"].read()
assert len(alerts) and compare(alerts, sys.argv[1] + "/alerts.xpt").matches
"""


def run(*command, **options) -> str:
    done = subprocess.run([*map(str, command)], capture_output=True, text=True, **options)
    if done.returncode:
        sys.exit(f"{' '.join(map(str, command))}\n{done.stdout}{done.stderr}")
    return done.stdout


def check_version(tag: str | None) -> str:
    found = {project["name"]: project for project in projects().values()}
    versions = {project["version"] for project in found.values()}
    if len(versions) != 1:
        sys.exit(f"The packages have different versions: {', '.join(sorted(versions))}")
    version = versions.pop()
    for name, project in found.items():
        for needed in project["dependencies"]:
            if needed.startswith("statsforge") and needed != f"{needed.split('==')[0]}=={version}":
                sys.exit(f"{name} asks for {needed}, but this is version {version}.")
    if tag and tag != f"v{version}":
        sys.exit(f"The tag is {tag}, but the packages are version {version}.")
    if tag and not re.search(rf"^## {re.escape(version)} ", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M):
        sys.exit(f"CHANGELOG.md has no entry for {version}.")
    return version


def build(folder: str, name: str, version: str) -> tuple[Path, Path]:
    package, output, stem = ROOT / "packages" / folder, DIST / name, name.replace("-", "_")
    run(sys.executable, "-m", "hatchling", "build", "-d", output, cwd=package)
    wheel, source = output / f"{stem}-{version}-py3-none-any.whl", output / f"{stem}-{version}.tar.gz"
    assert {file.name for file in output.iterdir()} == {wheel.name, source.name}, list(output.iterdir())
    names = contents(wheel)
    tops = {item.name for item in (package / "src").iterdir() if (item / "__init__.py").exists()}
    assert {item.split("/")[0] for item in names} == tops | {
        f"{stem}-{version}.{kind}" for kind in ("dist-info", "data") if kind != "data" or folder == "sas-compat"
    }, sorted(names)
    assert any(item.endswith("licenses/LICENSE") for item in names), f"{wheel.name} has no license"
    tracked = run("git", "ls-files", "src", cwd=package).split("\n")
    missing = {item.removeprefix("src/") for item in tracked if item} - names
    assert not missing, f"{wheel.name} leaves out {', '.join(sorted(missing))}"
    with tarfile.open(source) as archive:
        folders = {item.split("/")[1] for item in archive.getnames() if "/" in item}
    assert folders == SOURCE | MORE.get(folder, set()), f"{source.name} has {sorted(folders)}"
    assert (package / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes(), f"{name} has a different license"
    return wheel, source


def contents(wheel: Path) -> set[str]:
    with zipfile.ZipFile(wheel) as archive:
        return set(archive.namelist())


def empty(folder, python=sys.executable) -> Path:
    """Make an empty environment, and give back the folder that holds its programs."""
    run(python, "-m", "venv", folder)
    return Path(folder) / ("Scripts" if sys.platform == "win32" else "bin")


def try_command(file: Path, version: str):
    """Install the command from one file, and scan the examples from another folder."""
    with tempfile.TemporaryDirectory() as folder:
        programs = empty(folder)
        run(programs / "python", "-m", "pip", "install", "--quiet", file)
        statsforge = programs / "statsforge"
        assert version in run(statsforge, "--version", cwd=folder)
        found = run(statsforge, "scan", ROOT / "examples" / "sas-programs", "--report", "scan.md", cwd=folder)
        assert re.search(r"Easy +4\s+Moderate +3\s+Hard +2", found), found
        assert "# SAS program scan" in (Path(folder) / "scan.md").read_text(encoding="utf-8")
        run(statsforge, "init", "platform", cwd=folder)
        for made in (
            "pixi.toml",
            "statsforge.toml",
            "packs/data-science/pack.toml",
            "examples/libraries/fraud/alerts.xpt",
        ):
            assert (Path(folder) / "platform" / made).exists(), f"init didn't make {made}"
    print(f"{file.name} works on Python {sys.version.split()[0]}")


def try_platform(built: dict[str, tuple[Path, Path]]):
    """Install every package together, then import each one and read a SAS file."""
    # pip builds the hub's PostgreSQL driver, and both drivers look for PostgreSQL's library.
    look = "import sys; print(sys.executable)"
    python = Path(run("pixi", "run", "-q", "-e", "release-python", "python", "-c", look, cwd=ROOT).strip())
    os.environ["PATH"] = f"{python.parent}{os.pathsep}{os.environ['PATH']}"
    os.environ["LD_LIBRARY_PATH"] = str(python.parents[1] / "lib")
    with tempfile.TemporaryDirectory() as folder:
        new = empty(folder, python) / "python"
        run(new, "-m", "pip", "install", "--quiet", *(wheel for wheel, _ in built.values()))
        run(new, "-m", "pip", "check")
        for name in built:
            run(new, "-c", "\n".join(f"import {module}" for module in IMPORTS[name]), cwd=folder)
        run(new, "-c", f"import sys{READ_SAS}", ROOT / "examples" / "libraries" / "fraud", cwd=folder)
        # The source packages have to give the same wheels.
        for name, (wheel, source) in built.items():
            again = Path(folder) / "again" / name
            run(new, "-m", "pip", "wheel", "--quiet", "--no-deps", "--wheel-dir", again, source)
            assert contents(again / wheel.name) == contents(wheel), f"{source.name} builds a different wheel"
        version = run(new, "-c", "import platform; print(platform.python_version())").strip()
    print(f"All {len(built)} packages work together on Python {version}")


def main():
    version = check_version(sys.argv[1] if len(sys.argv) > 1 else None)
    shutil.rmtree(DIST, ignore_errors=True)
    names = {folder: project["name"] for folder, project in projects().items()}
    built = {names[folder]: build(folder, names[folder], version) for folder in FOLDERS}
    run(sys.executable, "-m", "twine", "check", "--strict", *(file for files in built.values() for file in files))
    for file in built["statsforge"]:
        try_command(file, version)
    try_platform(built)


if __name__ == "__main__":
    main()
