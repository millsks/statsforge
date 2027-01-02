"""What the Learn panel in JupyterLab asks: the lessons, a notebook to open, and whether an answer is right."""

import asyncio
import os
import tempfile
from pathlib import Path

from jupyter_server.base.handlers import APIHandler
from jupyter_server.utils import url_path_join
from tornado import web

from . import data, progress
from .reading import LEVELS, Lesson, lessons, menu_lessons


def _file(lesson: Lesson) -> Path:
    level = next(number for number, name in LEVELS.items() if name == lesson.level)
    number = next(iter(lesson.exercises)).partition(".")[0]  # lessons are counted through all the levels
    name = f"{number} {lesson.title.replace(':', ' -')}"
    if number.startswith("P"):
        name = f"Practice {number[1:]} - {lesson.title.partition(': ')[2]}"
    return progress.folder() / f"{level} {lesson.level}" / f"{name.rstrip('.')}.ipynb"


def state() -> dict:
    done = progress.done()
    levels = {}
    for lesson in lessons().values():
        about = {"name": lesson.name, "title": lesson.title, "minutes": lesson.minutes}
        about |= {"exercises": len(lesson.exercises), "done": len(done & set(lesson.exercises))}
        levels.setdefault(lesson.level, []).append(about | {"opened": _file(lesson).exists()})
    menus = []
    for lesson in menu_lessons():
        about = {name: lesson[name] for name in ("name", "title", "minutes", "intro", "steps")}
        asked = [{"number": one["number"], "text": one["text"]} for one in lesson["question"]]
        menus.append(about | {"questions": [one | {"done": one["number"] in done} for one in asked]})
    return {"levels": [{"name": name, "lessons": found} for name, found in levels.items()], "menus": menus}


def prepare(name: str = "", again: bool = False) -> Path | None:
    """Make the data, and the notebook of a lesson if there isn't one. A fresh copy keeps the earlier one beside it."""
    data.make(progress.folder() / "data")
    if not name:
        return None
    lesson = lessons().get(name)
    if lesson is None:
        raise KeyError(name)
    file = _file(lesson)
    if file.exists():
        if not again:
            return file
        os.replace(file, file.with_name(f"{file.stem} (earlier copy).ipynb"))
    file.parent.mkdir(parents=True, exist_ok=True)
    handle, new = tempfile.mkstemp(dir=file.parent, prefix=".", suffix=".tmp")
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(lesson.notebook())
    os.chmod(new, 0o644)
    os.replace(new, file)
    return file


def right(number: str, answer: str) -> bool:
    question = next(one for lesson in menu_lessons() for one in lesson["question"] if one["number"] == number)
    wanted, given = question["answer"], answer.strip()
    if isinstance(wanted, str):
        found = given.casefold() == wanted.casefold()
    else:
        try:
            found = abs(float(given.replace(",", "").lstrip("$")) - wanted) <= question.get("within", 0)
        except ValueError:
            found = False
    if found:
        progress.finished(number)
    return found


class CourseHandler(APIHandler):
    def initialize(self, server):
        self.server = server

    @web.authenticated
    async def get(self):
        self.finish(await asyncio.to_thread(state))

    @web.authenticated
    async def post(self):
        asked = self.get_json_body() or {}
        try:
            if "answer" in asked:
                self.finish({"right": await asyncio.to_thread(right, str(asked["number"]), str(asked["answer"]))})
                return
            file = await asyncio.to_thread(prepare, str(asked.get("lesson", "")), asked.get("again") is True)
        except KeyError, StopIteration:
            raise web.HTTPError(404, "There is no such lesson.") from None
        except OSError as error:
            self.set_status(400)
            self.finish({"message": f"The lesson can't be saved in your files: {error.strerror}."})
            return
        path = ""
        if file:
            root = Path(self.server.contents_manager.root_dir)  # JupyterHub sets it after this extension has loaded
            try:
                path = file.relative_to(root).as_posix()  # the home folder may be a link, so links aren't followed
            except ValueError:
                self.set_status(400)
                self.finish({"message": f"The lesson is in {file}, which this JupyterLab can't open."})
                return
        self.finish({"path": path})


def add_course(server):
    base = server.web_app.settings["base_url"]
    handler = (url_path_join(base, "statsforge", "course"), CourseHandler, {"server": server})
    server.web_app.add_handlers(".*$", [handler])
