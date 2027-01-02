"""Turns a lesson's Markdown into a notebook, and finds its exercises.

Python blocks become cells. What follows ``python`` says more about one:

    ```python                 a cell to run
    ```python raises          a cell that is meant to fail
    ```python exercise 2.1    a cell to fill in, with a check at the end
    ```python solution 2.1    an answer, which isn't in the notebook. Add ``ordered`` if the order of the rows counts.
    ```python wrong 2.1: Why  a usual mistake, and what to say about it
    ```hint 2.1               help before the answer

Everything else is text, SAS code included. So is ``py``, for Python that can't run everywhere, such as making a job.
"""

import json
import re
import tomllib
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

LESSONS = Path(__file__).parent / "lessons"
BLOCK = re.compile(r"^```(python|hint)\b[ ]*(.*?)\n(.*?)^```$", re.M | re.S)
LEVELS = {"1": "Novice", "2": "Intermediate", "3": "Advanced", "4": "Pro"}


@dataclass
class Exercise:
    number: str
    solution: str = ""
    ordered: bool = False
    wrong: list[tuple[str, str]] = field(default_factory=list)  # what to say, and the code
    hint: str = ""


@dataclass
class Lesson:
    name: str  # of its file
    title: str
    minutes: int
    level: str
    cells: list[tuple[str, str, bool]]  # markdown or code, what it says, and whether it is meant to fail
    exercises: dict[str, Exercise]

    def notebook(self) -> str:
        cells = [
            {
                "cell_type": "code",
                "id": "setup",
                "metadata": {},
                "execution_count": None,
                "outputs": [],
                "source": "# Run this cell first. It brings in what checks your answers.\n"
                "from statsforge_sas.course import check, hint, solution",
            }
        ]
        for place, (kind, text, fails) in enumerate(self.cells):
            cell = {"cell_type": kind, "id": f"cell-{place}", "metadata": {}, "source": text}
            if kind == "code":
                cell |= {"execution_count": None, "outputs": []}
                if fails:
                    cell["metadata"] = {"tags": ["raises-exception"]}
            cells.append(cell)
        # The title and what the lesson is about come first, and then that cell.
        title, heading, rest = cells[1]["source"].partition("\n## ")
        if heading:
            cells[1]["source"] = f"## {rest}"
            cells.insert(0, {"cell_type": "markdown", "id": "title", "metadata": {}, "source": title.strip()})
        else:
            cells[0], cells[1] = cells[1], cells[0]
        kernel = {"name": "python3", "display_name": "Python 3 (ipykernel)", "language": "python"}
        about = {"kernelspec": kernel, "language_info": {"name": "python"}}
        made = {"cells": cells, "metadata": about, "nbformat": 4, "nbformat_minor": 5}
        return json.dumps(made, indent=1, ensure_ascii=False) + "\n"


def read(name: str, text: str) -> Lesson:
    title = re.match(r"# (.+)\n", text)[1]
    minutes = int(re.search(r"(\d+) minutes", text)[1])
    exercises: dict[str, Exercise] = {}
    cells, done = [], 0

    def exercise(number) -> Exercise:
        return exercises.setdefault(number, Exercise(number))

    for block in BLOCK.finditer(text):
        kind, about, code = block[1], block[2].strip(), block[3].rstrip()
        before = text[done : block.start()].strip()
        if before:
            cells.append(("markdown", before, False))
        done = block.end()
        role, _, rest = about.partition(" ")
        if kind == "hint":
            exercise(about).hint = code
        elif role == "exercise":
            exercise(rest)
            cells.append(("code", f'{code}\n\ncheck("{rest}", answer)', False))
        elif role == "solution":
            number, _, order = rest.partition(" ")
            exercise(number).solution, exercise(number).ordered = code, order == "ordered"
        elif role == "wrong":
            number, _, why = rest.partition(": ")
            exercise(number).wrong.append((why, code))
        else:
            cells.append(("code", code, role == "raises"))
    if rest := text[done:].strip():
        cells.append(("markdown", rest, False))
    return Lesson(name, title, minutes, LEVELS[name[0]], cells, exercises)


@cache
def lessons() -> dict[str, Lesson]:
    return {file.stem: read(file.stem, file.read_text(encoding="utf-8")) for file in sorted(LESSONS.glob("*.md"))}


@cache
def exercises() -> dict[str, Exercise]:
    return {number: one for lesson in lessons().values() for number, one in lesson.exercises.items()}


@cache
def menu_lessons() -> list[dict]:
    """The lessons for people who use menus. They are steps to follow in JupyterLab, with questions."""
    return tomllib.loads((LESSONS / "menus.toml").read_text(encoding="utf-8"))["lesson"]
