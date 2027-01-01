"""How sessions publish forms, how people run them, and how a run gives back what it found.

People see a result like a published page, in a sealed frame without their sign-in.
"""

import base64
import binascii
import gzip
import json
from urllib.parse import quote, urlencode

from tornado import web

from .apps_api import AllApps, App, AppAction, AppLog, TakeDownApp, _Opened
from .forms import Forms, check_form, today
from .job_access import JobAccessRefused, is_account
from .job_store import ACTIVE, FAILED, FORM, RUNNING, STARTING, STOPPED, WAITING
from .jobs import JobError, run_behind
from .jobs_api import _Handler
from .pages import LONGEST_TITLE, PageRefused
from .questions import answers, as_entered, for_form, in_words
from .sealed import FRAME, SEALED

ASK = "ask."  # before the name of each answer, so that none can be mistaken for something else
GONE = "There is no such result, or it isn't yours. Results are kept for some days. Run the report again."
NOTHING = "The report ran, but it gave nothing to show. The team that made it can find out why."
BROKEN = "The report couldn't be made. The team that made it can see why in its log."


# --- From a session -----------------------------------------------------------------------


class _Forms:
    kind = FORM
    readers = "Readers can use forms, but not publish or change them."
    differs = ("ask", "time_zone")

    @property
    def served(self) -> Forms:
        return self.scheduler.forms

    def check(self, name: str, body: dict, team) -> dict:
        return check_form(name, body, team, self.scheduler.settings)

    def state(self, form: dict) -> str:
        going = sum(run["job_id"] == form["id"] for run in self.store.active())
        return f"{going} running or waiting" if going else "ready"


class AllForms(_Forms, AllApps):
    pass


class Form(_Forms, App):
    pass


class FormAction(_Forms, AppAction):
    pass


class FormLog(_Forms, AppLog):
    pass


class FormRuns(_Forms, App):
    """Who ran it and how it went, for the team. What they got is only for them."""

    async def get(self, name):
        _, team, _ = self.person(write=False)
        form = self.job(team, name)
        kept = ("id", "state", "reason", "asked_by", "created", "started", "ended")
        runs = [run for run in self.store.runs(team.key, name, kind=FORM) if run["job_id"] == form["id"]]
        self.answer({"runs": [{one: run[one] for one in kept} for run in runs]})


class OwnForm(_Handler):
    """For the program that makes a report: what its reader gets to see, and to download."""

    def post(self, part=None):
        user, server, _ = self.session()
        run = self.store.run(run_behind(server)) if is_account(user.name) else None
        if not run or run["kind"] != FORM or run["state"] not in (STARTING, RUNNING):
            raise web.HTTPError(403, "This session runs no form.")
        body, forms = self.get_json_body() or {}, self.scheduler.forms
        title = str(body.get("title") or "").strip()[:LONGEST_TITLE] or run["job_name"]
        try:
            content = base64.b64decode(body.get("content") or "", validate=True)
            if part:
                forms.results.add_file(run, str(body.get("name") or ""), content)
            else:
                forms.results.answer(run, forms.claims_of(run), title, content)
        except binascii.Error, TypeError:
            raise web.HTTPError(400, "That didn't arrive in one piece.") from None
        except PageRefused as error:
            raise web.HTTPError(400, str(error)) from None
        self.answer({})


# --- In the browser ------------------------------------------------------------------------


class _Used(_Opened):
    kind = FORM

    def _address(self, form: dict, more: str = "") -> str:
        return f"{self.place}/{form['team']}/{form['name']}{more}"

    async def show(self, form: dict, entered: dict | None = None, problems=None, message: str = "", status: int = 200):
        """The questions, with what someone entered or the usual answers."""
        given, day = entered or {}, today(form)
        questions = [for_form(one, day, given.get(one["name"])) for one in form["ask"]]
        about = {"form": form, "team": self.statsforge.team(form["team"]), "place": self._address(form)}
        about |= {"questions": questions, "problems": problems or {}, "message": message, "ask": ASK}
        about |= {"pages": f"{self.hub.base_url}pages", "may_take_down": self.may_take_down(form["team"])}
        kept = self.forms.results.of(form, self.current_user.name)
        about["kept"] = [one | {"said": in_words(form["ask"], one["choices"])} for one in kept]
        mine = [run for run in self.store.active() if run["job_id"] == form["id"]]
        about["going"] = [run for run in mine if run["asked_by"] == self.current_user.name]
        self.set_status(status)
        self.set_header("Cache-Control", "no-store")
        self.finish(await self.render_template("form.html", **about))


class ShowForm(_Used):
    @web.authenticated
    async def get(self, team, name):
        """An address can hold answers, such as ``?region=North``. They fill in the form, and run nothing."""
        form = await self.find_app(team, name)
        self.audit("form.open", form)
        given = {one["name"]: self.get_query_arguments(one["name"]) for one in form["ask"]}
        await self.show(form, {question: found for question, found in given.items() if found})

    @web.authenticated
    async def post(self, team, name):
        form = await self.find_app(team, name)
        entered = {one["name"]: self.get_body_arguments(f"{ASK}{one['name']}") for one in form["ask"]}
        values, problems = answers(form["ask"], entered, today(form))
        if problems:
            await self.show(form, entered, problems, status=400)
            return
        try:
            run = await self.forms.run(form, self.current_user.name, values)
        except (JobError, JobAccessRefused) as error:
            self.log.warning("The form %s of %s didn't run: %s", name, team, error)
            said = str(error) if isinstance(error, JobError) else BROKEN
            await self.show(form, entered, message=said, status=409)
            return
        choices = [f"{one}={json.dumps(value, ensure_ascii=False)}" for one, value in values.items()]
        self.audit("form.ask", form, run=run["id"], choices=choices)
        self.redirect(self._address(form, f"/results/{run['id']}"))


class _Result(_Used):
    async def find(self, team, name, run_id) -> tuple[dict, dict | None, dict | None]:
        """The form, the run while the hub still has it, and the result once there is one."""
        form = await self.find_app(team, name)
        run, result = self.store.run(run_id), self.forms.results.about(run_id)
        run = run if run and run["job_id"] == form["id"] and run["asked_by"] == self.current_user.name else None
        if result and (result["form"] != form["id"] or result["person"] != self.current_user.name):
            result = None
        if result and self.reader.missing(result):  # it holds something that they may not see any more
            result = run = None
        if run is None and result is None:
            raise web.HTTPError(404, GONE)
        if run and run["state"] in (*ACTIVE, FAILED, STOPPED):
            result = None  # it isn't finished, or what there is can't be trusted
        return form, run, result

    def state(self, run: dict | None, result: dict | None) -> dict:
        if result:
            return {"state": "ready", "said": ""}
        if run["state"] == WAITING:
            before = self.forms.waits_behind(run)
            return {"state": "going", "said": f"Your report is waiting for its turn{_before(before)}."}
        if run["state"] in ACTIVE:
            return {"state": "going", "said": "Your report is being made. This can take a minute or more."}
        # Only the hub's own words, and never what the program wrote.
        said = {STOPPED: run["reason"] or BROKEN, FAILED: BROKEN}.get(run["state"], NOTHING)
        return {"state": "ended", "said": said}


def _before(number: int) -> str:
    return f", after {number} other{'s' if number > 1 else ''}" if number else ""


class ShowResult(_Result):
    @web.authenticated
    async def get(self, team, name, run_id):
        form, run, result = await self.find(team, name, run_id)
        choices = (result or run)["choices" if result else "parameters"]
        again = [(one["name"], text) for one in form["ask"] for text in as_entered(one, choices.get(one["name"]))]
        about = {"form": form, "team": self.statsforge.team(team), "result": result, "run": run_id, "frame": FRAME}
        about |= {"said": in_words(form["ask"], choices), "place": self._address(form), "now": self.state(run, result)}
        about |= {"again": f"{self._address(form)}?{urlencode(again)}", "pages": f"{self.hub.base_url}pages"}
        if result:
            self.audit("form.view", form, run=run_id)
        self.set_header("Cache-Control", "no-store")
        self.set_header("Content-Security-Policy", f"{self.content_security_policy}; frame-src 'self'")
        self.finish(await self.render_template("form_result.html", **about))


class ResultState(_Result):
    """The page asks this until the report is there."""

    @web.authenticated
    async def get(self, team, name, run_id):
        _, run, result = await self.find(team, name, run_id)
        self.set_header("Cache-Control", "no-store")
        self.finish(self.state(run, result))


class ResultContent(_Result):
    @web.authenticated
    async def get(self, team, name, run_id):
        form, _, result = await self.find(team, name, run_id)
        if self.request.headers.get("Sec-Fetch-Dest", "iframe") != "iframe":
            self.redirect(self._address(form, f"/results/{run_id}"))  # outside its frame, it could lead people away
            return
        content = self.forms.results.page(run_id) if result else None
        if content is None:
            raise web.HTTPError(404, GONE)
        self.set_header("Content-Security-Policy", SEALED)
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.set_header("X-Content-Type-Options", "nosniff")
        self.set_header("Referrer-Policy", "no-referrer")
        self.finish(gzip.decompress(content))


class ResultFile(_Result):
    @web.authenticated
    async def get(self, team, name, run_id, file):
        form, _, result = await self.find(team, name, run_id)
        content = self.forms.results.file(run_id, file) if result else None
        if content is None:
            raise web.HTTPError(404, GONE)
        self.audit("form.download", form, run=run_id, file=file)
        # Always something to save, and never something that the browser opens as a part of this site.
        self.set_header("Content-Type", "application/octet-stream")
        self.set_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(file, safe='')}")
        self.set_header("Content-Security-Policy", "sandbox; default-src 'none'")
        self.set_header("Cache-Control", "no-store")
        self.set_header("X-Content-Type-Options", "nosniff")
        self.finish(content)


class StopResult(_Result):
    @web.authenticated
    async def post(self, team, name, run_id):
        form, run, _ = await self.find(team, name, run_id)
        if run and run["state"] in ACTIVE:
            await self.scheduler.stop(run, self.current_user.name)
        self.redirect(self._address(form))


class TakeDownForm(TakeDownApp):
    kind = FORM


def handlers(scheduler, pages) -> list:
    about = {"scheduler": scheduler}
    readers = about | {"pages": pages}
    form, api = "/forms/([a-z0-9-]+/[a-z0-9-]+)/([a-z0-9-]+)", "/api/statsforge/forms"
    result = f"{form}/results/([0-9a-f]+)"
    return [
        (api, AllForms, about),
        (f"{api}/([a-z0-9-]+)", Form, about),
        (f"{api}/([a-z0-9-]+)/(approve|put-back)", FormAction, about),
        (f"{api}/([a-z0-9-]+)/log", FormLog, about),
        (f"{api}/([a-z0-9-]+)/runs", FormRuns, about),
        ("/api/statsforge/own-form", OwnForm, about),
        ("/api/statsforge/own-form/(files)", OwnForm, about),
        (form, ShowForm, readers),
        (result, ShowResult, readers),
        (f"{result}/state", ResultState, readers),
        (f"{result}/content", ResultContent, readers),
        (f"{result}/files/([^/]+)", ResultFile, readers),
        (f"{result}/stop", StopResult, readers),
        (f"{form}/take-down", TakeDownForm, readers),
    ]
