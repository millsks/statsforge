"""Build every Statsforge package for conda, from this copy or from a release.

    pixi run conda-packages             build them all from this copy, into dist/conda
    pixi run conda-recipe v0.2.0        print the recipe that conda-forge needs for a release

Names, versions and dependencies come from each package's pyproject.toml, so they are written down once.
"""

import hashlib
import json
import re
import subprocess
import sys
import tomllib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parents[1]
OUTPUT = ROOT / "dist" / "conda"
FOLDERS = ("cli", "sas-compat", "hub", "gateway", "spawners")  # check_package.py reads this too
OLDEST = "3.11"  # conda-forge's own setting, which it supplies as python_min
IMPORTS = {
    "statsforge": ["statsforge.main"],
    "statsforge-sas": ["statsforge_sas"],
    "statsforge-hub": ["statsforge_hub.hooks", "statsforge_hub.auth"],
    "statsforge-gateway": ["statsforge_gateway.server", "statsforge_gateway.packages"],
    "statsforge-spawners": ["statsforge_spawners.kubernetes", "statsforge_spawners.local"],
}
# conda-forge's names, where they differ. This one leaves out the parts for desktop windows.
CONDA = {"matplotlib": "matplotlib-base"}
# Programs that aren't Python packages, so pyproject.toml can't name them.
PROGRAMS = {"statsforge-hub": ["pixi-sbom >=1.15,<2"]}
SCAN = ["statsforge --version", "statsforge init platform", 'echo "proc sort data=a; by id; run;" > example.sas']


def projects() -> dict[str, dict]:
    read = (
        tomllib.loads((ROOT / "packages" / folder / "pyproject.toml").read_text(encoding="utf-8")) for folder in FOLDERS
    )
    return dict(zip(FOLDERS, (item["project"] for item in read), strict=True))


def _requirement(text: str) -> str:
    # A marker only says where the hub doesn't run. These packages are the same file everywhere.
    name, limits = re.fullmatch(r"([A-Za-z0-9._-]+)(.*)", text.split(";")[0].strip()).groups()
    if name.startswith("statsforge"):  # conda-forge's bot changes only the version at the top of the recipe
        limits = "==${{ version }}"
    return f"{CONDA.get(name.lower(), name.lower())} {limits}".strip()


def recipe(source: dict) -> dict:
    """The recipe as data. JSON is also YAML, so it needs no other library to write."""
    found = projects()
    versions = {project["version"] for project in found.values()}
    if len(versions) != 1:
        sys.exit(f"The packages have different versions: {', '.join(sorted(versions))}")
    outputs = []
    for folder, project in found.items():
        name, oldest = project["name"], project["requires-python"].removeprefix(">=")
        python = "${{ python_min }}" if oldest == OLDEST else oldest
        build = {
            "noarch": "python",
            "script": f"${{{{ PYTHON }}}} -m pip install ./packages/{folder} -vv --no-deps --no-build-isolation",
        }
        if "scripts" in project:
            build["python"] = {"entry_points": [f"{key} = {value}" for key, value in project["scripts"].items()]}
        tests = [{"python": {"imports": IMPORTS[name], "pip_check": True, "python_version": f"{python}.*"}}]
        if name == "statsforge":
            tests.append({"script": [*SCAN, "statsforge scan ."], "requirements": {"run": [f"python {python}.*"]}})
        outputs.append(
            {
                "package": {"name": name},
                "build": build,
                "requirements": {
                    "host": [f"python {python}.*", "pip", "hatchling >=1.27"],
                    "run": [
                        f"python >={python}",
                        *map(_requirement, project.get("dependencies", [])),
                        *PROGRAMS.get(name, []),
                    ],
                },
                "tests": tests,
                "about": {"summary": project["description"]},
            }
        )
    return {
        "schema_version": 1,
        "context": {"version": versions.pop()},
        "recipe": {"name": "statsforge-split", "version": "${{ version }}"},
        "source": source,
        "build": {"number": 0},
        "outputs": outputs,
        "about": {
            "homepage": "https://github.com/millsks/statsforge",
            "repository": "https://github.com/millsks/statsforge",
            "documentation": "https://github.com/millsks/statsforge/tree/main/docs",
            "license": "Apache-2.0",
            "license_file": "LICENSE",
        },
        "extra": {"recipe-maintainers": ["millsks"], "feedstock-name": "statsforge"},
    }


def for_release(tag: str):
    version = projects()["cli"]["version"]
    if tag != f"v{version}":
        sys.exit(f"The tag is {tag}, but this copy is version {version}. Check out the release first.")
    address = "https://github.com/millsks/statsforge/archive/refs/tags/v{}.tar.gz"
    with urllib.request.urlopen(address.format(version)) as answer:  # noqa: S310
        digest = hashlib.sha256(answer.read()).hexdigest()
    print(json.dumps(recipe({"url": address.format("${{ version }}"), "sha256": digest}), indent=2))


def build():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    file, variants = OUTPUT / "recipe.yaml", OUTPUT / "variants.yaml"
    file.write_text(json.dumps(recipe({"path": str(ROOT)}), indent=2), encoding="utf-8")
    variants.write_text(json.dumps({"python_min": [OLDEST]}), encoding="utf-8")
    command = ["rattler-build", "build", "--recipe", file, "-m", variants, "--output-dir", OUTPUT, "-c", "conda-forge"]
    if subprocess.run(command).returncode:
        sys.exit("The conda packages didn't build. The message above says why.")
    print(f"Built in {OUTPUT}. Use them as a channel: {OUTPUT.as_uri()}")


if __name__ == "__main__":
    for_release(sys.argv[1]) if len(sys.argv) > 1 else build()
