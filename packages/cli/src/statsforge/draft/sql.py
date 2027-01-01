"""Writes PROC SQL for DuckDB, in a way that gives what SAS gives.

The languages are close, but a missing value is different. In SAS it is the lowest value there is, and two missing
values are equal. In other databases nothing is equal to a missing value, or less than one.
"""

import re

from .data_step import Dataset, dataset, source
from .reading import Statement, Unsupported, Words

RESERVED = set(
    "all analyse analyze and any array as asc asymmetric both case cast check collate column constraint create default "
    "deferrable desc describe distinct do else end except false fetch for foreign from grant group having in initially "
    "intersect into lateral leading limit not null offset on only or order pivot placing primary qualify references "
    "returning select show some summarize symmetric table then to trailing true union unique unpivot using variadic "
    "when where window with".split()
)
TOTALS = {  # with one argument these go over the rows, in SAS too
    "count": "count",
    "n": "count",
    "freq": "count",
    "sum": "sum",
    "mean": "avg",
    "avg": "avg",
    "min": "min",
    "max": "max",
    "std": "stddev_samp",
    "stddev": "stddev_samp",
    "var": "var_samp",
}
SIDEWAYS = {"sum": "list_sum([{}])", "mean": "list_avg([{}])", "min": "least({})", "max": "greatest({})"}
SIMPLE = {
    "upcase": "upper",
    "lowcase": "lower",
    "strip": "trim",
    "trim": "rtrim",
    "trimn": "rtrim",
    "left": "ltrim",
    "abs": "abs",
    "exp": "exp",
    "year": "year",
    "month": "month",
    "day": "day",
    "qtr": "quarter",
}
TEXT_MAKERS = {"strip", "trim", "trimn", "cats", "catx"}
CLAUSES = ("from", "where", "group", "having", "order", "union", "except", "intersect", "outer")
JOINS = ("inner", "left", "right", "full", "cross", "join", "natural")


def literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def named(name: str) -> str:
    return f'"{name}"' if name in RESERVED else name


class Query:
    """One SELECT, with everything that belongs to it."""

    def __init__(self, words: Words, names, tables: dict, notes: list):
        self.words, self.names, self.tables, self.notes = words, names, tables, notes
        self.items: list = []  # (tree, name)
        self.grouped: list = []

    def note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    # --- The whole query ------------------------------------------------------------------

    def write(self, depth: int = 0) -> str:
        """From SELECT up to the end, with UNION and the like."""
        text = self._select(depth)
        joined = False
        while self.words.peek() in ("union", "except", "intersect", "outer"):
            joined = True
            kind = self.words.next().value.lower()
            if kind == "outer":
                self.words.need("union")
                if not self.words.take("corr", "corresponding"):
                    raise Unsupported("It uses OUTER UNION without CORR, which gives two columns the same name.")
                sign = "union all by name"
            else:
                every, by_name = bool(self.words.take("all")), bool(self.words.take("corr", "corresponding"))
                every = every or bool(self.words.take("all"))
                if by_name:
                    raise Unsupported(f"It uses {kind.upper()} with CORR, which drops columns that aren't in both.")
                sign = kind + (" all" if every else "")
                joined = not every
            more = Query(self.words, self.names, self.tables, self.notes)
            text += f"\n{' ' * depth}{sign}\n{' ' * depth}" + more._select(depth)
        if self.words.take("order"):
            self.words.need("by")
            text += f"\n{' ' * depth}order by {self._order()}"
        elif not depth and (self.distinct or (joined and sign != "union all by name")):
            text += "\norder by all nulls first"
        elif not depth and self.grouped and not joined:
            ordered = [f"{self.value(tree)} nulls first" for tree in self.grouped]
            text += f"\norder by {', '.join(ordered)}"
        return text

    distinct = False
    beside, over = False, ""  # totals beside single rows, with what each total goes over

    def _select(self, depth) -> str:
        words, pad = self.words, " " * depth
        words.need("select")
        self.distinct = bool(words.take("distinct", "unique"))
        words.take("all")
        while True:
            self.items.append(self._item())
            if not words.take(","):
                break
        if words.peek() == "into":
            raise Unsupported("It puts a result into a macro variable with INTO.")
        tables = where = having = None
        if words.take("from"):
            tables = self._from(depth)
        if words.take("where"):
            where = self._expression()
        if words.take("group"):
            words.need("by")
            while True:
                self.grouped.append(self._position(self._expression()))
                if not words.take(","):
                    break
        if words.take("having"):
            having = self._expression()
        if words.peek() and words.peek() not in (*CLAUSES, ")"):
            raise Unsupported(f"{words.token.value!r} isn't understood in this query.")
        self._check_rows(having)
        columns = [self._column(tree, name) for tree, name in self.items]
        first = f"select{' distinct' if self.distinct else ''}"
        if sum(map(len, columns)) < 90 and not any("\n" in column for column in columns):
            text = f"{first} {', '.join(columns)}"
        else:
            text = f"{first}\n{pad}    " + f",\n{pad}    ".join(columns)
        if tables:
            text += f"\n{pad}from {tables}"
        if where:
            if self._totals(where):
                raise Unsupported("It has a total in WHERE.")
            text += f"\n{pad}where {self.condition(where)}"
        if self.grouped and not self.beside:
            text += f"\n{pad}group by {', '.join(self.value(tree) for tree in self.grouped)}"
        if having and self.over:
            text += f"\n{pad}qualify {self.condition(having)}"
        elif having:
            if self.beside:
                raise Unsupported("It has GROUP BY and HAVING without totals.")
            # Without totals and groups, HAVING does what WHERE does.
            plain = not self.grouped and not any(
                self._totals(tree) for tree in [having, *(tree for tree, _ in self.items)]
            )
            text += f"\n{pad}{('and' if where else 'where') if plain else 'having'} {self.condition(having)}"
            if plain and where:
                raise Unsupported("It has WHERE and HAVING, but no totals.")
        return text

    def _expression(self):
        return self._calculated(self.words.expression())

    def _calculated(self, tree):
        """CALCULATED means what the SELECT clause says under that name, even if a table has such a column too."""
        if isinstance(tree, list):
            return [self._calculated(part) for part in tree]
        if not isinstance(tree, tuple) or not tree:
            return tree
        if tree[0] == "calc":
            for made, name in self.items:
                if name == tree[1]:
                    return made
            raise Unsupported(f"It uses CALCULATED {tree[1]}, which isn't in the SELECT clause before.")
        return tuple(self._calculated(part) if isinstance(part, (tuple, list)) else part for part in tree)

    def _position(self, tree):
        if tree[0] == "num":
            return self.items[int(tree[1]) - 1][0]
        if tree[0] == "var":  # a name that the SELECT clause gives to something
            for made, name in self.items:
                if name == tree[1] and made[0] not in ("var", "col"):
                    self.note(f"It groups by {name}. If a table has a column called {name} too, SAS takes that one.")
                    return made
        return tree

    def _item(self):
        tree, name = self._expression(), ""
        words = self.words
        if words.take("as"):
            name = words.name()
        while words.peek() in ("format", "informat", "label", "length") and words.peek(1) == "=":
            what = words.next().value.lower()
            words.next()
            first = words.next()
            if what == "length":
                self.note("LENGTH= in the query isn't in the draft. In SAS it cuts longer text.")
            while (
                what in ("format", "informat") and words.token and words.token.start == words.tokens[words.at - 1].end
            ):
                if words.peek() == ",":
                    break
                words.next()
            if what in ("format", "informat") and first.value == "$" and words.token and words.peek() != ",":
                continue
        if not name and words.token and words.token.kind == "name" and words.peek() not in (*CLAUSES, "into"):
            name = words.name()
        if not name and tree[0] in ("var", "col"):
            name = tree[-1]
        return tree, name

    def _column(self, tree, name) -> str:
        if tree[0] == "star":
            return f"{named(tree[1])}.*" if tree[1] else "*"
        text = self.value(tree)
        if not name:
            return text
        return text if tree[-1] == name and tree[0] in ("var", "col") else f"{text} as {named(name)}"

    def _order(self) -> str:
        parts = []
        while True:
            tree = self.words.expression()
            if tree[0] == "calc" or (tree[0] == "var" and tree[1] in [name for _, name in self.items]):
                text = named(tree[1])
            elif tree[0] == "num":
                text = tree[1]
            else:
                text = self.value(self._calculated(tree))
            down = self.words.take("desc", "descending")
            self.words.take("asc", "ascending")
            parts.append(f"{text} desc nulls last" if down else f"{text} nulls first")
            if not self.words.take(","):
                return ", ".join(parts)

    # --- FROM -------------------------------------------------------------------------------

    def _from(self, depth) -> str:
        words, pad = self.words, " " * depth
        text = self._table(depth)
        while True:
            if words.take(","):
                text += f", {self._table(depth)}"
                continue
            if words.peek() not in JOINS:
                return text
            kind = words.next().value.lower()
            if kind == "natural":
                raise Unsupported("It uses a NATURAL join.")
            words.take("outer")
            if kind != "join":
                words.need("join")
            text += f"\n{pad}{'join' if kind in ('inner', 'join') else kind + ' join'} {self._table(depth)}"
            if kind != "cross":
                words.need("on")
                text += f" on {self.condition(words.expression())}"

    def _table(self, depth) -> str:
        words = self.words
        if words.take("("):
            if words.peek() != "select":
                raise Unsupported("It has joins in parentheses.")
            inner = Query(words, self.names, self.tables, self.notes)
            text = f"(\n{' ' * (depth + 4)}{inner.write(depth + 4)}\n{' ' * depth})"
            words.need(")")
            alias = self._alias()
            return f"{text} as {named(alias)}" if alias else text
        if words.peek() == "connection":
            raise Unsupported("It sends SQL to a database in that database's own language.")
        found: Dataset = dataset(words)
        code = source(self.names, found)
        name = self.names.variable(found.name)
        if found.options and self.tables.get(name, code) != code:
            name = f"{name}_{len(self.tables) + 1}"
        self.tables[name] = code
        alias = self._alias()
        bare = found.name.split(".")[-1]
        return f"{named(name)} as {named(alias or bare)}" if (alias or bare) != name else named(name)

    def _alias(self) -> str:
        if self.words.take("as"):
            return self.words.name()
        stop = (*CLAUSES, *JOINS, "on", ")", ",", "")
        return "" if self.words.peek() in stop or self.words.token.kind != "name" else self.words.name()

    # --- Rows and totals --------------------------------------------------------------------

    def _totals(self, tree) -> bool:
        if isinstance(tree, list):
            return any(self._totals(part) for part in tree)
        if not isinstance(tree, tuple) or not tree or tree[0] in ("sub", "exists"):
            return False
        if tree[0] == "call" and (tree[1] in TOTALS or tree[1] in ("nmiss", "range")) and len(tree[2]) == 1:
            return True
        return any(self._totals(part) for part in tree[1:])

    def _check_rows(self, having):
        """SAS can show totals beside each single row. Other databases can't."""
        trees = [tree for tree, _ in self.items] + ([having] if having else [])
        if not any(self._totals(tree) for tree in trees):
            if self.grouped:
                self.note("It has GROUP BY without totals, and SAS only sorts the rows then.")
                self.beside = True
            return
        known = {tree[-1] for tree in self.grouped if tree[0] in ("var", "col")}

        def loose(tree) -> bool:
            if tree in self.grouped:
                return False
            if isinstance(tree, list):
                return any(loose(part) for part in tree)
            if not isinstance(tree, tuple) or not tree or tree[0] in ("sub", "exists"):
                return False
            if tree[0] in ("var", "col"):
                return tree[-1] not in known
            if tree[0] == "star":
                return True
            if self._totals(tree) and tree[0] == "call" and len(tree[2]) == 1:
                return False
            return any(loose(part) for part in tree[1:] if isinstance(part, (tuple, list)))

        if any(loose(tree) for tree in trees):
            self.note("It shows totals beside single rows. SAS repeats the total on every row, and so does this.")
            self.beside = True
            groups = ", ".join(self.value(tree) for tree in self.grouped)
            self.over = f" over ({f'partition by {groups}' if groups else ''})"

    # --- Conditions -------------------------------------------------------------------------

    def condition(self, tree, exact: bool = False) -> str:
        """``exact``: must be true or false, and never NULL. Elsewhere NULL does what false does."""
        kind = tree[0]
        if kind == "and":
            parts = [self.condition(part, exact) for part in tree[1:]]
            return " and ".join(
                f"({text})" if part[0] == "or" else text for part, text in zip(tree[1:], parts, strict=True)
            )
        if kind == "or":
            return " or ".join(self.condition(part, exact) for part in tree[1:])
        if kind == "not":
            return f"not ({self.condition(tree[1], True)})"
        if kind == "cmp":
            return self._compared(*tree[1:], exact)
        if kind == "in":
            return self._in(*tree[1:], exact)
        if kind == "between":
            left, low, high, no = tree[1:]
            both = ("and", ("cmp", ">=", left, low, False), ("cmp", "<=", left, high, False))
            return self.condition(("not", both) if no else both, exact)
        if kind == "null":
            return f"{self.inside(tree[1])} is {'not ' if tree[2] else ''}null"
        if kind in ("like", "has"):
            return self._like(*tree)
        if kind == "exists":
            return f"exists ({self._nested(tree[1])})"
        if kind == "call" and tree[1] == "missing":
            return f"{self.inside(tree[2][0])} is null"
        if kind in ("text", "star", "distinct"):
            raise Unsupported("It uses text as a condition.")
        return f"coalesce({self.value(tree)}, 0) <> 0"

    def _compared(self, sign, left, right, prefix, exact):
        if prefix:
            if sign not in ("=", "!=") or right[0] != "text":
                raise Unsupported("It compares the beginning of a text in a way that isn't converted.")
            text = f"starts_with(coalesce({self.value(left)}, ''), {self.value(right)})"
            return text if sign == "=" else f"not {text}"
        turned = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}
        if self._blank(left) or (left[0] in ("num", "text", "date", "datetime") and not self._blank(right)):
            left, right, sign = right, left, turned.get(sign, sign)
        one = self.inside(left)
        if self._blank(right):
            if self._blank(left):
                raise Unsupported("It compares two missing values.")
            if right[0] == "miss" and right[1] and not (right[1] == "z" and sign in ("<=", ">")):
                raise Unsupported("It uses a special missing value, and a database has only one kind.")
            if sign not in ("=", "<=", "!=", ">"):
                raise Unsupported("It asks for less than missing, or at least missing.")
            return f"{one} is null" if sign in ("=", "<=") else f"{one} is not null"
        two = self.inside(right)
        if sign == "!=":
            return f"{one} is distinct from {two}"
        fixed = right[0] in ("num", "text", "date", "datetime") or (right[0] == "neg" and right[1][0] == "num")
        if sign == "=":
            return f"{one} is not distinct from {two}" if exact or not fixed else f"{one} = {two}"
        if fixed:
            if sign in ("<", "<="):
                return f"({one} {sign} {two} or {one} is null)"
            return f"coalesce({one} {sign} {two}, false)" if exact else f"{one} {sign} {two}"
        low, high = (one, two) if sign in ("<", "<=") else (two, one)
        if sign in ("<=", ">="):
            text = f"({one} {sign} {two} or {low} is null)"
        else:
            text = f"({one} {sign} {two} or ({low} is null and {high} is not null))"
        return f"coalesce({text}, false)" if exact else text

    @staticmethod
    def _blank(tree) -> bool:
        return tree[0] == "miss" or (tree[0] == "text" and not tree[1].strip())

    def _in(self, left, items, no, exact):
        one = self.inside(left)
        if isinstance(items, tuple):  # a query, where a missing value matches a missing value
            inner = self._nested(items[1])
            same = f"from ({inner}) as found(one) where found.one is not distinct from {one}"
            return f"{'not ' if no else ''}exists ({same})"
        found, blank = [], False
        for item in items:
            if item[0] == "range":
                if item[1][0] != "num" or item[2][0] != "num" or float(item[2][1]) - float(item[1][1]) > 1000:
                    raise Unsupported("It has a range in IN that isn't two plain numbers.")
                found += [str(place) for place in range(int(item[1][1]), int(item[2][1]) + 1)]
            elif self._blank(item):
                blank = True
            else:
                found.append(self.value(item))
        text = f"{one} {'not ' if no else ''}in ({', '.join(found)})"
        if no:
            return f"({text} and {one} is not null)" if blank else f"({text} or {one} is null)"
        if blank:
            text = f"({text} or {one} is null)"
        return f"coalesce({text}, false)" if exact else text

    def _like(self, kind, left, text, no):
        if text[0] != "text":
            raise Unsupported("It uses LIKE or CONTAINS with something else than a plain text.")
        one = f"coalesce({self.value(left)}, '')"
        if kind == "has":
            return f"{'not ' if no else ''}contains({one}, {self.value(text)})"
        if not text[1].endswith("%"):
            self.note("LIKE counts the spaces at the end of a column in SAS, and there are none here.")
        return f"{one} {'not ' if no else ''}like {self.value(text)}"

    def _nested(self, tokens) -> str:
        words = Words(self.words.statement, tokens, sql=True)
        text = Query(words, self.names, self.tables, self.notes).write(8)
        if not words.done():
            raise Unsupported(f"{words.token.value!r} isn't understood in this query.")
        return " ".join(text.split("\n")[0].split()) if "\n" not in text else text

    # --- Values -----------------------------------------------------------------------------

    def inside(self, tree) -> str:
        """With parentheses, unless it's a single thing."""
        text = self.value(tree)
        return f"({text})" if tree[0] in ("bin", "neg", "and", "or", "not", "case", "null", "in", "between") else text

    def value(self, tree) -> str:
        kind = tree[0]
        if kind in ("cmp", "and", "or", "not", "in", "between", "null", "like", "has", "exists"):
            return f"cast({self.condition(tree, True)} as integer)"
        if kind == "num":
            return tree[1] if not tree[1].startswith(".") else "0" + tree[1]
        if kind == "text":
            if tree[2] and re_macro(tree[1]):
                raise Unsupported(f"The text {tree[1]!r} has a macro or macro variable in it that isn't known.")
            return literal(tree[1]) if tree[1].strip() else "null"
        if kind in ("date", "datetime"):
            return f"timestamp '{tree[1]}'"
        if kind == "miss":
            if tree[1]:
                raise Unsupported("It uses a special missing value, and a database has only one kind.")
            return "null"
        if kind == "var":
            return named(tree[1])
        if kind == "col":
            return f"{named(tree[1])}.{named(tree[2])}"
        if kind == "sub":
            return f"({self._nested(tree[1])})"
        if kind == "neg":
            return f"-{self.inside(tree[1])}"
        if kind == "bin":
            return self._signed(*tree[1:])
        if kind == "case":
            return self._case(*tree[1:])
        if kind == "call":
            return self._call(*tree[1:])
        raise Unsupported("Something in this query isn't converted.")

    def _case(self, what, pairs, other):
        parts = []
        for test, result in pairs:
            condition = self.condition(("cmp", "=", what, test, False) if what else test)
            parts.append(f"when {condition} then {self.value(result)}")
        if other[0] != "miss" or other[1]:
            parts.append(f"else {self.value(other)}")
        return f"case {' '.join(parts)} end"

    def _is_date(self, tree) -> bool:
        if tree[0] in ("date", "datetime"):
            return True
        if tree[0] == "bin" and tree[1] in ("+", "-"):
            days = tree[1] == "-" and tree[3][0] in ("var", "col")  # then it's the days between two dates
            return not days and self._is_date(tree[2]) != self._is_date(tree[3])
        return tree[0] == "call" and tree[1] in ("mdy", "today", "date", "intnx", "datepart")

    def _signed(self, sign, left, right):
        if sign == "**":
            return f"power({self.value(left)}, {self.value(right)})"
        if sign == "||":
            return f"concat({', '.join(self._joined(left, right))})"
        one, two = self.inside(left), self.inside(right)
        dates = self._is_date(left), self._is_date(right)
        if any(dates):
            if sign == "-" and (dates[1] or right[0] in ("var", "col")):
                return f"date_diff('day', {two}, {one})"
            if sign in "+-" and dates == (True, False):
                return f"{one} {sign} to_days(cast({two} as integer))"
            if sign == "+" and dates == (False, True):
                return f"{two} + to_days(cast({one} as integer))"
            raise Unsupported("It calculates with a date in a way that isn't clear without the data.")
        if left[0] == "bin" and (sign in "+-" or left[1] in "*/"):
            one = self.value(left)
        if right[0] == "bin" and right[1] in "*/" and sign in "+-":
            two = self.value(right)
        return f"{one} {sign} {two}"

    def _joined(self, left, right) -> list:
        parts = self._joined(*left[2:]) if left[0] == "bin" and left[1] == "||" else None
        if parts is None:
            if left[0] != "text" and not (left[0] == "call" and left[1] in TEXT_MAKERS):
                raise Unsupported("It joins text with ||, and SAS adds spaces up to the column's length first.")
            parts = [literal(left[1]) if left[0] == "text" else self.value(left)]
        elif parts and left[3][0] != "text" and not (left[3][0] == "call" and left[3][1] in TEXT_MAKERS):
            raise Unsupported("It joins text with ||, and SAS adds spaces up to the column's length first.")
        return [*parts, literal(right[1]) if right[0] == "text" else self.value(right)]

    def _call(self, name, args):
        if any(arg is None or arg[0] == "of" for arg in args):
            raise Unsupported(f"{name.upper()} with these arguments isn't converted.")
        if len(args) == 1:
            only = args[0]
            if name in TOTALS:
                if only[0] == "star" and name in ("count", "n", "freq"):
                    return f"count(*){self.over}"
                if only[0] == "distinct":
                    return f"{TOTALS[name]}(distinct {self.value(only[1])}){self.over}"
                return f"{TOTALS[name]}({self.value(only)}){self.over}"
            if name == "nmiss":
                return f"count(*) filter (where {self.inside(only)} is null){self.over}"
            if name == "range":
                return f"(max({self.value(only)}){self.over} - min({self.value(only)}){self.over})"
            if name == "missing":
                return f"cast({self.condition(('call', name, args))} as integer)"
            if name in SIMPLE:
                return f"{SIMPLE[name]}({self.value(only)})"
            if name in ("int", "floor", "ceil"):
                return f"sas_{name}({self.value(only)})"
            if name == "datepart":
                return f"date_trunc('day', {self.value(only)})"
            if name == "compress":
                return f"replace({self.value(only)}, ' ', '')"
            if name == "length":
                return f"greatest(length({self.value(only)}), 1)"
        elif name in SIDEWAYS and args:
            return SIDEWAYS[name].format(", ".join(self.value(arg) for arg in args))
        handler = getattr(self, f"_f_{name}", None)
        if not handler:
            raise Unsupported(f"The function {name.upper()} isn't converted in PROC SQL.")
        try:
            return handler(*args)
        except TypeError:
            raise Unsupported(f"{name.upper()} has {len(args)} arguments here, and that isn't converted.") from None

    def _f_coalesce(self, *args):
        return f"coalesce({', '.join(self.value(arg) for arg in args)})"

    _f_coalescec = _f_coalesce

    def _f_round(self, tree, unit=("num", "1")):
        if unit[0] != "num" or not float(unit[1]):
            raise Unsupported("ROUND to a unit that depends on the data isn't converted.")
        return f"sas_round({self.value(tree)}, {self.value(unit)})"

    def _f_substr(self, tree, start, length=None):
        if start[0] != "num" or float(start[1]) < 1 or (length and length[0] != "num"):
            raise Unsupported("SUBSTR with places that depend on the data isn't converted.")
        more = f", {length[1]}" if length else ""
        return f"nullif(rtrim(substr({self.value(tree)}, {start[1]}{more})), '')"

    def _f_index(self, tree, part):
        if part[0] != "text":
            raise Unsupported("INDEX or FIND with something else than a plain text isn't converted.")
        return f"coalesce(instr({self.value(tree)}, {literal(part[1])}), 0)"

    _f_find = _f_index

    def _f_tranwrd(self, tree, old, new):
        if old[0] != "text" or new[0] != "text" or not old[1]:
            raise Unsupported("TRANWRD with something else than plain texts isn't converted.")
        return f"replace({self.value(tree)}, {literal(old[1])}, {literal(new[1] or ' ')})"

    def _f_ifn(self, test, yes, no):
        return f"case when {self.condition(test)} then {self.value(yes)} else {self.value(no)} end"

    _f_ifc = _f_ifn

    def _f_mdy(self, month, day, year):
        if all(part[0] == "num" for part in (month, day, year)):
            return f"timestamp '{int(year[1]):04d}-{int(month[1]):02d}-{int(day[1]):02d}'"
        parts = ", ".join(f"cast({self.value(part)} as integer)" for part in (year, month, day))
        return f"cast(make_date({parts}) as timestamp)"

    def _f_today(self):
        self.note("It uses today's date, so a comparison with an older SAS result can differ.")
        return "cast(current_date as timestamp)"

    _f_date = _f_today

    def _f_intck(self, interval, start, end):
        unit = {"day": "day", "month": "month", "qtr": "quarter", "year": "year"}.get(str(interval[1]).lower())
        if interval[0] != "text" or not unit:
            raise Unsupported("INTCK with this interval isn't converted in PROC SQL.")
        return f"date_diff('{unit}', {self.value(start)}, {self.value(end)})"

    def _f_intnx(self, interval, start, count, place=("text", "beginning", False)):
        unit = {"day": "day", "month": "month", "qtr": "quarter", "year": "year"}.get(str(interval[1]).lower())
        where = str(place[1]).lower()[:1]
        if interval[0] != "text" or not unit or place[0] != "text" or where not in ("b", "e", "s"):
            raise Unsupported("INTNX with this interval or alignment isn't converted in PROC SQL.")
        months = {"month": 1, "quarter": 3, "year": 12}.get(unit)
        number = f"cast({self.value(count)} as integer)" if count[0] not in ("num", "neg") else self.value(count)
        if unit == "day":
            return f"{self.inside(start)} + to_days({number})"
        step = f"to_months({number}{f' * {months}' if months > 1 else ''})"
        if where == "s":
            return f"{self.inside(start)} + {step}"
        first = f"date_trunc('{unit}', {self.value(start)}) + {step}"
        if where == "b":
            return first
        return f"{first} + to_months({months}) - to_days(1)"


def re_macro(text: str) -> bool:
    return bool(re.search(r"[&%][A-Za-z_]", text))


def convert(statement: Statement, names, notes: list, limit: str = "") -> tuple:
    """One statement of PROC SQL. Gives (dataset or "", the query, tables for it), or None if there's nothing to do."""
    words = Words(statement, statement.tokens, sql=True)
    first = words.peek()
    made = ""
    if first == "create":
        words.next()
        if not words.take("table"):
            if words.peek() == "view":
                words.next()
                notes.append("It is a view in SAS, which is worked out again each time. Here it is a table.")
            else:
                raise Unsupported(f"CREATE {words.peek().upper()} isn't converted.")
        found = dataset(words)
        made = found.name
        if set(found.options) or words.peek() != "as":
            raise Unsupported("It makes an empty table, or one with options that aren't converted.")
        words.next()
    elif first != "select":
        raise Unsupported(f"The SQL statement {first.upper() or '?'} isn't converted.")
    tables: dict = {}
    query = Query(words, names, tables, notes)
    text = query.write()
    if not words.done():
        raise Unsupported(f"{words.token.value!r} isn't understood in this query.")
    if made and any(not name and tree[0] != "star" for tree, name in query.items):
        raise Unsupported("A column has no name. SAS makes one up, such as _TEMA001.")
    if limit:
        text += f"\nlimit {limit}"
    return made, text, tables
