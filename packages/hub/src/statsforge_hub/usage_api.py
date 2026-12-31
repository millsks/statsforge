"""Where sessions and the data gateway say what a team uses."""

from tornado import web

from .git_api import GATEWAY
from .jobs_api import _Handler
from .usage import Usage

MOST = 1 << 60  # bytes, to keep nonsense out of the database


def _bytes(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < MOST:
        raise web.HTTPError(400, "That isn't a size in bytes.")
    return value


class Reported(_Handler):
    """From a session. Someone could make theirs say something else, so nothing depends on these numbers."""

    def initialize(self, scheduler, usage: Usage):
        super().initialize(scheduler)
        self.usage = usage

    def post(self):
        _, _, key = self.session()
        team, body = self.scheduler.settings.team(key), self.get_json_body() or {}
        if team is None:
            raise web.HTTPError(400, "There is no such team.")
        folder = None if body.get("folder") is None else _bytes(body["folder"])
        self.answer({"measure": self.usage.reported(team, _bytes(body.get("memory")), folder)})


class Tables(Reported):
    def post(self):
        caller = self.current_user
        if getattr(caller, "kind", "") != "service" or caller.name != GATEWAY:
            raise web.HTTPError(403, "Only the data gateway can say this.")
        sizes = (self.get_json_body() or {}).get("schemas", {})
        self.usage.tables({str(schema): _bytes(size) for schema, size in sizes.items()})
        self.answer({})


def handlers(scheduler, usage: Usage) -> list:
    about = {"scheduler": scheduler, "usage": usage}
    return [("/api/statsforge/usage", Reported, about), ("/api/statsforge/usage/tables", Tables, about)]
