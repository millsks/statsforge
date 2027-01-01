"""Where sessions and the data gateway read and change what teams write about their data."""

from tornado import web

from .catalog import FIELDS, CatalogStore
from .git_api import GATEWAY
from .jobs_api import _Handler

LONGEST = {"description": 4000, "owner": 255, "sensitivity": 40, "library": 100, "table": 200, "column": 200}
AT_ONCE = 5_000


class Catalog(_Handler):
    def initialize(self, scheduler, catalog: CatalogStore):
        super().initialize(scheduler)
        self.catalog = catalog

    def get(self):
        """What is written about SAS files, and which words the team can use for how sensitive something is.

        For databases and object storage, only the gateway gets an answer. It knows which columns someone may see, and
        passes on nothing about the others.
        """
        library = self.get_query_argument("library", "")
        caller = self.current_user
        if getattr(caller, "kind", "") == "service" and caller.name == GATEWAY:
            team = self.scheduler.settings.team(self.get_query_argument("team"))
            found = team.libraries.get(library) if team else None
            entries = self.catalog.of(team, library) if found else []
        else:
            _, team, _, _ = self.member(write=False)
            found = team.libraries.get(library)
            if library and (not found or found["kind"] != "sas"):
                raise web.HTTPError(404, f"The team has no SAS library called {library!r}. Ask the data gateway.")
            entries = self.catalog.of(team, library) if library else []
        self.answer({"entries": entries, "sensitivity": list(self.scheduler.settings.catalog["sensitivity"])})

    def post(self):
        user, team, run, _ = self.member()
        given = (self.get_json_body() or {}).get("entries")
        if not isinstance(given, list) or not 0 < len(given) <= AT_ONCE:
            raise web.HTTPError(400, f"Send up to {AT_ONCE:,} entries at once.")
        entries = [self._entry(team, one) for one in given]
        changed = self.catalog.write(team, run["author"] if run else user.name, entries)
        if changed:
            tables = sorted({f"{one['library']}.{one['table']}" for one in entries})
            target = tables[0] if len(tables) == 1 else f"{len(tables)} tables"
            self.audit("catalog.describe", user.name, team, target, changed=changed)
        self.answer({"changed": changed})

    def _entry(self, team, one) -> dict:
        if not isinstance(one, dict) or set(one) - {"library", "table", "column", *FIELDS}:
            raise web.HTTPError(400, f"An entry has a library, a table, a column, and {', '.join(FIELDS)}.")
        for name, value in one.items():
            if not isinstance(value, str) or len(value) > LONGEST[name]:
                raise web.HTTPError(400, f"{name} is text of up to {LONGEST[name]:,} characters.")
        entry = {name: value.strip() if name in FIELDS else value for name, value in one.items()}
        if entry.get("library") not in team.libraries:
            raise web.HTTPError(404, f"The team has no library called {entry.get('library')!r}.")
        if not entry.get("table") or "/" in entry["table"]:
            raise web.HTTPError(400, "Name the table.")
        if entry.get("column") and entry.get("owner"):
            raise web.HTTPError(400, "A table has an owner, and not each of its columns.")
        words = self.scheduler.settings.catalog["sensitivity"]
        if (said := entry.get("sensitivity")) and said not in words:
            raise web.HTTPError(400, f"sensitivity is one of {', '.join(words)}.")
        return entry


def handlers(scheduler, catalog: CatalogStore) -> list:
    return [("/api/statsforge/catalog", Catalog, {"scheduler": scheduler, "catalog": catalog})]
