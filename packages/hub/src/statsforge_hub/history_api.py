"""What the data gateway and sessions tell the hub about results, and what people ask about them."""

import json
import re
from importlib import metadata

from jupyterhub.utils import isoformat
from tornado import web

from .git_api import GATEWAY
from .history import BY_HAND, JOB, READ, REPORT, SAVE, HistoryStore, by_hand_id, parse_moment, table_place
from .job_access import is_account
from .jobs import SERVER
from .jobs_api import _Handler

PROGRAM = re.compile(r"[0-9a-f]{32}|")
FINGERPRINT = re.compile(r"file:[0-9a-f]{64}")
LONGEST = 500
# Fingerprints stay in the database. Someone could try values until one matches a row that they may not see.
HIDDEN = ("id", "maker", "place", "fingerprint", "asked_hash", "team")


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
        if is_account(person) and server.startswith(SERVER):
            run = self.store.run(server.removeprefix(SERVER))
            if run is None or run["team"] != team.key:
                raise web.HTTPError(400, "There is no such run.")
            release = self.store.release(run["release_id"]) if run["release_id"] else None
            known = {name: run[name] for name in ("release", "code_hash", "lock_hash", "file", "due")}
            known |= {name: release[name] for name in ("commit", "source")} if release else {}
            return (
                about
                | empty
                | known
                | {"id": run["id"], "kind": JOB, "job": run["job_name"], "pack": self._pack(run["pack"])}
            )
        chosen = (spawner.user_options or {}).get("pack", "") if spawner else ""
        identity = by_hand_id(team.key, person, server, started, program)
        return about | empty | {"id": identity, "kind": BY_HAND, "pack": self._pack(chosen)}

    def _pack(self, name: str) -> str:
        pack = self.scheduler.settings.packs.get(name)
        return f"{name} {pack.version}" if pack else name

    def _spawner(self, person: str, server: str):
        user = self.find_user(person)
        return user.spawners[server] if user is not None and server in user.orm_spawners else None


class Records(_History):
    """From the data gateway: what it read and saved for sessions."""

    def post(self):
        caller = self.current_user
        if getattr(caller, "kind", "") != "service" or caller.name != GATEWAY:
            raise web.HTTPError(403, "Only the data gateway can add these.")
        for given in (self.get_json_body() or {}).get("events", []):
            team = self.scheduler.settings.team(given["team"])
            if team is None or given["kind"] not in (READ, SAVE) or not PROGRAM.fullmatch(given["program"]):
                raise web.HTTPError(400, "That isn't a record.")
            try:
                maker = self.maker(team, given["person"], given["server"], given["started"], given["program"])
            except web.HTTPError as error:  # a run that was deleted in the meantime
                self.log.warning("A record has no maker: %s", error.log_message)
                continue
            event = {
                "kind": given["kind"],
                "place": table_place(team, given["library"], given["table"]),
                "name": f"{given['library']}.{given['table'].lower()}",
                "asked": json.dumps(given.get("asked") or {}),
                "asked_hash": given.get("asked_hash", ""),
                "rows": given.get("rows"),
                "fingerprint": given.get("fingerprint", ""),
                "limited": given.get("limited") is True,
                "reported": False,
                "at": parse_moment(given["at"]),
            }
            self.history.add(maker, [event])
        self.answer({})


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
                    "kind": kind,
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
        found["by"] = {name: value for name, value in by.items() if name != "team"} | {"about": json.loads(by["about"])}
    if "read" in event:
        found["read"] = [_shown(one) for one in event["read"]]
    return found


def handlers(history: HistoryStore, scheduler) -> list:
    about = {"history": history, "scheduler": scheduler}
    return [
        ("/api/statsforge/history", Look, about),
        ("/api/statsforge/history/records", Records, about),
        ("/api/statsforge/history/reported", Reported, about),
    ]
