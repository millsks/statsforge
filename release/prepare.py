"""Get a release ready: choose the version, write its changelog section and try the packages.

The Release workflow runs ``pixi run prepare-release [version]``, then commits and tags the result.
With no version it raises the last number, or uses the package's own version if nothing has been released.
"""

import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[1]
PROJECT = ROOT / "packages" / "cli" / "pyproject.toml"
PACKAGES = sorted((ROOT / "packages").glob("*/pyproject.toml"))


def git(*arguments) -> str:
    return subprocess.run(["git", *arguments], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def main(wanted: str):
    if wanted and not re.fullmatch(r"\d+\.\d+\.\d+", wanted):
        sys.exit(f"{wanted} isn't a version such as 0.2.0.")
    text = PROJECT.read_text(encoding="utf-8")
    tags = [tag for tag in git("tag", "--list", "v*").splitlines() if re.fullmatch(r"v\d+\.\d+\.\d+", tag)]
    released = max((tuple(map(int, tag[1:].split("."))) for tag in tags), default=None)
    if released is None:
        version = wanted or tomllib.loads(text)["project"]["version"]
    else:
        version = wanted or f"{released[0]}.{released[1]}.{released[2] + 1}"
        last = ".".join(map(str, released))
        if tuple(map(int, version.split("."))) <= released:
            sys.exit(f"{version} isn't newer than {last}, the last release.")
        if not git("diff", "--name-only", f"v{last}", "HEAD"):
            sys.exit(f"Nothing has changed since {last}.")

    # Every package has the same version, and asks for exactly that version of the others.
    for file in PACKAGES:
        text = re.sub(r'(?m)^version = ".*"$', f'version = "{version}"', file.read_text(encoding="utf-8"), count=1)
        file.write_text(re.sub(r'"(statsforge-[a-z]+)==[^"]*"', rf'"\1=={version}"', text), encoding="utf-8")
    subprocess.run(["pixi", "lock"], cwd=ROOT, check=True)
    subprocess.run(["bash", "release/changelog.sh", f"v{version}"], cwd=ROOT, check=True)
    subprocess.run([sys.executable, "release/check_package.py", f"v{version}"], cwd=ROOT, check=True)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as file:
            file.write(f"version={version}\n")
    print(f"Ready to release {version}")


if __name__ == "__main__":
    main(sys.argv[1].removeprefix("v") if len(sys.argv) > 1 else "")
