"""A list of exactly which packages something uses, for security and audit (an SBOM).

>>> from statsforge_sas import sbom
>>> sbom()                              # this session, with whatever you added yourself
>>> sbom(run="527bc437a1044b8e")        # what a job's run used on that day
>>> sbom(project="churn").save("churn.cdx.json")
"""

import base64
import json
import os
from dataclasses import dataclass
from html import escape
from pathlib import Path

from .installed import installed
from .jobs import JobError, _ask


@dataclass(frozen=True)
class Sbom:
    """The document, and the vulnerabilities that are known today."""

    of: str
    document: dict
    findings: list[dict]
    checked: bool
    not_covered: int

    @property
    def packages(self):
        """Every package, as a table."""
        import pandas as pd

        if "components" in self.document:
            rows = [(one["name"], one.get("version"), one.get("purl", "")) for one in self.document["components"]]
        else:
            found = [one for one in self.document["packages"] if one["SPDXID"] != "SPDXRef-Package-root"]
            rows = [(one["name"], one.get("versionInfo"), one.get("downloadLocation", "")) for one in found]
        return pd.DataFrame(rows, columns=["package", "version", "from"])

    @property
    def vulnerabilities(self):
        """What is known today, the exploited ones first."""
        import pandas as pd

        if not self.checked:
            raise JobError("This wasn't checked. Use sbom(..., check=True).")
        names = {"package": "package", "version": "version", "id": "id", "exploited": "exploited"}
        names |= {"severity": "severity", "about": "about", "advice": "advice"}
        return pd.DataFrame([{new: one[old] for old, new in names.items()} for one in self.findings], columns=[*names])

    def save(self, to: str | os.PathLike) -> Path:
        """Write the document, such as to ``sbom.cdx.json``, for whoever asked for it."""
        path = Path(to)
        path.write_text(json.dumps(self.document, indent=2), encoding="utf-8")
        return path

    def _summary(self) -> list[str]:
        lines = [f"SBOM of {self.of}: {len(self.packages):,} packages"]
        if self.checked:
            exploited = [one for one in self.findings if one["exploited"]]
            lines.append(f"Known vulnerabilities today: {len(self.findings):,}, exploited: {len(exploited):,}")
            lines += [
                f"  {one['package']} {one['version']}: {one['id']}. {one['advice']}".rstrip() for one in exploited
            ]
            if self.not_covered:
                lines.append(f"Not in the vulnerability database: {self.not_covered:,} packages, such as C libraries")
        return lines

    def _more(self) -> list[tuple[str, str]]:
        name = "sbom.cdx.json" if "components" in self.document else "sbom.spdx.json"
        more = [(".packages", "the packages, as a table"), (f'.save("{name}")', "the SBOM itself, as a file")]
        return [*more, (".vulnerabilities", "all of them, as a table")] if self.checked else more

    def __repr__(self):
        width = max(len(code) for code, _ in self._more())
        return "\n".join([*self._summary(), "", *(f"{code:{width}}  {what}" for code, what in self._more())])

    def _repr_html_(self):
        """In a notebook, the packages come right below the summary."""
        rows = self.packages.fillna("").itertuples(index=False)
        cells = "".join("<tr>" + "".join(f"<td>{escape(str(one))}</td>" for one in row) + "</tr>" for row in rows)
        more = "<br>".join(f"<code>{escape(code)}</code> {what}" for code, what in self._more()[1:])
        return (
            f"<pre>{escape(chr(10).join(self._summary()))}</pre>"
            '<div style="max-height: 20em; overflow: auto" tabindex="0" role="region" aria-label="Packages"><table>'
            "<thead><tr><th>Package</th><th>Version</th><th>From</th></tr></thead>"
            f"<tbody>{cells}</tbody></table></div><p>{more}</p>"
        )


def sbom(
    *,
    run: str = "",
    release: str = "",
    project: str | os.PathLike = "",
    environment: str = "default",
    check: bool = False,
    format: str = "cyclonedx",
) -> Sbom:
    """An SBOM of a job's ``run``, a ``release``, a Pixi ``project``, or this session if you name nothing.

    ``check`` also looks up which vulnerabilities are known today. ``format`` is cyclonedx or spdx.
    """
    if run and (release or project):
        raise ValueError("Name a run, a release or a project")
    about = {"check": check, "format": format, "environment": environment}
    if run:
        about |= {"run": run}
    elif release:
        about |= {"release": release, "project": str(project) if project else None}
    elif project:
        folder = Path(project)
        if not folder.is_absolute() and not folder.exists() and (Path.home() / "projects" / folder).exists():
            folder = Path.home() / "projects" / folder  # where new_project makes them
        lock = folder / "pixi.lock"
        if not lock.is_file():
            raise FileNotFoundError(f"There is no pixi.lock in {folder}")
        about |= {"lock": base64.b64encode(lock.read_bytes()).decode(), "name": folder.resolve().name}
    else:
        about |= {"installed": base64.b64encode(installed()).decode(), "name": "session"}
    found = _ask("POST", "sbom", json=about).json()
    return Sbom(found["about"], found["document"], found["findings"], found["checked"], found["not_covered"])
