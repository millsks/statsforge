"""Inside Statsforge names real files and functions, and shows the same examples as the conversion guide."""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
PAGE = (ROOT / "docs" / "infographics" / "inside-statsforge.html").read_text(encoding="utf-8")
# The page shortens folders to names, such as HU+'launch.py'.
FOLDERS = dict(re.findall(r"\b([A-Z]{1,2})='((?:packages|tests)/[^']*/)'", PAGE))
FILES = re.search(r"const FILES=\[\n(.*?)\];\n", PAGE, re.S)[1].split("\n")
FILE = r"(?:\b([A-Z]{1,2})\+)?'([^']*)'"


def path(folder: str, name: str) -> Path:
    return ROOT / (FOLDERS[folder] if folder else "") / name


def test_every_file_exists():
    named = {
        path(folder, name) for folder, name in re.findall(r"\b([A-Z]{1,2})\+'([\w./-]+)'", PAGE) if folder in FOLDERS
    }
    named |= {ROOT / name for name in re.findall(r"'((?:packages|deploy|docs|tests|release)/[\w./-]+\.\w+)'", PAGE)}
    assert len(named) > 70
    assert not [str(one.relative_to(ROOT)) for one in named if not one.is_file()]


@pytest.mark.parametrize("line", FILES, ids=lambda line: line.split(",")[1].strip("'"))
def test_the_code_map_names_real_functions(line):
    folder, name, functions = re.match(rf"\['[\w-]+',{FILE},'(?:[^'\\]|\\.)*','([^']*)'", line).groups()
    code = path(folder, name).read_text(encoding="utf-8")
    missing = [one for one in functions.split(", ") if one and not re.search(rf"\b(def|class) {one}\b", code)]
    assert not missing


def test_every_source_file_is_on_the_map():
    on_it = {path(*re.match(rf"\['[\w-]+',{FILE}", line).groups()) for line in FILES}
    code = {one for one in ROOT.glob("packages/*/src/**/*.py") if "template" not in one.parts}
    left_out = {one for one in code - on_it if one.name not in ("__init__.py", "__main__.py")}
    assert not [str(one.relative_to(ROOT)) for one in left_out]


def test_the_examples_match_the_conversion_guide():
    guide = (ROOT / "docs" / "guides" / "convert-sas-programs.md").read_text(encoding="utf-8")
    examples = json.loads(re.search(r"const PAT=(\[.*?\n\]);\n", PAGE, re.S)[1])
    assert len(examples) == 6
    for title, sas, python, result, _ in examples:
        shown = f"```sas\n{sas}\n```\n\n```python\n{python}\n```\n\n```text\n{result}\n```"
        assert shown in guide, title
