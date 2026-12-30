"""Make the folder that describes someone's own platform, and move it to a newer version."""

import os
import re
import subprocess
from importlib import metadata
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit

import tomlkit

from .project import ProjectError

HOW = "Give each channel as an address, such as https://conda.example.com/conda-forge."


def _template() -> tuple[Path, Path]:
    """The Pixi file, and the folder that holds the rest. A copy of the repository has those at its top level."""
    folder = Path(str(files("statsforge"))) / "template"
    return folder / "pixi.toml", folder if (folder / "statsforge.toml").exists() else Path(__file__).parents[4]


def create(folder: Path, channels: list[str]) -> Path:
    folder = folder.resolve()
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise ProjectError(f"{folder} already has something in it. Choose a new folder.")
    sources = _sources(channels)
    pixi, source = _template()

    manifest = tomlkit.parse(
        pixi.read_text(encoding="utf-8").replace("{version}", f"=={metadata.version('statsforge')}")
    )
    manifest["workspace"]["name"] = re.sub(r"[^a-z0-9]+", "-", folder.name.lower()).strip("-") or "platform"
    settings = tomlkit.parse((source / "statsforge.toml").read_text(encoding="utf-8"))
    if channels:
        manifest["workspace"]["channels"] = channels
    if sources:
        # People's own projects use the same channels, through the package gateway.
        del settings["package_sources"]["conda-forge"]
        for name, address in sources.items():
            settings["package_sources"][name] = {"kind": "conda", "url": address}
        settings["projects"]["channels"] = list(sources)

    folder.mkdir(parents=True, exist_ok=True)
    for file in (*source.glob("packs/*/pack.toml"), *source.glob("examples/*/**/*")):
        if file.is_file():
            target = folder / file.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(file.read_bytes())
    (folder / "pixi.toml").write_text(tomlkit.dumps(manifest), encoding="utf-8")
    (folder / "statsforge.toml").write_text(tomlkit.dumps(settings), encoding="utf-8")
    (folder / "Containerfile").write_bytes(pixi.with_name("Containerfile").read_bytes())
    # An image needs only these. In particular, local data and passwords have to stay out of it.
    (folder / ".dockerignore").write_text("*\n!pixi.toml\n!pixi.lock\n!packs\n", encoding="utf-8")
    (folder / ".gitignore").write_text(
        "# Installed software, and local data and passwords\n.pixi\n.dev\n", encoding="utf-8"
    )
    return folder


def upgrade(root: Path) -> list[str]:
    """Move a platform folder to the version of this command, and lock it. Returns what changed.

    Only what Statsforge put there is touched. Settings, packs, channels and added packages stay as they are.
    """
    file, (pixi, _), version = root / "pixi.toml", _template(), metadata.version("statsforge")
    before = file.read_text(encoding="utf-8")
    manifest, new = tomlkit.parse(before), tomlkit.parse(pixi.read_text("utf-8").replace("{version}", f"=={version}"))
    features = manifest.get("feature", {})
    pin = str(features.get("app", {}).get("dependencies", {}).get("statsforge-hub", ""))
    if not pin.startswith("=="):
        raise ProjectError("This isn't a folder that `statsforge init` made, so there is nothing to upgrade.")
    if _numbers(pin) > _numbers(version):
        raise ProjectError(f"This folder is on {pin.strip('=')}, which is newer than this command, {version}.")

    changes = []

    def change(table, name, value, where):
        old = table.get(name)
        if old != value:
            table[name] = value
            changes.append(f"{name}: {old or 'not there'} to {value}{where}")

    change(manifest["workspace"], "requires-pixi", str(new["workspace"]["requires-pixi"]), "")
    for feature in ("app", "session", "local"):
        ours = features.setdefault(feature, tomlkit.table()).setdefault("dependencies", tomlkit.table())
        for name, wanted in new["feature"][feature]["dependencies"].items():
            change(ours, name, str(wanted), f", in {feature}")
    recipe, latest = root / "Containerfile", pixi.with_name("Containerfile").read_bytes()
    if recipe.exists() and recipe.read_bytes() != latest:
        (root / "Containerfile.new").write_bytes(latest)
        changes.append("Containerfile.new: this version's recipe. Compare it with yours, then delete one of them.")
    if tomlkit.dumps(manifest) != before:
        file.write_text(tomlkit.dumps(manifest), encoding="utf-8")
        environment = {name: value for name, value in os.environ.items() if not name.startswith(("PIXI_", "CONDA_"))}
        if subprocess.run(["pixi", "lock", "--manifest-path", str(file)], env=environment).returncode:
            file.write_text(before, encoding="utf-8")
            raise ProjectError("Pixi couldn't lock the new versions, so pixi.toml is back to how it was.")
    return changes


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(number) for number in re.findall(r"\d+", version)[:3])


def _sources(channels: list[str]) -> dict[str, str]:
    """A short name for each web address, for the settings file."""
    found = {}
    for channel in channels:
        parts = urlsplit(channel)
        if parts.scheme == "file":
            continue  # only this computer can read it, so it can't be offered to sessions
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ProjectError(f"{channel!r} isn't a channel's address. {HOW}")
        if parts.username or parts.password:
            raise ProjectError("Leave the user name and password out of the address. Sign in with `pixi auth login`.")
        last = parts.path.lower().rstrip("/").rsplit("/", 1)[-1]
        stem = re.sub(r"[^a-z0-9]+", "-", last).strip("-")[:30].strip("-") or "channel"
        name, number = stem, 2
        while name in found or name == "pypi":
            name, number = f"{stem}-{number}", number + 1
        found[name] = channel.rstrip("/")
    return found
