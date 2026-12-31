"""What is really installed for this Python, for an SBOM. Pixi's own records say it for conda packages.

    python -m statsforge_sas.installed

Only names, versions and where they came from. Nothing about files on this computer.
"""

import json
import sys
from importlib import metadata
from pathlib import Path

KEPT = ("name", "version", "build", "build_number", "subdir", "fn", "url", "channel", "sha256", "md5", "depends")
KEPT += ("license", "license_family", "noarch", "size", "timestamp")


def installed() -> bytes:
    """The same packages always give the same text, so the hub keeps it once."""
    conda, theirs = [], set()
    for file in sorted((Path(sys.prefix) / "conda-meta").glob("*.json")):
        record = json.loads(file.read_text(encoding="utf-8"))
        theirs |= {
            name for name in record.get("files", ()) if name.endswith((".dist-info/METADATA", ".egg-info/PKG-INFO"))
        }
        conda.append({name: _without_password(record[name]) for name in KEPT if record.get(name) is not None})
    from_conda = {(Path(sys.prefix) / name).parent.resolve() for name in theirs}
    pypi = {
        (found.metadata["Name"], found.version)
        for found in metadata.distributions()
        # Whatever people added themselves counts too, wherever it is.
        if found.metadata["Name"] and found.version and _folder(found) not in from_conda
    }
    about = {"conda": conda, "pypi": [{"name": name, "version": version} for name, version in sorted(pypi)]}
    return json.dumps(about, sort_keys=True).encode()


def _folder(found: metadata.Distribution) -> Path | None:
    place = getattr(found, "_path", None)
    return Path(place).resolve() if place else None


def _without_password(value):
    """A channel's address can hold one."""
    if isinstance(value, str) and "://" in value and "@" in value.partition("://")[2].partition("/")[0]:
        start, _, rest = value.partition("://")
        return f"{start}://{rest.partition('@')[2]}"
    return value


if __name__ == "__main__":
    print(installed().decode())
