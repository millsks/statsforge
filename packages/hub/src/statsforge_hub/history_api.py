"""What the data gateway and sessions tell the hub about results, and what people ask about them."""

import asyncio
import json
import re
from importlib import metadata

from jupyterhub.utils import isoformat
from tornado import web

from .git_api import GATEWAY
from .history import BY_HAND, CHECK, JOB, READ, REPORT, SAVE, HistoryStore, by_hand_id, parse_moment, table_place
from .job_access import is_account
from .jobs import APP_SERVER, SERVER
from .jobs_api import _Handler
from .needed import Needed

PROGRAM = re.compile(r"[0-9a-f]{32}|")
FINGERPRINT = re.compile(r"file:[0-9a-f]{64}")
LONGEST = 500
# Fingerprints stay in the database. Someone could try values until one matches a row that they may not see.
HIDDEN = ("id", "maker", "place", "fingerprint", "asked_hash", "team", "copy", "rules")


class _History(_Handler):
    def initialize(self, scheduler, history: HistoryStore):
        super().initialize(scheduler)
        self.history = history

    def maker(self, team, person: str, server: str, started: str, program: str) -> dict:
        """Who or what is behind this. For a job, everything comes from the hub's own records."""
        spawner = self._spawner(person, server)
        about = {
            "team": team.key,
            "person": person,
            "image": str(getattr(spawner, "image", "") or ""),
            "platform": metadata.version("statsforge-hub"),
            "file": "",
            "about": "{}",
        }
        empty = dict.fromkeys(("job", "release", "commit", "source", "code_hash", "lock_hash"), "") | {"due": None}
        if is_account(person) and server.startswith(APP_SERVER):
            raise web.HTTPError(400, "A live app makes no results that are kept.")
        if is_account(person) and server.startswith(SERVER):
            run = self.store.run(server.removeprefix(SERVER))
            if run is None or run["team"] != team.key:
                raise web.HTTPError(400, "There is no such run.")
            release = self.store.release(run["release_id"]) if run["release_id"] else None
            return self.history.maker_of(run, release, about["image"])
        chosen = (spawner.user_options or {}).get("pack", "") if spawner else ""
        identity = by_hand_id(team.key, person, server, started, program)
        return about | empty | {"id": identity, "kind": BY_HAND, "pack": self.history.pack(chosen)}

    def _spawner(self, person: str, server: str):
        user = self.find_user(person)
        return user.spawners[server] if user is not None and server in user.orm_spawners else None


class Records(_History):
    """From the data gateway: what it read and saved for sessions."""

    async def post(self):
        caller = self.current_user
        if getattr(caller, "kind", "") != "service" or caller.name != GATEWAY:
            raise web.HTTPError(403, "Only the data gateway can add these.")
        events = (self.get_json_body() or {}).get("events", [])
        if any(given["kind"] not in (READ, SAVE) or not PROGRAM.fullmatch(given["program"]) for given in events):
            raise web.HTTPError(400, "That isn't a record.")
        makers, found = {}, []
        for given in events:
            team = self.scheduler.settings.team(given["team"])
            if team is None:  # removed in the meantime, and the records of other teams still count
                self.log.warning("A record is of a team that isn't there any more: %s", given["team"])
                continue
            about = given["person"], given["server"], given["started"], given["program"]
            key = team.key, *about
            if key not in makers:
                try:
                    makers[key] = self.maker(team, *about)
                except web.HTTPError as error:  # a run that was deleted in the meantime
                    self.log.warning("A record has no maker: %s", error.log_message)
                    makers[key] = None
                await asyncio.sleep(0)  # there can be many, and everyone else uses the hub too
            if maker := makers[key]:
                found.append((maker, self._event(team, maker, given)))
        # The gateway waits for the answer before it sends more, so they stay in order.
        await asyncio.to_thread(self.history.add_all, found)
        self.answer({})

    @staticmethod
    def _event(team, maker: dict, given: dict) -> dict:
        return {
            "kind": CHECK if maker.get("repeat_of") and given["kind"] == SAVE else given["kind"],
            "place": table_place(team, given["library"], given["table"]),
            "name": f"{given['library']}.{given['table'].lower()}",
            "asked": json.dumps(given.get("asked") or {}),
            "asked_hash": given.get("asked_hash", ""),
            "rows": given.get("rows"),
            "fingerprint": given.get("fingerprint", ""),
            "limited": given.get("limited") is True,
            "copy": given.get("copy", ""),
            "rules": given.get("rules", ""),
            "reported": False,
            "at": parse_moment(given["at"]),
        }


class Reported(_History):
    """From a session: SAS files that it read, reports that it saved, and which notebook this is.

    Its own library says so, and someone could make it say something else. The records are marked for that.
    """

    def post(self):
        user, server, key = self.session()
        team, body = self.scheduler.settings.team(key), self.get_json_body() or {}
        program = str(body.get("program", ""))
        if team is None or not PROGRAM.fullmatch(program):
            raise web.HTTPError(400, "That isn't a record.")
        started = isoformat(user.spawners[server].orm_spawner.started) or ""  # as the gateway gets it from the hub
        maker = self.maker(team, user.name, server, started, program)
        events = []
        for given in body.get("events", [])[:100]:
            kind, name = given.get("kind"), str(given.get("name", ""))[:LONGEST]
            if kind not in (READ, REPORT) or not name:
                raise web.HTTPError(400, "A session can report files that it read, and reports that it saved.")
            fingerprint, rows = str(given.get("fingerprint", ""))[:100], given.get("rows")
            place = f"report:{name}"
            if kind == READ:
                library, _, table = name.partition(".")
                if team.libraries.get(library, {}).get("kind") != "sas":
                    raise web.HTTPError(400, "Only SAS files are reported. The gateway knows the rest.")
                place = table_place(team, library, table)
            events.append(
                {
                    "kind": CHECK if maker.get("repeat_of") and kind == REPORT else kind,
                    "place": place,
                    "name": name,
                    "asked": "{}",
                    "asked_hash": "",
                    "rows": rows if isinstance(rows, int) else None,
                    "fingerprint": fingerprint,
                    "limited": False,
                    "reported": True,
                }
            )
        self.history.add(maker, events)
        if maker["kind"] == BY_HAND and body.get("file"):
            about = {name: str(body[name])[:LONGEST] for name in ("commit", "source", "changed") if body.get(name)}
            self.history.describe(maker["id"], team.key, str(body["file"]), about)
        self.answer({"record": maker["id"]})


class Look(_History):
    """For people: how something was made, and what was made from it."""

    def get(self):
        _, _, key = self.session()
        team = self.scheduler.settings.team(key)
        if team is None:
            raise web.HTTPError(403, "You no longer have access to this team.")
        table, fingerprint = self.get_argument("table", ""), self.get_argument("file", "")
        record = self.get_argument("record", "")
        if table:
            library, _, name = table.partition(".")
            if library not in team.libraries or not name:
                raise web.HTTPError(404, f"No table {table!r} for this team. Write it as library.table.")
            place = table_place(team, library, name)
            made, used = self.history.made(key, place=place), self.history.used(key, place)
        elif FINGERPRINT.fullmatch(fingerprint):
            made, used = self.history.made(key, fingerprint=fingerprint), []
        elif re.fullmatch("[0-9a-f]{16}", record):
            made, used = self.history.made(key, maker=record, most=50), []
        else:
            raise web.HTTPError(400, "Name a table, a file or a record.")
        self.answer({"made": [_shown(one) for one in made], "used": [_shown(one) for one in used]})


def _shown(event: dict) -> dict:
    found = {name: value for name, value in event.items() if name not in HIDDEN}
    found |= {"asked": json.loads(event["asked"]), "record": event["maker"]}
    if by := event.get("by"):
        found["by"] = _maker(by)
    if "read" in event:
        found["read"] = [_shown(one) for one in event["read"]]
    return found


def _maker(by: dict) -> dict:
    """For people. The claims say what the team's job account may see, which isn't everyone's business."""
    kept = {name: value for name, value in by.items() if name not in ("team", "claims", "code_ref", "bundled")}
    return kept | {"about": json.loads(by["about"]), "parameters": json.loads(by["parameters"])}


class ForGateway(_History):
    """Whether a session repeats a run, and what that run read. And which copies nobody needs any more."""

    def _check(self):
        caller = self.current_user
        if getattr(caller, "kind", "") != "service" or caller.name != GATEWAY:
            raise web.HTTPError(403, "Only the data gateway can ask for this.")

    def get(self, run_id):
        self._check()
        run = self.store.run(run_id)
        if not run or not run["repeat_of"]:
            self.answer({"repeat": False})
            return
        kept = ("name", "asked_hash", "fingerprint", "rows", "copy", "rules", "limited")
        reads = [{name: read[name] for name in kept} for read in self.history.reads_of(run["repeat_of"])]
        self.answer({"repeat": True, "inputs": run["inputs"], "reads": reads})

    def post(self, _):
        self._check()
        body = self.get_json_body() or {}
        team = self.scheduler.settings.team(str(body.get("team")))
        copies = [str(one) for one in body.get("copies", [])][:1000]
        # Without its team in the settings, nobody can say how long a copy has to stay.
        self.answer({"not_needed": self.history.not_needed(team, copies) if team else []})


class Packages(ForGateway):
    """Which packages the package gateway has to keep a copy of."""

    def initialize(self, scheduler, history: HistoryStore, needed: Needed):
        super().initialize(scheduler, history)
        self.needed = needed

    async def get(self):
        self._check()
        self.answer(await asyncio.to_thread(self.needed.packages))


class Repeat(_History):
    """Do a run again as it was, to see whether it comes to the same result."""

    def get(self, run_id):
        _, team, _ = self.person(write=False)
        run = self.history.maker(run_id)
        if not run or run["team"] != team.key or not run["repeat_of"]:
            raise web.HTTPError(404, "No such repeated run, or it hasn't started yet.")
        found = self.history.compare(run)
        self.answer(found | {name: _maker(found[name]) for name in ("earlier", "now") if found[name]})

    def post(self, run_id):
        user, team, _ = self.person()
        earlier, inputs = self.history.maker(run_id), (self.get_json_body() or {}).get("inputs", "now")
        if not earlier or earlier["team"] != team.key:
            raise web.HTTPError(404, "There is no record of this run.")
        if earlier["kind"] != JOB:
            raise web.HTTPError(409, "Only a job's run can be repeated. Nobody can know what someone did by hand.")
        if earlier["repeat_of"]:
            raise web.HTTPError(409, "This run is a repeat itself. Repeat the first one.")
        code = self.history.code_of(run_id)
        if not code:
            raise web.HTTPError(409, "The code of this run wasn't kept. It is from before runs could be repeated.")
        if inputs not in ("now", "then"):
            raise web.HTTPError(400, "inputs is 'now' or 'then'.")
        reads = self.history.reads_of(run_id)
        if inputs == "then" and (
            lost := sorted({one["name"] for one in reads if not one["copy"] and not one["reported"]})
        ):
            raise web.HTTPError(409, f"There are no copies of what it read from {', '.join(lost)}. Use inputs='now'.")
        pack = earlier["pack"].partition(" ")[0]
        if pack not in self.scheduler.settings.organizations[team.organization].packs:
            raise web.HTTPError(409, f"This organization has no pack called {pack!r} any more.")
        kept = ("team", "file", "code_hash", "lock_hash", "due", "project", "time_zone", "release")
        about = {
            "job_name": earlier["job"],
            "code": b"-" if earlier["bundled"] else code,
            "pack": pack,
            "parameters": json.loads(earlier["parameters"]),
            "author": user,
            "asked_by": user,
            "release_id": "",
            "repeat_of": run_id,
            "inputs": inputs,
            # With a lock file, the packages come from there, and the newest image is the safest.
            "image": "" if earlier["lock_hash"] else earlier["image"],
        }
        run = self.store.add_repeat({name: earlier[name] for name in kept} | about)
        self.audit("job.repeat", user, team, earlier["job"], run=run["id"], repeats=run_id)
        self.scheduler.look_now()
        self.answer({"id": run["id"]}, 201)


def handlers(history: HistoryStore, scheduler) -> list:
    about = {"history": history, "scheduler": scheduler}
    return [
        ("/api/statsforge/history", Look, about),
        ("/api/statsforge/history/records", Records, about),
        ("/api/statsforge/history/reported", Reported, about),
        ("/api/statsforge/history/repeats/([0-9a-f]{16})", ForGateway, about),
        ("/api/statsforge/history/(copies)", ForGateway, about),
        ("/api/statsforge/history/packages", Packages, about | {"needed": Needed(history.settings, history)}),
        ("/api/statsforge/runs/([0-9a-f]{16})/repeat", Repeat, about),
    ]
