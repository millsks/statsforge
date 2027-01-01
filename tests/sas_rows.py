"""A DATA step the way SAS does it: one row at a time.

Drafts do each statement for all rows at once. This is the slow and plain way, written apart from it, so that tests can
see whether both give the same. A missing value is None, and lower than everything.
"""

import math
from datetime import datetime, timedelta

from statsforge.draft.data_step import Body, If, Loop, Plain, _numbered, column_list, dataset, datasets
from statsforge.draft.reading import Words, statements


class Gone(Exception):
    pass


def low(value):
    return (0, 0) if value is None else (1, value)


class Step:
    def __init__(self, code: str, tables: dict):
        found = [one for one in statements(code) if one.first not in ("run", "format")]
        words = Words(found[0], found[0].tokens[1:])
        self.outputs = datasets(words)
        self.by, self.kept, self.dropped, self.retained, self.arrays, self.lengths = [], None, [], {}, {}, {}
        self.renamed, self.test = {}, None
        rest = []
        self.sums = set()
        for one in found[1:]:
            words = Words(one, one.tokens[1:])
            if one.first in ("set", "merge"):
                self.kind, self.sources = one.first, datasets(words)
                self.end = words.tokens[-1].value.lower() if not words.done() else ""
            elif one.first == "by":
                self.by = column_list(one.raw(one.tokens[1:]))
            elif one.first == "keep":
                self.kept = self._names(one)
            elif one.first == "drop":
                self.dropped = self._names(one)
            elif one.first == "where":
                self.test = words.expression()
            elif one.first == "rename":
                while not words.done():
                    old = words.name()
                    words.need("=")
                    self.renamed[old] = words.name()
            elif one.first == "retain":
                waiting = []
                while not words.done():
                    if words.token.kind == "name":
                        name = words.name()
                        if words.take("-"):
                            waiting += _numbered(name, words.name())
                        else:
                            waiting.append(name)
                    else:
                        value = self.value(words._unary())
                        self.retained |= dict.fromkeys(waiting, value)
                        waiting = []
                self.retained |= dict.fromkeys(waiting)
            elif one.first == "array":
                name = words.name()
                while words.next().value not in ("}", ")", "]"):
                    pass
                names = []
                while not words.done():
                    first = words.name()
                    names += _numbered(first, words.name()) if words.take("-") else [first]
                size = int(float(one.tokens[3].value)) if one.tokens[3].kind == "number" else 0
                self.arrays[name] = names or [f"{name}{place}" for place in range(1, size + 1)]
            elif one.first == "length":
                parts = one.raw(one.tokens[1:]).replace("$", " $ ").split()
                self.lengths |= {name.lower(): int(parts[-1]) for name in parts[:-2]}
            else:
                rest.append(one)
        self.tree = Body(rest).all()
        self.tables, self.lags, self.row = tables, {}, {}
        self.results = {one.name: [] for one in self.outputs}
        self.explicit = "output" in code.lower()

    def _names(self, one):
        found = []
        for name in column_list(one.raw(one.tokens[1:])):
            found += _numbered(*name.split("-")) if "-" in name else [name]
        return found

    # --- Reading ---

    def rows(self, item):
        """The rows of a table with its options."""
        found = [dict(row) for row in self.tables[item.name]]
        for row in found:
            for name in list(row):
                if name in item.options.get("drop", ()) or name not in item.options.get("keep", row):
                    del row[name]
        names = item.options.get("rename", {})
        found = [{names.get(name, name): value for name, value in row.items()} for row in found]
        kept = []
        for row in found:
            self.row = row
            if "where" not in item.options or self.yes(item.options["where"]):
                kept.append(row)
        return kept

    def read(self):
        """Each time round: what to put in the row, and which columns to clear first."""
        tables = [self.rows(item) for item in self.sources]
        flags = [item.options.get("in") for item in self.sources]
        columns = [sorted({name for row in table for name in row}) for table in tables]
        every = {name for names in columns for name in names}
        if self.kind == "set":
            found = [(number, row) for number, table in enumerate(tables) for row in table]
            if self.by:
                found.sort(key=lambda each: [low(each[1].get(name)) for name in self.by])
            for number, row in found:
                yield dict.fromkeys(every) | row | {flag: int(number == at) for at, flag in enumerate(flags) if flag}
            return
        keys = sorted(
            {tuple(row[name] for name in self.by) for table in tables for row in table}, key=lambda k: [*map(low, k)]
        )
        for key in keys:
            groups = [[row for row in table if tuple(row[name] for name in self.by) == key] for table in tables]
            for turn in range(max(map(len, groups))):
                row = dict.fromkeys(every) | dict(zip(self.by, key, strict=True)) if not turn else {}
                for group, flag in zip(groups, flags, strict=True):
                    row |= group[turn] if turn < len(group) else {}
                    row |= {flag: int(bool(group))} if flag else {}
                yield row

    def run(self) -> dict:
        found = list(self.read())
        if self.test:
            kept = []
            for row in found:
                self.row = row
                if self.yes(self.test):
                    kept.append(row)
            found = kept
        kept = dict(self.retained)
        self._sums(self.tree)
        self._first_values(self.tree)
        kept |= {name: 0 for name in self.sums if name not in kept}
        keys = []
        last: dict = {}
        for row in found:  # what MERGE reads stays there until it is read again
            last |= row
            keys.append([last.get(name) for name in self.by])
        state: dict = dict(kept)
        for number, row in enumerate(found):
            read = {name for one in found for name in one}
            state = {name: value for name, value in state.items() if name in kept or name in read}
            self.row = state
            state |= row
            state["_n_"] = number + 1
            if self.kind == "set" and self.end:
                state[self.end] = int(number == len(found) - 1)
            for place, name in enumerate(self.by):
                here = keys[number][: place + 1]
                state[f"first.{name}"] = int(not number or keys[number - 1][: place + 1] != here)
                state[f"last.{name}"] = int(number == len(found) - 1 or keys[number + 1][: place + 1] != here)
            try:
                self.do(self.tree)
                if not self.explicit:
                    self.send([one.name for one in self.outputs])
            except Gone:
                pass
        return self.results

    def _first_values(self, tree):
        """SAS decides the length of a text from the first statement in the program, before it reads any data."""
        for item in tree:
            if isinstance(item, list):
                self._first_values(item)
            elif isinstance(item, If):
                for _, body in item.branches:
                    self._first_values(body)
            elif isinstance(item, Loop):
                self._first_values(item.body)
            elif item.kind == "assign" and item.words.tokens[1].value == "=":
                value = item.words.tokens[2]
                alone = len(item.words.tokens) == 3 and value.kind == "text"
                self.lengths.setdefault(item.words.tokens[0].value.lower(), max(1, len(value.value)) if alone else None)

    def _sums(self, tree):
        for item in tree:
            if isinstance(item, list):
                self._sums(item)
            elif isinstance(item, If):
                for _, body in item.branches:
                    self._sums(body)
            elif isinstance(item, Loop):
                self._sums(item.body)
            elif item.kind == "sum":
                name = item.words.tokens[0].value.lower()
                self.sums |= set(self.arrays.get(name, [name]))

    def send(self, names):
        hidden = {item.options.get("in") for item in self.sources} | {self.end, "_n_"}
        for one in self.outputs:
            if one.name not in names:
                continue
            row = {name: value for name, value in self.row.items() if name not in hidden and "." not in name}
            row = {name: value for name, value in row.items() if name not in self.dropped}
            if self.kept:
                row = {name: value for name, value in row.items() if name in self.kept}
            row = {self.renamed.get(name, name): value for name, value in row.items()}
            keep = [
                part
                for name in one.options.get("keep", ())
                for part in (_numbered(*name.split("-")) if "-" in name else [name])
            ]
            row = {name: value for name, value in row.items() if not keep or name in keep}
            self.results[one.name].append({k: v for k, v in row.items() if k not in one.options.get("drop", ())})

    # --- Statements ---

    def do(self, tree):
        for item in tree:
            if isinstance(item, list):
                self.do(item)
            elif isinstance(item, If):
                for condition, body in item.branches:
                    if condition is None or self.yes(condition):
                        self.do(body)
                        break
            elif isinstance(item, Loop):
                value, stop, step = (self.value(part) for part in (item.start, item.stop, item.step))
                while value <= stop if step > 0 else value >= stop:
                    self.row[item.name] = value
                    self.do(item.body)
                    value += step
                self.row[item.name] = value
            else:
                self.plain(item)

    def plain(self, item: Plain):
        if item.kind == "keep_if":
            if not self.yes(item.words):
                raise Gone
            return
        if item.kind == "delete":
            raise Gone
        words = item.words
        words.at, self.here = 0, item.words.tokens[0].start
        if item.kind == "output":
            words.next()
            names = []
            while not words.done():
                names.append(dataset(words).name)
            self.send(names or [one.name for one in self.outputs])
            return
        assert item.kind in ("assign", "sum"), item
        name = words.name()
        if opener := words.take("{", "[", "("):
            index = self.value(words.expression())
            words.need({"{": "}", "[": "]", "(": ")"}[opener])
            if index is None or not 1 <= index <= len(self.arrays[name]):
                raise Gone  # SAS stops here. The data in the tests doesn't do this.
            name = self.arrays[name][int(index) - 1]
        words.next()
        value = self.value(words.expression())
        if item.kind == "sum":
            value = (self.row[name] or 0) + (value or 0) if value is not None else self.row[name]
        if isinstance(value, str):
            value = value[: self.lengths.get(name)].rstrip(" ") or None
        self.row[name] = value

    # --- Expressions ---

    here = 0  # the line of the statement, because each LAG has its own memory

    def yes(self, tree) -> bool:
        return self.value(tree) not in (None, 0)

    def value(self, tree):
        return getattr(self, "_" + tree[0])(*tree[1:])

    def _num(self, text):
        return float(text)

    def _text(self, text, double=False):
        return text or None

    def _date(self, text):
        return datetime.fromisoformat(text)

    def _miss(self, letter):
        return None

    def _var(self, name):
        return self.row.get(name)

    def _edge(self, which, name):
        return self.row[f"{which}.{name}"]

    def _elem(self, name, index):
        return self.row.get(self.arrays[name][int(self.value(index)) - 1])

    def _neg(self, tree):
        value = self.value(tree)
        return None if value is None else -value

    def _bin(self, sign, left, right):
        one, two = self.value(left), self.value(right)
        if sign == "||":
            return (one or "") + (two or "") or None
        if one is None or two is None or (sign == "/" and two == 0):
            return None
        if sign == "-" and isinstance(two, datetime):
            return float((one - two).days)
        if isinstance(one, datetime):
            two = timedelta(days=two)
        return {
            "+": lambda: one + two,
            "-": lambda: one - two,
            "*": lambda: one * two,
            "/": lambda: one / two,
            "**": lambda: one**two,
        }[sign]()

    def _cmp(self, sign, left, right, prefix):
        one, two = self.value(left), self.value(right)
        if prefix:
            one = (one or "")[: len(two)]
        one, two = low(one), low(two)
        return int(
            {"=": one == two, "!=": one != two, "<": one < two, "<=": one <= two, ">": one > two, ">=": one >= two}[
                sign
            ]
        )

    def _and(self, one, two):
        return int(self.yes(one) and self.yes(two))

    def _or(self, one, two):
        return int(self.yes(one) or self.yes(two))

    def _not(self, one):
        return int(not self.yes(one))

    def _in(self, left, items, no):
        value, found = self.value(left), False
        for item in items:
            if item[0] == "range":
                found |= value in range(int(item[1][1]), int(item[2][1]) + 1)
            else:
                found |= low(value) == low(self.value(item))
        return int(found != no)

    def _call(self, name, args):
        if name in self.arrays:
            return self._elem(name, args[0])
        if name == "dim":
            return len(self.arrays[args[0][1]])
        if name.startswith(("lag", "dif")):
            size = int(name[3:] or 1)
            queue = self.lags.setdefault((self.here, name, repr(args)), [None] * size)
            now = self.value(args[0])
            queue.append(now)
            before = queue.pop(0)
            if name.startswith("lag"):
                return before
            return None if now is None or before is None else now - before
        values = []
        for arg in args:
            if arg[0] == "of":
                inside = arg[1].split("{")[0].strip()
                if "-" in arg[1]:
                    names = _numbered(*(part.strip() for part in arg[1].split("-")))
                else:
                    names = self.arrays.get(inside) or arg[1].split()
                values += [self.row.get(one) for one in names]
            else:
                values.append(self.value(arg))
        there = [value for value in values if value is not None]
        first = values[0] if values else None
        match name:
            case "sum" | "max" | "min":
                return {"sum": sum, "max": max, "min": min}[name](there) if there else None
            case "mean":
                return sum(there) / len(there) if there else None
            case "n" | "nmiss":
                return len(there) if name == "n" else len(values) - len(there)
            case "missing":
                return int(first is None)
            case "intck" | "intnx":
                assert first == "month"
                if values[1] is None or values[2] is None:
                    return None
                if name == "intck":
                    return (values[2].year - values[1].year) * 12 + values[2].month - values[1].month
                months = values[1].year * 12 + values[1].month - 1 + int(values[2])
                start = datetime(months // 12, months % 12 + 1, 1)
                end = datetime((months + 1) // 12, (months + 1) % 12 + 1, 1) - timedelta(days=1)
                place = values[3] if len(values) > 3 else "begin"
                same = start + timedelta(days=min(values[1].day, end.day) - 1)
                return {"begin": start, "end": end, "same": same}[place]
            case "coalesce" | "coalescec":
                return there[0] if there else None
            case "ifn" | "ifc":
                return values[1] if first not in (None, 0) else values[2]
            case "catx":
                return first.join(_shown(value) for value in values[1:] if value is not None) or None
            case "cats":
                return "".join(_shown(value) for value in there) or None
            case "length":
                return len(first) if first else 1
            case "index":
                return (first or "").find(values[1]) + 1
        if first is None:
            return None
        match name:
            case "upcase" | "lowcase" | "strip" | "trim":
                return {"upcase": str.upper, "lowcase": str.lower, "strip": str.strip, "trim": str.rstrip}[name](first)
            case "abs":
                return abs(first)
            case "int" | "floor" | "ceil":
                return float({"int": math.trunc, "floor": math.floor, "ceil": math.ceil}[name](first))
            case "sqrt" | "log":
                return {"sqrt": math.sqrt, "log": math.log}[name](first) if first > 0 else None
            case "round":
                unit = values[1] if len(values) > 1 else 1
                return math.copysign(math.floor(abs(first) / unit + 0.5 + 1e-9), first) * unit
            case "mod":
                return math.fmod(first, values[1])
            case "year" | "month" | "day":
                return getattr(first, name)
            case "qtr":
                return (first.month + 2) // 3
            case "substr":
                start = int(values[1]) - 1
                return first[start : start + int(values[2]) if len(values) > 2 else None].rstrip() or None
            case "scan":
                words = [word for word in first.replace("-", " ").replace(",", " ").split() if word]
                return words[int(values[1]) - 1] if len(words) >= values[1] else None
            case "compress":
                return first.replace(" ", "") or None
            case "tranwrd":
                return first.replace(values[1], values[2])
            case "put":
                return _shown(first)
        raise AssertionError(name)

    def _format(self, name):
        return name


def _shown(value) -> str:
    return value.strip() if isinstance(value, str) else f"{value:g}"


def run(code: str, tables: dict) -> dict:
    return Step(code, tables).run()
