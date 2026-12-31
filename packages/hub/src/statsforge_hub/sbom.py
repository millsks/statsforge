"""Lists of exactly which packages something uses (SBOMs), and what is known today about their vulnerabilities.

pixi-sbom does the work. It gets a lock file, or a description of what is really installed, which a session makes with
``statsforge_sas.installed``. It runs without any of the hub's secrets.
"""

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .package_lists import is_lock, lock_platforms, read_lock, this_platform

FORMATS = ("cyclonedx", "spdx")
MOST_BYTES = 20 << 20
SECONDS = 60
AT_ONCE = 2
PASSED_ON = ("HOME", "LANG", "SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY")
SEVERITIES = ("none", "info", "unknown", "low", "medium", "high", "critical")
CVE = re.compile(r"CVE-\d{4}-\d+")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+!-]{0,200}")


class SbomError(Exception):
    """The message is safe to show."""


@dataclass
class Sbom:
    document: dict
    findings: list[dict] = field(default_factory=list)
    not_covered: int = 0  # packages that no vulnerability database can look up by name
    checked: bool = False


def program() -> str:
    found = shutil.which("pixi-sbom", path=f"{Path(sys.prefix) / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}")
    if not found:
        raise SbomError("pixi-sbom isn't installed where the hub runs. Add it to the hub's packages.")
    return found


def _write(content: bytes, folder: Path, name: str, version: str, environment: str) -> list[str]:
    """Put it where pixi-sbom finds it. A session's description is only names and versions, never paths."""
    if is_lock(content):
        (folder / "pixi.lock").write_bytes(content)
        about = (
            f"[workspace]\nname = {json.dumps(name)}\nversion = {json.dumps(version)}\nchannels = []\nplatforms = []\n"
        )
        (folder / "pixi.toml").write_text(about)
        lock = read_lock(content)
        found = lock["environments"].get(environment)
        if found is None:
            known = ", ".join(sorted(lock["environments"]))
            raise SbomError(f"The lock file has no environment {environment!r}. It has {known}.")
        names = lock_platforms(lock, this_platform()) & set(found["packages"])
        if not names:
            raise SbomError(f"The lock file has nothing for {this_platform()}.")
        return ["--lockfile", str(folder / "pixi.lock"), "--environment", environment, "--platform", sorted(names)[0]]
    found = json.loads(content)
    conda = folder / "conda-meta"
    conda.mkdir()
    for number, one in enumerate(found["conda"]):
        (conda / f"{number}.json").write_text(json.dumps(one | {"files": []}))
    for one in found["pypi"]:
        if not NAME.fullmatch(one["name"]) or not NAME.fullmatch(one["version"]):
            continue
        place = folder / "lib/python3/site-packages" / f"{one['name'].replace('-', '_')}-{one['version']}.dist-info"
        place.mkdir(parents=True, exist_ok=True)
        (place / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {one['name']}\nVersion: {one['version']}\n")
        (place / "INSTALLER").write_text("pip")
        (place / "RECORD").write_text("")
    return ["--prefix", str(folder)]


class Sboms:
    def __init__(self, options: dict):
        """``options`` are the settings under ``[vulnerabilities]``."""
        self.options, self._turns = options, asyncio.Semaphore(AT_ONCE)

    async def make(
        self,
        content: bytes,
        name: str,
        version: str = "",
        kind: str = "cyclonedx",
        check: bool = False,
        environment: str = "default",
    ) -> Sbom:
        if len(content) > MOST_BYTES:
            raise SbomError("That lock file is too large.")
        if kind not in FORMATS:
            raise SbomError(f"The format is {' or '.join(FORMATS)}.")
        if check and kind != "cyclonedx":
            raise SbomError("Only cyclonedx has a place for vulnerabilities.")
        folder = Path(tempfile.mkdtemp(prefix="statsforge-sbom-"))
        try:
            try:
                where = await asyncio.to_thread(_write, content, folder, name, version or "0", environment)
            except KeyError, TypeError, ValueError, AttributeError, OSError, yaml.YAMLError:
                raise SbomError("That isn't a lock file or a list of packages that can be read.") from None
            asked = ["--vulnerabilities", "osv", "--kev", "--pypi-mapping", "prefix"] if check else []
            async with self._turns:
                await self._run([*where, *asked, "--format", kind, "--output", str(folder / "sbom.json")], folder)
            document = json.loads((folder / "sbom.json").read_text())
        finally:
            await asyncio.to_thread(shutil.rmtree, folder, True)
        if kind == "cyclonedx":
            document["metadata"]["component"] |= {"name": name} | ({"version": version} if version else {})
        if not check:
            return Sbom(document)
        return Sbom(document, findings(document), _not_covered(document), True)

    async def _run(self, arguments: list[str], folder: Path):
        environment = {
            name: value for name in PASSED_ON for one in (name, name.lower()) if (value := os.environ.get(one))
        }
        environment |= {
            f"PIXI_SBOM_{name.upper()}": self.options[name]
            for name in ("osv_url", "kev_url", "mapping_url")
            if self.options.get(name)
        }
        environment["PIXI_SBOM_CACHE_DIR"] = str(Path(tempfile.gettempdir()) / f"statsforge-sbom-cache-{os.getuid()}")
        process = await asyncio.create_subprocess_exec(
            program(),
            "--no-config",
            *arguments,
            cwd=folder,
            env=environment,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, said = await asyncio.wait_for(process.communicate(), SECONDS)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise SbomError("The vulnerability databases took too long to answer.") from None
        if process.returncode:
            lines = [line.strip() for line in said.decode(errors="replace").splitlines() if "\u00d7" in line]
            reason = lines[-1].lstrip("\u00d7 ") if lines else f"it ended with {process.returncode}"
            raise SbomError(f"pixi-sbom couldn't finish: {reason}"[:500])


def _identities(component: dict) -> list[str]:
    """Every address (purl) that a package goes by. Databases know Python packages, and not conda's."""
    others = [one.get("url", "") for one in component.get("externalReferences", [])]
    others += [str(one.get("value", "")) for one in component.get("properties", [])]
    return [component.get("purl", ""), *others]


def _not_covered(document: dict) -> int:
    return sum(
        not any(one.startswith("pkg:") and not one.startswith("pkg:conda/") for one in _identities(component))
        for component in document.get("components", [])
    )


def findings(document: dict) -> list[dict]:
    """The known vulnerabilities, the exploited ones first."""
    parts = {one["bom-ref"]: one for one in document.get("components", [])}
    found = []
    for one in document.get("vulnerabilities", []):
        names = [one["id"], *(other["id"] for other in one.get("references", []))]
        ratings = one.get("ratings", [])
        severity = max((str(rating.get("severity", "unknown")) for rating in ratings), key=_rank, default="unknown")
        for affected in one.get("affects", []):
            part = parts.get(affected["ref"], {})
            found.append(
                {
                    "package": part.get("name", ""),
                    "version": part.get("version", ""),
                    "id": next((name for name in names if CVE.fullmatch(name)), one["id"]),
                    "exploited": any(rating.get("source", {}).get("name") == "CISA KEV" for rating in ratings),
                    "severity": severity,
                    "about": one.get("description", ""),
                    "advice": one.get("recommendation", ""),
                }
            )
    return sorted(found, key=lambda one: (not one["exploited"], -_rank(one["severity"]), one["package"], one["id"]))


def _rank(severity: str) -> int:
    return SEVERITIES.index(severity) if severity in SEVERITIES else SEVERITIES.index("unknown")
