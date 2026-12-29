"""Data rules: which rows and columns of a table a person can see.

A limited table is replaced by a query that holds only what the person may see. Filters, sorting and totals run on
that query, so none of them can touch a hidden value. A rule applies unless a claim lifts it, so a missing claim
never shows more.
"""

import logging
from dataclasses import dataclass, field

from psycopg import sql

log = logging.getLogger("statsforge.gateway")

WHOLE = {"int2", "int4", "int8"}
FLOATS = {"float4", "float8"}
TEXT = {"text", "varchar", "bpchar"}
STARS = "'****'"


class RequestError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class View:
    """What one person can see of one table."""

    source: sql.Composable  # goes after FROM
    columns: list[tuple[str, str, str | None]]  # name, type and label
    values: list = field(default_factory=list)  # parameters that belong to the source
    rules: tuple[str, ...] = ()
    limits: tuple[str, ...] = ()  # any of rows, columns and values

    @property
    def types(self) -> dict[str, str]:
        return {name: kind for name, kind, _ in self.columns}


def quoted(*parts) -> sql.SQL:
    """A quoted name. psycopg reads % as the start of a parameter, so it has to be doubled."""
    return sql.SQL(sql.Identifier(*parts).as_string().replace("%", "%%"))


def view(rules, caller, schema: str, table: str, columns: list) -> View:
    """Apply every rule that covers this table and that none of the caller's claims lifts."""
    hidden, masks, conditions, values, applied = set(), {}, [], [], []
    types = {name: kind for name, kind, _ in columns}
    for rule in rules:
        if rule.schema != schema or not rule.covers(table) or caller.claims.intersection(rule.unless):
            continue

        def find(wanted, rule=rule):
            found = [name for name in types if name.lower() == wanted.lower()]
            if not found and not rule.everywhere:
                # The table has changed since the rule was written. Guessing could show what it should hide.
                log.error("Data rule %r names the column %r, but %s.%s has none", rule.name, wanted, schema, table)
                raise RequestError(403, "A data rule for this table is out of date. Ask an administrator to fix it.")
            return found

        used = False
        for name in (name for wanted in rule.hide for name in find(wanted)):
            hidden.add(name)
            used = True
        for wanted, kind in rule.mask.items():
            for name in find(wanted):
                masks[name] = "all" if "all" in (kind, masks.get(name)) else kind
                used = True
        for name in find(rule.rows_by) if rule.rows_by else ():
            used = True
            allowed = sorted({value for claim in caller.claims for value in rule.rows.get(claim, ())})
            if allowed:
                conditions.append(sql.SQL("{} = ANY(%s)").format(quoted(name)))
                values.append(allowed)
            else:
                conditions.append(sql.SQL("false"))
        if used:
            applied.append(rule.name)

    whole = quoted(schema, table)
    if not applied:
        return View(whole, columns)
    seen = [(name, "text" if name in masks else kind, label) for name, kind, label in columns if name not in hidden]
    if not seen:
        raise RequestError(403, "You can't see any columns of this table.")
    selected = [
        sql.SQL("{} AS {}").format(_masked(name, types[name], masks[name]), quoted(name))
        if name in masks
        else quoted(name)
        for name, _, _ in seen
    ]
    query = sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(selected), whole)
    if conditions:
        # OFFSET 0 makes PostgreSQL apply this filter before the person's own. Otherwise theirs could run on
        # hidden rows first, and an error or a slow answer would say something about them.
        query += sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions) + sql.SQL(" OFFSET 0")
    kinds = {"rows": conditions, "columns": hidden, "values": set(masks) - hidden}
    limits = [name for name, found in kinds.items() if found]
    return View(sql.SQL("({}) AS visible").format(query), seen, values, tuple(applied), tuple(limits))


def _masked(name, kind, mask):
    """Stars instead of the value. ``last4`` keeps the end of values that are long enough. Missing stays missing."""
    column = quoted(name)
    text = None
    if mask == "last4" and kind in TEXT:
        text = sql.SQL("rtrim({}::text)").format(column)
    elif mask == "last4" and kind in WHOLE:
        text = sql.SQL("{}::text").format(column)
    elif mask == "last4" and kind == "numeric":
        text = sql.SQL("trim_scale({})::text").format(column)
    elif mask == "last4" and kind in FLOATS:
        # Numbers from SAS are floating point. As text a long one could end in e+15, so make it a whole number first.
        text = sql.SQL(
            "CASE WHEN abs({0}) <= 9007199254740992 AND {0} = trunc({0}) THEN {0}::int8::text ELSE '' END"
        ).format(column)
    if text is None:
        return sql.SQL(f"CASE WHEN {{}} IS NOT NULL THEN {STARS} END").format(column)
    return sql.SQL(
        f"CASE WHEN {{0}} IS NULL THEN NULL WHEN length({{1}}) >= 8 THEN {STARS} || right({{1}}, 4) ELSE {STARS} END"
    ).format(column, text)
