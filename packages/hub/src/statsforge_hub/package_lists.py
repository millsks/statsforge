"""Reads lock files and lists of what is installed: which packages, and in which versions."""

import json
import platform
import re
import sys

import yaml

SYSTEMS = {"linux": "linux", "darwin": "osx", "win32": "win"}
MACHINES = {"x86_64": "64", "AMD64": "64", "aarch64": "aarch64", "arm64": "arm64"}


def this_platform() -> str:
    """As Pixi calls it, such as linux-64. Sessions run on the same kind of computer as the hub."""
    return f"{SYSTEMS[sys.platform]}-{MACHINES[platform.machine()]}"


def read_lock(lock: bytes) -> dict:
    return yaml.load(lock, getattr(yaml, "CSafeLoader", yaml.SafeLoader))  # noqa: S506 - both are the safe one


def lock_platforms(content: dict, subdir: str) -> set[str]:
    """What a lock file calls this kind of computer. Since version 7, a platform can have a name of its own."""
    named = {
        one["name"]
        for one in content.get("platforms", ())
        if isinstance(one, dict) and one.get("subdir", one["name"]) == subdir
    }
    return {subdir} | named


def packages_in(lock: bytes, subdir: str) -> dict[str, str]:
    """What a job installs from its lock file, as addresses and SHA-256. Jobs use the default environment."""
    content = read_lock(lock)
    ours = lock_platforms(content, subdir)
    wanted = {
        address
        for name, packages in content["environments"]["default"]["packages"].items()
        if name in ours
        for package in packages
        for address in package.values()
        if isinstance(address, str) and address.startswith(("https://", "http://"))
    }
    return {
        address: str(package.get("sha256") or "")
        for package in content["packages"]
        for address in (package.get("conda"), package.get("pypi"))
        if address in wanted
    }


def is_lock(content: bytes) -> bool:
    return not content.lstrip().startswith(b"{")


def packages_of(content: bytes, environment: str = "default") -> list[dict]:
    """The names and versions, to find out later who used one."""
    if not is_lock(content):
        found = json.loads(content)
        return [
            {"kind": kind, "name": str(one["name"]).lower(), "version": str(one["version"])}
            for kind in ("conda", "pypi")
            for one in found[kind]
        ]
    lock = read_lock(content)
    names = lock_platforms(lock, this_platform())
    wanted = {
        address
        for name, packages in lock["environments"][environment]["packages"].items()
        if name in names
        for package in packages
        for address in package.values()
    }
    found = {}
    for package in lock["packages"]:
        if (address := package.get("conda")) in wanted:
            file = re.sub(r"\.(conda|tar\.bz2)$", "", str(address).rpartition("/")[2])
            name, version, _ = (*file.rsplit("-", 2), "", "")[:3]
            found["conda", name.lower()] = str(package.get("version") or version)
        elif package.get("pypi") in wanted:
            found["pypi", str(package.get("name")).lower()] = str(package.get("version") or "")
    return [{"kind": kind, "name": name, "version": version} for (kind, name), version in sorted(found.items())]
