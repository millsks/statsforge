"""How sessions and jobs report on SAS programs, and the pages that show how far each team is."""

from jupyterhub.handlers.base import BaseHandler
from tornado import web

from . import audit
from .claims import PLATFORM_GROUP
from .jobs_api import _Handler
from .launch import has_write_role
from .programs import (
    BY_HAND,
    CONVERTING,
    DROPPED,
    EFFORTS,
    MOST_REPORT,
    NOT_STARTED,
    RETIRED,
    SIDE_BY_SIDE,
    STATES,
    SWITCHED,
    WAITING,
    ProgramRefused,
    ProgramStore,
)

ALL_AT_ONCE = 5_000  # programs in one request
SHOWN = 500  # programs on one page


def _text(body: dict, name: str, most: int, needed: str = "") -> str:
    value = body.get(name)
    value = "" if value is None else value
    if not isinstance(value, str) or len(value) > most:
        raise web.HTTPError(400, f"{name} is text of up to {most} characters.")
    if needed and not value.strip():
        raise web.HTTPError(400, needed)
    return value.strip()


def _whole(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1 << 53:
        raise web.HTTPError(400, f"{name} is a whole number.")
    return value


def _report(blocks) -> list:
    """Only text in known shapes. It is shown to people, so nothing in it is taken as HTML."""
    made = []
    try:
        for kind, *rest in blocks:
            if kind in ("text", "heading"):
                made.append([kind, str(rest[0])])
            elif kind == "list":
                made.append([kind, [str(one) for one in rest[0]]])
            elif kind == "table":
                made.append([kind, [str(one) for one in rest[0]], [[str(one) for one in row] for row in rest[1]]])
            else:
                raise ValueError
    except TypeError, ValueError, IndexError:
        raise web.HTTPError(400, "That isn't a report of a comparison.") from None
    if sum(len(str(one)) for one in made) > MOST_REPORT:
        raise web.HTTPError(400, "The report is too long.")
    return made


# --- From a session -----------------------------------------------------------------------


class _Programs(_Handler):
    def initialize(self, scheduler, programs: ProgramStore):
        super().initialize(scheduler)
        self.programs = programs

    def shown(self, team, program: dict, matching: int | None = None) -> dict:
        if matching is None:
            matching = len(self.programs.progress(program, team.matching_cycles)["row"])
        address = f"{self.scheduler.settings.hub['public_url'].rstrip('/')}/hub/programs/{team.key}/{program['id']}"
        about = {name: value for name, value in program.items() if name not in ("team", "evidence")}
        return about | {"matching": matching, "needed": team.matching_cycles, "address": address}

    def find(self, team, name) -> dict:
        if found := self.programs.one(team.key, name=name):
            return found
        raise web.HTTPError(404, f"The team's list has no program called {name!r}.")


class Programs(_Programs):
    def get(self):
        _, team, _, _ = self.member(write=False)
        programs = self.programs.of(team.key)
        matching = self.programs.matching(team.key, programs)
        self.answer({"programs": [self.shown(team, one, matching[one["id"]]) for one in programs]})

    def post(self):
        """What the scanner found."""
        user, team, run, _ = self.member()
        given, found = (self.get_json_body() or {}).get("programs"), {}
        if not isinstance(given, list) or not 0 < len(given) <= ALL_AT_ONCE:
            raise web.HTTPError(400, f"Send up to {ALL_AT_ONCE:,} programs at once.")
        for one in given:
            name = _text(one, "name", 300, "Each program needs a name.")
            effort = _text(one, "effort", 10).lower()
            if effort not in EFFORTS:
                raise web.HTTPError(400, "The effort is easy, moderate or hard.")
            why, procs = _text(one, "why", 4000), _text(one, "procs", 4000)
            found[name] = {"name": name, "lines": min(_whole(one.get("lines", 0), "lines"), 10**9), "effort": effort}
            found[name] |= {"why": why, "procs": procs}
        person = run["author"] if run else user.name
        try:
            new, changed = self.programs.add(team.key, person, list(found.values()))
        except ProgramRefused as error:
            raise web.HTTPError(409, str(error)) from None
        if new or changed:
            self.audit("program.add", user.name, team, "", added=new, changed=changed)
        self.answer({"new": new, "changed": changed, "same": len(found) - new - changed})


class Look(_Programs):
    def get(self):
        _, team, _, _ = self.member(write=False)
        program = self.find(team, self.get_query_argument("name"))
        checks, log = self.programs.checks(program), self.programs.log(program)
        self.answer(self.shown(team, program) | {"checks": checks, "log": log})


class Step(_Programs):
    """Everything that moves one program on. A job can only add a comparison."""

    def post(self, step):
        user, team, run, _ = self.member()
        if run and step != "check":
            raise web.HTTPError(403, "A job can compare results. The other steps are for people.")
        body = self.get_json_body() or {}
        program, needed = self.find(team, _text(body, "name", 300, "Name the program.")), team.matching_cycles
        about, note = {}, _text(body, "note", 1000)
        try:
            match step:
                case "check":
                    about = self.check(program, user, run, body)
                case "change":
                    self.programs.change(program, user.name, **self.changes(body))
                case "ask":
                    self.programs.ask(program, user.name, needed, note)
                case "approve":
                    self.programs.approve(program, user.name, needed, note)
                case "refuse":
                    self.programs.refuse(program, user.name, self.reason(note))
                case "back":
                    self.programs.go_back(program, user.name, self.reason(note))
                case "drop":
                    self.programs.drop(program, user.name, self.reason(note))
                case "retire":
                    if not note:
                        raise ProgramRefused("Say where the program's code, logs and data files are kept.")
                    self.programs.retire(program, user.name, note)
        except ProgramRefused as error:
            raise web.HTTPError(409, str(error)) from None
        after = self.find(team, program["name"])
        self.audit(f"program.{step}", user.name, team, program["name"], state=after["state"], reason=note, **about)
        self.answer(self.shown(team, after))

    @staticmethod
    def reason(note: str) -> str:
        if not note:
            raise ProgramRefused("Say why, for whoever looks at this later.")
        return note

    def check(self, program, user, run, body) -> dict:
        if run and run["repeat_of"]:
            raise web.HTTPError(409, "A repeated run only compares with the first one, so this isn't counted.")
        if not isinstance(body.get("matches"), bool):
            raise web.HTTPError(400, "matches is true or false.")
        given = {"cycle": _text(body, "cycle", 40, "Name the cycle, such as 2026-12."), "matches": body["matches"]}
        given |= {"output": _text(body, "output", 100), "report": _report(body.get("report") or [])}
        given |= {name: _whole(body.get(name), name) for name in ("compared", "different")}
        if given["matches"] and (given["different"] or not given["compared"]):
            raise web.HTTPError(400, "Results without values, or with different ones, don't match.")
        given |= {"job": run["job_name"] if run else "", "run": run["id"] if run else ""}
        rows = [row for kind, *rest in given["report"] if kind == "table" for row in rest[1]]
        given["from_file"] = any(row[:1] == ["SAS"] and "SHA-256" in row[-1] for row in rows)
        number = self.programs.add_check(program, run["author"] if run else user.name, given)
        return {"check": number, "cycle": given["cycle"], "matches": given["matches"], "run": given["run"]}

    @staticmethod
    def changes(body) -> dict:
        found = {name: _text(body, name, most) for name, most in (("owner", 255), ("python", 300)) if name in body}
        if "state" in body:
            if body["state"] not in STATES:
                raise web.HTTPError(400, f"The state is one of {', '.join(BY_HAND)}.")
            found["state"] = body["state"]
        if "outputs" in body:
            outputs = body["outputs"]
            good = isinstance(outputs, list) and 0 < len(outputs) <= 50
            if not good or not all(isinstance(one, str) and len(one) <= 100 for one in outputs):
                raise web.HTTPError(400, "outputs is a list of up to 50 names.")
            found["outputs"] = list(dict.fromkeys(one.strip() for one in outputs))
        return found


# --- In the browser ------------------------------------------------------------------------


class _Shown(BaseHandler):
    def initialize(self, scheduler, programs: ProgramStore):
        self.statsforge, self.programs = scheduler.settings.current, programs

    async def prepare(self):
        self.traced = True
        audit.begin(self.request.headers.get("traceparent"))
        await super().prepare()

    @property
    def place(self) -> str:
        return f"{self.hub.base_url}programs"

    @property
    def groups(self) -> set[str]:
        return {group.name for group in self.current_user.groups}

    def teams(self) -> dict:
        """Their own, or all of them for an administrator of the platform."""
        groups = self.groups
        found = [team for one in self.statsforge.organizations.values() for team in one.teams.values()]
        return {team.key: team for team in found if team.key in groups or PLATFORM_GROUP in groups}

    def team(self, key: str):
        if found := self.teams().get(key):
            return found
        raise web.HTTPError(404, "There is no such team, or you can't see its programs.")

    def program(self, team, number: str) -> dict:
        if found := self.programs.one(team.key, program=number):
            return found
        raise web.HTTPError(404, "There is no such program.")

    async def show(self, page: str, **about):
        self.set_header("Cache-Control", "no-store")
        states = {"NOT_STARTED": NOT_STARTED, "CONVERTING": CONVERTING, "SIDE_BY_SIDE": SIDE_BY_SIDE}
        states |= {"WAITING": WAITING, "SWITCHED": SWITCHED, "RETIRED": RETIRED, "DROPPED": DROPPED, "STATES": STATES}
        self.finish(await self.render_template(page, place=self.place, **states, **about))


class Overview(_Shown):
    @web.authenticated
    async def get(self):
        teams = self.teams()
        counts = self.programs.counts(teams)
        rows = []
        for key in sorted(counts):
            found = counts[key]
            left = sum(found.values()) - found[DROPPED]
            done = found[SWITCHED] + found[RETIRED]
            share = round(100 * done / left) if left else 100
            rows.append({"team": teams[key], "counts": found, "all": left, "done": done, "share": share})
        await self.show("programs.html", rows=rows)


class Team(_Shown):
    @web.authenticated
    async def get(self, key):
        team, state = self.team(key), self.get_query_argument("state", "")
        found = self.programs.of(key)
        counts = {one: sum(program["state"] == one for program in found) for one in STATES}
        chosen = [one for one in found if not state or one["state"] == state]
        matching = self.programs.matching(key, chosen[:SHOWN])
        for one in chosen[:SHOWN]:
            if one["state"] in (SIDE_BY_SIDE, WAITING):
                one["row"] = matching[one["id"]]
        about = {"team": team, "programs": chosen[:SHOWN], "more": len(chosen) - SHOWN, "counts": counts}
        await self.show("programs_team.html", chosen=state, needed=team.matching_cycles, **about)


class One(_Shown):
    @web.authenticated
    async def get(self, key, number, problem: str = ""):
        team = self.team(key)
        program, needed = self.program(team, number), team.matching_cycles
        found, person = self.programs.progress(program, needed), self.current_user.name
        about = {"checks": self.programs.checks(program)[::-1], "log": self.programs.log(program)[::-1]}
        about |= {"row": found["row"], "cycles": found["cycles"][::-1], "needed": needed, "problem": problem}
        may = has_write_role(key, self.groups) and program["state"] == WAITING
        about["worked"] = person in self.programs.who_worked_on_it(program)
        await self.show("programs_one.html", team=team, program=program, may_decide=may, **about)

    @web.authenticated
    async def post(self, key, number):
        """Approve the switch, or not. Whoever approves it needs no notebook for that."""
        team = self.team(key)
        program, note = self.program(team, number), self.get_body_argument("note", "").strip()[:1000]
        if not has_write_role(key, self.groups):
            raise web.HTTPError(403, "Only members of the team can decide about its programs.")
        step, person = self.get_body_argument("step"), self.current_user.name
        try:
            if step == "approve":
                self.programs.approve(program, person, team.matching_cycles, note)
            elif step == "refuse":
                self.programs.refuse(program, person, Step.reason(note))
            else:
                raise web.HTTPError(400)
        except ProgramRefused as error:
            self.set_status(409)
            await self.get(key, number, str(error))
            return
        state = self.program(team, number)["state"]
        about = {"target": program["name"], "state": state, "reason": note, "address": self.request.remote_ip or ""}
        audit.write(f"program.{step}", person, key, **about)
        self.redirect(f"{self.place}/{key}/{number}")


class Evidence(_Shown):
    @web.authenticated
    async def get(self, key, number, check):
        team = self.team(key)
        program = self.program(team, number)
        found = self.programs.check(program, int(check)) if len(check) < 10 else None
        if found is None:
            raise web.HTTPError(404, "There is no such comparison.")
        await self.show("programs_check.html", team=team, program=program, check=found)


def handlers(scheduler, programs: ProgramStore) -> list:
    about = {"scheduler": scheduler, "programs": programs}
    team = "/programs/([a-z0-9-]+/[a-z0-9-]+)"
    return [
        ("/api/statsforge/programs", Programs, about),
        ("/api/statsforge/programs/look", Look, about),
        ("/api/statsforge/programs/(check|change|ask|approve|refuse|back|drop|retire)", Step, about),
        ("/programs", Overview, about),
        (team, Team, about),
        (f"{team}/([0-9a-f]{{16}})", One, about),
        (f"{team}/([0-9a-f]{{16}})/([0-9]+)", Evidence, about),
    ]
