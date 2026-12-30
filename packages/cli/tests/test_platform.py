import re
import tomllib
from importlib import metadata
from pathlib import Path

import pytest
from statsforge.main import main
from statsforge.platform import create
from statsforge.project import ProjectError, find_root, list_packs, new_pack
from statsforge_hub.settings import load_settings

ROOT = Path(__file__).parents[3]


def read(file):
    return tomllib.loads(file.read_text(encoding="utf-8"))


def test_a_new_platform_has_what_it_needs(tmp_path):
    folder = create(tmp_path / "My Platform", [])
    manifest, version = read(folder / "pixi.toml"), metadata.version("statsforge")
    assert manifest["workspace"]["name"] == "my-platform"
    assert manifest["workspace"]["channels"] == ["conda-forge"]
    assert manifest["feature"]["app"]["dependencies"]["statsforge-hub"] == f"=={version}"
    assert manifest["feature"]["session"]["dependencies"]["statsforge-sas"] == f"=={version}"
    settings = load_settings(folder / "statsforge.toml")
    assert set(settings.packs) == {"data-science", "data-engineering", "visualization"}
    for library in ("fraud/alerts.xpt", "risk/accounts.xpt"):
        assert (folder / "examples" / "libraries" / library).stat().st_size > 0
    assert (folder / "examples/database/fraud.sql").exists() and (folder / "examples/notebooks").is_dir()
    assert ".dev" in (folder / ".gitignore").read_text()

    # What the image is built from is let through, and nothing else is.
    copied = re.findall(r"^COPY (?!--from)(.+) \S+$", (folder / "Containerfile").read_text(), re.M)
    allowed = (folder / ".dockerignore").read_text().split()
    assert allowed == ["*", *(f"!{name}" for names in copied for name in names.split())]

    # The other commands work in it.
    assert find_root(folder / "examples") == folder
    new_pack(folder, "risk-modeling", ["xgboost"])
    assert ("risk-modeling", "0.1.0", False) in list_packs(folder)


def test_a_company_can_use_its_own_channels(tmp_path):
    ours, mirror = "https://conda.example.com/statsforge/", "https://conda.example.com/api/conda-forge"
    folder = create(
        tmp_path / "platform", ["file:///srv/channel", ours, mirror, "https://other.example.com/conda-forge"]
    )
    assert read(folder / "pixi.toml")["workspace"]["channels"][:3] == ["file:///srv/channel", ours, mirror]
    settings = load_settings(folder / "statsforge.toml")
    assert settings.sources["conda-forge"].url == mirror
    assert settings.sources["conda-forge-2"].url == "https://other.example.com/conda-forge"
    assert {"statsforge", "conda-forge", "conda-forge-2", "pypi"} <= set(settings.sources)
    assert "conda.anaconda.org" not in (folder / "statsforge.toml").read_text(encoding="utf-8")


@pytest.mark.parametrize("channel", ["conda-forge", "https://ana:secret@conda.example.com/x", "ftp://x/y", ""])
def test_unusable_channels_leave_nothing_behind(tmp_path, channel, capsys):
    assert main(["init", str(tmp_path / "platform"), "--channel", channel]) == 1
    assert "secret" not in capsys.readouterr().err
    assert not (tmp_path / "platform").exists()


def test_nothing_is_overwritten(tmp_path):
    (tmp_path / "notes.txt").write_text("mine")
    with pytest.raises(ProjectError, match="new folder"):
        create(tmp_path, [])
    assert [file.name for file in tmp_path.iterdir()] == ["notes.txt"]


def test_the_platform_matches_what_this_repository_runs():
    """The two Pixi files say the same thing in different ways, so an upgrade here can't be forgotten there."""
    ours, theirs = read(ROOT / "pixi.toml"), read(ROOT / "packages/cli/src/statsforge/template/pixi.toml")
    for pack in ("data-science", "data-engineering", "visualization", "py314", "postgres17"):
        assert ours["feature"][pack] == theirs["feature"][pack]
    session = theirs["feature"]["session"]["dependencies"]
    supplied = {
        "pandas",
        "pyarrow",
        "pyreadstat",
        "requests",
        "xlsxwriter",
        "matplotlib-base",
        "python-docx",
        "python-pptx",
        "weasyprint",
    }  # statsforge-sas asks for these itself
    assert {name: version for name, version in session.items() if name != "statsforge-sas"} == {
        name: version for name, version in ours["feature"]["session"]["dependencies"].items() if name not in supplied
    }
    assert ours["workspace"]["requires-pixi"] == theirs["workspace"]["requires-pixi"]
    # Each package asks for what this repository installs alongside it.
    for feature, packages in {"hub": ("hub", "spawners"), "gateway": ("gateway",)}.items():
        asked = {
            requirement.replace(";", " ").replace(">", " ").split()[0].split("=")[0]
            for name in packages
            for requirement in read(ROOT / "packages" / name / "pyproject.toml")["project"]["dependencies"]
        }
        assert set(ours["feature"][feature]["dependencies"]) <= asked


def test_every_package_has_one_version():
    projects = [read(file)["project"] for file in ROOT.glob("packages/*/pyproject.toml")]
    assert len(projects) == 5 and len({project["version"] for project in projects}) == 1
    pins = [item for project in projects for item in project.get("dependencies", []) if item.startswith("statsforge")]
    assert pins and all(pin.endswith(f"=={projects[0]['version']}") for pin in pins)
