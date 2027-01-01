"""Writes a DATA step as pandas code for whole tables.

SAS goes through the statements once for every row. If rows don't depend on each other, doing each statement for all
rows gives the same, with a mask for the ones in an IF. What does depend on other rows (RETAIN, sums, LAG, FIRST.) is
converted only where a helper does exactly that.
"""

import builtins
import keyword
import re
from dataclasses import dataclass, field

from .pandas_code import DATES, Code, Writer, quoted
from .reading import Statement, Unsupported, Words, plain_name

MOST_TURNS = 40  # of a DO loop, because each one becomes code
OURS = {"t", "x", "row", "edge", "model", "pd", "np", "ds", "fm", "sas", "proc", "lib"}  # names that drafts use
LABEL = {"label", "format", "informat", "attrib", "length"}
REFUSED = {
    "set": "It reads tables in several places.",
    "merge": "It reads tables in several places.",
    "infile": "It reads a raw text file.",
    "input": "It reads a raw text file, or data that is in the program.",
    "datalines": "It has its data in the program.",
    "cards": "It has its data in the program.",
    "lines": "It has its data in the program.",
    "file": "It writes a text file row by row.",
    "update": "It uses UPDATE.",
    "modify": "It changes a table in place with MODIFY.",
    "declare": "It uses a hash object.",
    "dcl": "It uses a hash object.",
    "goto": "It jumps with GOTO or LINK.",
    "go": "It jumps with GOTO or LINK.",
    "link": "It jumps with GOTO or LINK.",
    "return": "It uses RETURN.",
    "stop": "It uses STOP.",
    "abort": "It uses ABORT.",
    "call": "It uses a CALL routine.",
    "leave": "It uses LEAVE or CONTINUE.",
    "continue": "It uses LEAVE or CONTINUE.",
    "put": "It writes text with PUT.",
    "error": "It writes to the log with ERROR.",
    "list": "It writes to the log with LIST.",
    "window": "It opens a window.",
    "rename": None,
}


@dataclass
class Dataset:
    """A name with its options, such as ``work.a(where=(x > 1) rename=(b=c))``."""

    name: str
    options: dict = field(default_factory=dict)


def datasets(words: Words) -> list:
    """Every dataset up to the end, or to the first ``/`` or ``name=``."""
    found = []
    while words.token and words.peek() != "/" and not (words.peek(1) == "=" and words.token.kind == "name"):
        found.append(dataset(words))
    return found


def dataset(words: Words) -> Dataset:
    if words.token and words.token.kind == "text":
        raise Unsupported("It names a dataset by its file.")
    name = words.next().value
    if words.peek() == "." and words.token.start == words.tokens[words.at - 1].end:
        words.next()
        name += "." + words.next().value
    name = name.lower()
    if "&" in name:
        plain_name(name)
    if not re.fullmatch(r"[a-z_]\w*(?:\.[a-z_]\w*)?", name):
        raise Unsupported(f"{name!r} isn't the name of a dataset.")
    if name.startswith("_") and name not in ("_null_", "_last_"):
        raise Unsupported(f"It uses {name.upper()}.")
    found = Dataset(name)
    if words.peek() == "(":
        words.next()
        found.options = _options(words)
    return found


def _options(words: Words) -> dict:
    options = {}
    while not words.take(")"):
        name = words.name()
        if name in ("compress", "label", "reuse", "sortedby", "index", "replace", "type", "bufsize"):
            _skip_value(words)
            continue
        words.need("=")
        if name in ("keep", "drop"):
            options[name] = _until(words, name)
        elif name == "rename":
            words.need("(")
            pairs = {}
            while not words.take(")"):
                old = words.name()
                words.need("=")
                pairs[old] = words.name()
            options[name] = pairs
        elif name == "where":
            words.need("(")
            options[name] = words.expression()
            words.need(")")
        elif name == "in":
            options[name] = words.name()
        elif name in ("obs", "firstobs"):
            token = words.next()
            if token.kind != "number":
                raise Unsupported(f"{name.upper()}= isn't a plain number.")
            options[name] = int(token.value)
        else:
            raise Unsupported(f"The dataset option {name.upper()}= isn't converted.")
    return options


def _skip_value(words: Words):
    if words.take("="):
        if words.take("("):
            depth = 1
            while depth:
                word = words.next().value
                depth += (word == "(") - (word == ")")
        else:
            words.next()


def _until(words: Words, what: str) -> list:
    """A list of columns in an option, up to the next option or the closing parenthesis."""
    begin = words.at
    while words.peek() != ")" and not (words.peek(1) == "=" and words.token.kind == "name"):
        words.next()
    return column_list(words.statement.raw(words.tokens[begin : words.at]))


def column_list(text: str) -> list:
    names = re.sub(r"\s*(--?)\s*", r"\1", text.lower()).split()
    for name in names:
        plain_name(name)
        if not re.fullmatch(r"\w+(?:--?\w+)?:?", name):
            raise Unsupported(f"The list of columns has {name!r}, which isn't understood.")
    return names


def source(names, item: Dataset, formats=None) -> str:
    """The code for a dataset with its options."""
    code, options = names.read(item.name), item.options
    # SAS renames after KEEP and DROP, and WHERE sees the new names.
    if {"keep", "drop", "rename"} & set(options):
        parts = [f"{key}={names_list(options[key])}" for key in ("keep", "drop") if key in options]
        parts += [f"rename={_pairs(options['rename'])}"] if "rename" in options else []
        code = f"sas.table({code}, {', '.join(parts)})"
    if "firstobs" in options or "obs" in options:
        if "where" in options:
            raise Unsupported("It uses OBS= together with WHERE=.")
        begin, last = options.get("firstobs", 1) - 1, options.get("obs", "")
        code = f"{code}.iloc[{begin or ''}:{last}].reset_index(drop=True)"
    if "where" in options:
        code = where(code, options["where"], formats)
    return code


def where(code: str, tree, formats=None) -> str:
    """Only the rows for which this is true."""
    writer = Writer(table="x", formats=formats)
    test = writer.condition(tree).text
    return f"sas.where({code}, lambda x: {test}{writer.expected()})"


# --- Statements inside the step, as a tree -------------------------------------------------


@dataclass
class If:
    line: int
    branches: list  # of (condition or None, [statements])


@dataclass
class Loop:
    line: int
    name: str
    start: tuple
    stop: tuple
    step: tuple
    body: list


@dataclass
class Plain:
    line: int
    kind: str  # assign, sum, output, delete, keep_if, other
    words: Words


class Body:
    """Puts DO, END, THEN, ELSE and SELECT where they belong."""

    def __init__(self, found: list):
        self.found, self.at = found, 0

    def all(self) -> list:
        made = []
        while self.at < len(self.found):
            made.append(self.one())
        return [item for item in made if item]

    def one(self, tokens=None, statement=None):
        if tokens is None:
            statement = self.found[self.at]
            tokens = statement.tokens
            self.at += 1
        if not tokens:
            return None
        words = Words(statement, tokens)
        first, second = words.peek(), words.peek(1)
        if first == "if" and second not in ("=", "+"):
            return self._if(words, statement)
        if first == "do" and second not in ("=", "+"):
            return self._do(words, statement)
        if first == "select" and (second == "(" or len(tokens) == 1):
            return self._select(words, statement)
        if first in ("else", "when", "otherwise", "end") and second not in ("=", "+"):
            raise Unsupported(f"{first.upper()} on line {statement.line} doesn't belong to anything.")
        return Plain(statement.line, *self._kind(words))

    def _kind(self, words):
        first, second = words.peek(), words.peek(1)
        place, depth = 1, 0
        if second in ("{", "[", "(") and words.token.kind == "name":  # an array's element
            while place < len(words.tokens):
                word = words.tokens[place].value
                depth += (word in "{[(") - (word in "}])")
                place += 1
                if not depth:
                    break
        after = words.peek(place)
        if after == "=" and words.token.kind == "name":
            return "assign", words
        if after == "+" and words.token.kind == "name":
            return "sum", words
        if first in ("output", "delete"):
            return first, words
        return "other", words

    def _block(self) -> list:
        """Up to END."""
        made = []
        while self.at < len(self.found):
            if self.found[self.at].first == "end" and len(self.found[self.at].tokens) == 1:
                self.at += 1
                return [item for item in made if item]
            made.append(self.one())
        raise Unsupported("A DO or SELECT has no END.")

    def _if(self, words, statement):
        words.next()
        condition = words.expression()
        if words.done():
            return Plain(statement.line, "keep_if", condition)
        words.need("then")
        branches = [(condition, self._branch(words, statement))]
        while self.at < len(self.found) and self.found[self.at].first == "else":
            other = self.found[self.at]
            self.at += 1
            words = Words(other, other.tokens)
            words.next()
            if words.peek() == "if":
                words.next()
                condition = words.expression()
                words.need("then")
                branches.append((condition, self._branch(words, other)))
                continue
            branches.append((None, self._branch(words, other)))
            break
        return If(statement.line, branches)

    def _branch(self, words, statement) -> list:
        rest = words.tokens[words.at :]
        made = self.one(rest, statement) if rest else None
        if isinstance(made, list):
            return made
        return [made] if made else []

    def _do(self, words, statement):
        words.next()
        if words.done():
            return self._block()
        if words.peek() in ("while", "until", "over"):
            raise Unsupported(f"It uses DO {words.peek().upper()}.")
        name = words.name()
        words.need("=")
        start = words.expression()
        if not words.take("to"):
            raise Unsupported("It uses a DO loop over a list of values.")
        stop, step = words.expression(), ("num", "1")
        if words.take("by"):
            step = words.expression()
        if not words.done():
            raise Unsupported("It uses a DO loop with a condition or several parts.")
        return Loop(statement.line, name, start, stop, step, self._block())

    def _select(self, words, statement):
        words.next()
        what = None
        if words.take("("):
            what = words.expression()
            words.need(")")
        branches = []
        while self.at < len(self.found):
            one = self.found[self.at]
            self.at += 1
            words = Words(one, one.tokens)
            first = words.peek()
            if first == "end":
                if branches and branches[-1][0] is not None:
                    raise Unsupported("A SELECT has no OTHERWISE, so SAS stops at a row that fits none.")
                return If(statement.line, branches)
            words.next()
            if first == "otherwise":
                branches.append((None, self._branch(words, one)))
                continue
            if first != "when":
                raise Unsupported("There is something else than WHEN in a SELECT.")
            words.need("(")
            tests = []
            while not words.take(")"):
                value = words.expression()
                tests.append(value if what is None else ("cmp", "=", what, value, False))
                words.take(",")
            condition = tests[0]
            for test in tests[1:]:
                condition = ("or", condition, test)
            branches.append((condition, self._branch(words, one)))
        raise Unsupported("A SELECT has no END.")


# --- The step ---------------------------------------------------------------------------------


class DataStep:
    def __init__(self, names, formats=None):
        """``names`` turns a dataset's name into a Python variable, and remembers which ones are read."""
        self.names, self.code = names, []
        self.writer = Writer(formats=formats)
        self.outputs, self.keep, self.drop, self.rename = [], None, [], {}
        self.lengths, self.retained, self.by, self.notsorted = {}, {}, [], False
        self.known = self.writer.made
        self.count = 0
        self.sent: dict = {}  # dataset -> how often OUTPUT names it
        self.loop_names: set = set()
        self.drop_flags, self.ends, self.deleted = [], [], []
        self.merged: list = []  # the code of each table in a MERGE
        self.touched: set = set()  # columns that a MERGE may have to carry on to the next row
        self.short: dict = {}  # columns that are cut, and to how many letters
        self.free: set = set()  # text columns whose length isn't known
        self.first_length: set = set()  # columns with a LENGTH before SAS sees the table
        self.guessed: set = set()  # columns whose length comes from their first value
        self.plans, self.last = {}, {}
        self.picked = None  # an array's place that depends on the data, and the number it is now

    def add(self, line: str):
        self.code.append(line)

    def convert(self, statements: list) -> list:
        first, *rest = statements
        words = Words(first, first.tokens)
        words.next()
        self.outputs = datasets(words)
        if not words.done():
            raise Unsupported("The DATA statement has options that aren't converted, such as a view or a password.")
        if any(one.name == "_null_" for one in self.outputs):
            raise Unsupported("It makes no table. Steps like this write text, or set macro variables.")
        if not self.outputs:
            raise Unsupported("The DATA statement names no dataset.")
        sources, others = [], []
        for one in rest:
            if one.first in ("set", "merge") and Words(one, one.tokens).peek(1) != "=":
                sources.append(one)
                self.first_length = set(self.lengths)
            elif not self._declared(one):
                others.append(one)
        if len(sources) != 1:
            why = (
                "It has no SET or MERGE, so it makes its own rows."
                if not sources
                else "It reads tables in several places."
            )
            raise Unsupported(why)
        tree = Body(others).all()
        self.loop_names = {item.name for item in _flat(tree) if isinstance(item, Loop)}
        self._check_order(rest, sources[0])
        self._source(sources[0])
        remembered = self._remembered(tree)
        if any(token.value.lower() == "_n_" for one in others for token in one.tokens):
            self.add("row = pd.Series(range(1, len(t) + 1), index=t.index)")
            self.writer.flags["_n_"] = "row"
            self.ends.append("row")
        place = len(self.code)
        self._run(tree, remembered)
        if early := (self.writer.early & self.known) - set(self.plans):
            self.code.insert(place, f"sas.expect(t, {', '.join(map(quoted, sorted(early)))})")
        if self.touched and self.merged:
            self.code.insert(
                place,
                f"sas.check_merge([{', '.join(self.merged)}], {names_of(self.by)}, {names_list(sorted(self.touched))})",
            )
        checks = f", new={names_list(sorted(self.plans))}" if self.plans else ""
        short = {name: limit for name, limit in sorted(self.short.items()) if name not in self.first_length}
        checks += (
            f", short={{{', '.join(f'{quoted(name)}: {limit}' for name, limit in short.items())}}}" if short else ""
        )
        if checks := checks + self.writer.expected():
            self.code.insert(place, f"sas.check(t{checks})")
        if self.writer.edges:
            more = ", notsorted=True" if self.notsorted else ""
            if not self.by:
                raise Unsupported("It uses FIRST. or LAST. without BY.")
            edge = f"edge = ds.first_last(t, by={names_of(self.by)}{more})"
            self.code.insert(place, edge)
        self._send()
        return self.code

    @staticmethod
    def _check_order(rest, source):
        """Before SET there can be only statements that don't do anything to a row."""
        quiet = LABEL | {"retain", "array", "keep", "drop", "by", "where", "rename"}
        for one in rest:
            if one is source:
                return
            if one.first not in quiet:
                raise Unsupported("Something happens before the SET or MERGE statement.")

    # --- Statements that count for the whole step ---

    def _declared(self, one: Statement) -> bool:
        words = Words(one, one.tokens)
        first = words.peek()
        if words.peek(1) in ("=", "+", "{", "["):
            return False
        if first in ("keep", "drop"):
            names = column_list(one.raw(one.tokens[1:]))
            if first == "keep":
                self.keep = (self.keep or []) + names
            else:
                self.drop += names
        elif first == "rename":
            words.next()
            while not words.done():
                old = words.name()
                words.need("=")
                self.rename[old] = words.name()
        elif first == "by":
            words.next()
            while not words.done():
                if words.take("notsorted"):
                    self.notsorted = True
                elif words.peek() in ("descending", "groupformat"):
                    raise Unsupported(f"It uses BY with {words.peek().upper()}.")
                else:
                    self.by.append(words.name())
        elif first == "where":
            words.next()
            self.where = ("and", self.where, words.expression()) if self.where else words.expression()
        elif first == "retain":
            self._retain(words)
        elif first == "array":
            self._array(words)
        elif first == "length":
            self._length(one)
        elif first in ("format", "informat", "attrib", "label"):
            self._format(one)
        elif first in ("title", "footnote", "options", "libname", "filename", "ods") or re.fullmatch(
            r"(title|footnote)\d", first
        ):
            pass
        else:
            return False
        return True

    where = None

    def _retain(self, words):
        words.next()
        waiting = []
        if words.done():
            raise Unsupported("It keeps every column from row to row, with RETAIN alone.")
        while not words.done():
            token = words.token
            if token.kind == "name":
                name = words.name()
                if words.peek() == "-" and words.token.kind == "sign":  # q1-q4
                    words.next()
                    waiting += _numbered(name, words.name())
                else:
                    waiting.append(name)
                continue
            value = words._unary()
            number = self.writer.constant(value)
            for name in waiting:
                self.retained[name] = number if number is not None else value
            waiting = []
        for name in waiting:
            self.retained.setdefault(name, None)

    def _array(self, words):
        words.next()
        name = words.name()
        size = None
        opener = words.take("{", "[", "(")
        if not opener:
            raise Unsupported("An array without a size isn't converted.")
        if words.take("*"):
            size = None
        else:
            size = self.writer.constant(words.expression())
            if size is None or words.peek() in (":", ","):
                raise Unsupported("An array with two dimensions or other bounds isn't converted.")
        words.need({"{": "}", "[": "]", "(": ")"}[opener])
        text = bool(words.take("$"))
        length = None
        if words.token and words.token.kind == "number":
            length = int(float(words.next().value))
        names, values = [], []
        while not words.done():
            if words.take("("):
                while not words.take(")"):
                    values.append(self.writer.constant(words._unary()))
                    words.take(",")
                continue
            one = words.name()
            if words.peek() == "-":
                words.next()
                names += _numbered(one, words.name())
            else:
                names.append(one)
        if "_temporary_" in names:
            if not values or None in values:
                raise Unsupported("An array that is only in memory, without plain numbers, isn't converted.")
            self.writer.arrays[name] = values
            return
        if values or any(one.startswith("_") for one in names):
            raise Unsupported("An array with first values, or of all columns of a kind, isn't converted.")
        if not names:
            if size is None:
                raise Unsupported("An array without columns isn't converted.")
            names = [f"{name}{place}" for place in range(1, int(size) + 1)]
        if size is not None and len(names) != size:
            raise Unsupported(f"The array {name} has another size than its list of columns.")
        self.writer.arrays[name] = names
        for one in names if text else ():
            self.writer.kinds[one] = "text"
            self.lengths.setdefault(one, length or 8)

    def _length(self, one):
        waiting = []
        for word in re.sub(r"\$\s*", "$", one.raw(one.tokens[1:]).lower()).split():
            if found := re.fullmatch(r"(\$?)(\d+)\.?", word):
                for name in waiting:
                    self.writer.kinds[name] = "text" if found[1] else "num"
                    if found[1]:
                        self.lengths[name] = int(found[2])
                waiting = []
            elif numbered := re.fullmatch(r"([a-z_]\w*?\d+)-([a-z_]\w*?\d+)", word):
                waiting += _numbered(*numbered.groups())
            else:
                waiting.append(plain_name(word))

    def _format(self, one):
        """Formats only change how things look, and the ones for dates also say what a column holds."""
        waiting = []
        for token in one.raw(one.tokens[1:]).lower().split():
            if re.search(r"\d*\.\d*$", token) and not token.startswith("'"):
                for name in waiting if DATES.match(token) else ():
                    self.writer.kinds.setdefault(name, "date")
                waiting = []
            else:
                waiting.append(token)

    # --- Reading ---

    def _source(self, one: Statement):
        words = Words(one, one.tokens)
        merge = words.next().value.lower() == "merge"
        tables = datasets(words)
        end = ""
        while not words.done():
            option = words.name()
            words.need("=")
            if option != "end":
                raise Unsupported(f"The SET option {option.upper()}= isn't converted.")
            end = words.name()
        if not tables:
            raise Unsupported("SET or MERGE names no dataset.")
        codes, flags = [], []
        for item in tables:
            codes.append(source(self.names, item, self.writer.formats))
            flags.append(item.options.get("in"))
        if merge:
            if not self.by:
                raise Unsupported("It merges tables without BY, which puts rows side by side.")
            if len(tables) < 2:
                raise Unsupported("It merges only one table.")
            more = f", flags={flags_of(flags)}" if any(flags) else ""
            self.merged = codes
            self.add(f"t = ds.merge({', '.join(codes)}, by={names_of(self.by)}{more})")
            for flag in filter(None, flags):
                self.writer.flags[flag] = self.writer.column(flag)
                self.drop_flags.append(flag)
        elif len(tables) == 1:
            if flags[0]:
                raise Unsupported("It uses IN= with a single table.")
            self.add(f"t = {codes[0]}" + ("" if self._fresh(tables[0]) else ".copy()"))
        else:
            if any(flags):
                codes = [
                    f"{code}.assign(**{{{quoted(flag)}: True}})" if flag else code
                    for code, flag in zip(codes, flags, strict=True)
                ]
            self.add(f"t = pd.concat([{', '.join(codes)}], ignore_index=True)")
            for flag in filter(None, flags):
                self.add(f"t[{quoted(flag)}] = t[{quoted(flag)}].eq(True)")
                self.writer.flags[flag] = self.writer.column(flag)
                self.drop_flags.append(flag)
            if self.by:
                self.add(f"t = ds.sort(t, {names_of(self.by)})")
        if self.where:
            if merge or len(tables) > 1:
                raise Unsupported("It has a WHERE statement for several tables. Each one would need its own.")
            self.add(f"t = t[{self.writer.condition(self.where).text}].reset_index(drop=True)")
        if end:
            self.add(f"{python_name(end)} = sas.last_row(t)")
            self.writer.flags[end] = python_name(end)
            self.ends.append(python_name(end))

    @staticmethod
    def _fresh(item) -> bool:
        return bool(set(item.options) & {"where", "keep", "drop", "rename", "obs", "firstobs"})

    # --- Rows that remember ---

    def _remembered(self, tree) -> set:
        """Columns that keep their value from row to row."""
        sums = set()
        for item in _flat(tree):
            if isinstance(item, Plain) and item.kind == "sum":
                item.words.at = 0
                name = item.words.name()
                sums |= set(self.writer.arrays.get(name, [name]))
        return sums | set(self.retained)

    def _target(self, words):
        """The column that an assignment or a sum statement changes, and where its expression starts."""
        words.at = 0
        name = words.name()
        if words.peek() in ("{", "[", "("):
            closer = {"{": "}", "[": "]", "(": ")"}[words.next().value]
            index = words.expression()
            words.need(closer)
            name = self._settled(("elem", name, index))[1]
            if self.writer.arrays and not re.match(r"[a-z_]", str(name)):
                raise Unsupported("It changes an array that is only in memory.")
        words.next()  # the = or the +
        return name, words

    def _run(self, tree, remembered):
        """Writes the statements. A retained column is worked out in one go, at the last statement that changes it."""
        plans = {name: _Plan(self, name, self.retained.get(name)) for name in sorted(remembered)}
        for item in _flat(tree):
            if isinstance(item, Plain) and item.kind in ("assign", "sum"):
                for name in plans:
                    if self._changes(item, name):
                        self.last[name] = item
        for name in [name for name in plans if name not in self.last]:
            if plans.pop(name).first is not None:
                raise Unsupported(f"It gives {name} a first value with RETAIN, and never changes it.")
            # RETAIN is often there only to put the columns in order.
        self.plans = plans
        self._statements(tree, "")

    def _changes(self, item, name) -> bool:
        try:
            return self._target(item.words)[0] == name
        except Unsupported:
            return any(name in names for names in self.writer.arrays.values())

    def _settled(self, tree):
        """Puts in which column each element of an array is."""
        if isinstance(tree, list):
            return [self._settled(part) for part in tree]
        if not isinstance(tree, tuple) or not tree:
            return tree
        arrays = self.writer.arrays
        if tree[0] == "elem" or (tree[0] == "call" and tree[1] in arrays and len(tree[2]) == 1):
            index = tree[2] if tree[0] == "elem" else tree[2][0]
            place = self.picked[1] if self.picked and index == self.picked[0] else None
            found = self.writer.element(tree[1], ("num", str(place)) if place else self._settled(index))
            return ("num", repr(found)) if isinstance(found, float) else ("var", found)
        return tuple(self._settled(part) if isinstance(part, (tuple, list)) else part for part in tree)

    def _moving(self, tree) -> list:
        """Array elements whose place depends on the data, as (array, place)."""
        if isinstance(tree, list):
            return [found for part in tree for found in self._moving(part)]
        if not isinstance(tree, tuple) or not tree:
            return []
        if tree[0] == "elem" or (tree[0] == "call" and tree[1] in self.writer.arrays and len(tree[2]) == 1):
            index = tree[2] if tree[0] == "elem" else tree[2][0]
            return [(tree[1], index)] if self.writer.constant(index) is None else []
        return self._moving(list(tree[1:]))

    def _each(self, item, mask) -> bool:
        """``a{month} = x`` is the same as IF month = 1 THEN a{1} = x, and so on."""
        words = item.words
        words.at = 0
        trees = []
        name = words.name()
        if words.peek() in ("{", "[", "("):
            closer = {"{": "}", "[": "]", "(": ")"}[words.next().value]
            trees.append(("elem", name, words.expression()))
            words.need(closer)
        words.next()
        trees.append(words.expression())
        moving = self._moving(trees)
        if not moving or self.picked:
            return False
        if len({repr(index) for _, index in moving}) > 1 or any(one not in self.writer.arrays for one, _ in moving):
            raise Unsupported("It uses several elements of arrays whose places depend on the data.")
        index, size = moving[0][1], min(len(self.writer.arrays[one]) for one, _ in moving)
        if size > MOST_TURNS:
            raise Unsupported(
                f"It uses an array with more than {MOST_TURNS} elements, and which one depends on the data."
            )
        self._watch(self._settled(index))
        lag, self.writer.may_lag = self.writer.may_lag, False
        more = f", where={mask}" if mask else ""
        place = self._mask(f"sas.place({self.writer.value(self._settled(index)).text}, {size}{more})", "place")
        self.writer.may_lag = lag
        for number in range(1, size + 1):
            self.picked, self.writer.split = (index, number), True
            test = f"({place} == {number})"
            self._one(item, self._mask(f"{mask} & {test}" if mask else test[1:-1], "if"))
        self.picked, self.writer.split = None, False
        return True

    # --- Statements in order ---

    def _statements(self, tree, mask):
        gone = len(self.deleted)
        for item in tree:
            if len(self.deleted) > gone:  # a deleted row doesn't reach the next statement
                mask = self._mask(" & ".join([mask, *(f"~{one}" for one in self.deleted[gone:])]), "if")
                gone = len(self.deleted)
            if isinstance(item, list):
                self._statements(item, mask)
            elif isinstance(item, If):
                self._if(item, mask)
            elif isinstance(item, Loop):
                self._loop(item, mask)
            elif item.kind == "keep_if":
                if mask:
                    raise Unsupported("It has an IF without THEN inside another IF.")
                test = self._settled(item.words)
                self._watch(test)
                self._only(self.writer.condition(test).text)
            elif item.kind in ("assign", "sum"):
                if not self._each(item, mask):
                    self._one(item, mask)
            elif item.kind == "output":
                self._output(item, mask)
            elif item.kind == "delete":
                self._delete(mask)
            else:
                first = item.words.peek()
                raise Unsupported(REFUSED.get(first) or f"The statement {first.upper() or '?'} isn't converted.")

    def _one(self, item, mask):
        if item.kind == "assign":
            self._assign(item, mask)
            return
        name, words = self._target(item.words)
        if name not in self.plans or self.plans[name].done:
            raise Unsupported(f"It adds to {name} in a way that isn't clear.")
        self.plans[name].add(item, self._whole(words), mask)

    def _whole(self, words):
        tree = self._settled(words.expression())
        if not words.done():
            raise Unsupported(f"{words.token.value!r} isn't understood on line {words.statement.line}.")
        self._watch(tree)
        return tree

    def _watch(self, tree):
        """A retained column can't be used before all of its changes are made."""
        for name in _inside(tree):
            if name in self.plans and not self.plans[name].done:
                raise Unsupported(f"It uses {name}, which it keeps from row to row, before it is finished with it.")

    def _only(self, condition):
        self.add(f"t = t[{condition}].copy()")
        self._shorter()

    def _shorter(self):
        """What belongs to the rows has to lose the same ones."""
        self.add("#edge")
        for name in self.ends:
            self.add(f"{name} = {name}.loc[t.index]")
        for plan in self.plans.values():
            plan.shorter()

    def _delete(self, mask):
        if not mask:
            raise Unsupported("It deletes every row.")
        self.deleted.append(mask)

    def _if(self, item, mask):
        if self._as_choice(item, mask):
            return
        above, name = mask, ""
        before = ""
        for place, (condition, body) in enumerate(item.branches):
            if condition is None:
                name = f"~{before}" if before and not above else f"{above} & ~{before}" if before else above
                if len(body) > 1 or " " in name:
                    name = self._mask(name, "else")
                self._statements(body, name)
                break
            condition = self._settled(condition)
            self._watch(condition)
            lag, self.writer.may_lag = self.writer.may_lag, not place and not above
            code = self.writer.condition(condition)
            self.writer.may_lag = lag
            parts = [above] if above else []
            if before:
                parts.append(f"~{before}")
            text = " & ".join([*parts, code.inside(4)]) if parts else code.text
            name = self._mask(text, "if")
            self._statements(body, name)
            if place + 1 < len(item.branches):
                before = self._mask(f"{before} | {name}", "so_far") if before else name
        if not above and self.deleted:
            gone = " | ".join(self.deleted)
            self.deleted.clear()
            self._only(
                f"~({gone})" if "|" in gone or "&" in gone else f"~{gone}" if not gone.startswith("~") else gone[1:]
            )

    def _mask(self, text, kind) -> str:
        self.count += 1
        name = f"{kind}_{self.count}"
        self.add(f"{name} = {text}")
        return name

    def _as_choice(self, item, mask) -> bool:
        """IF and ELSE that give one column its value on every row, as one statement."""
        if mask or len(item.branches) < 2 or item.branches[-1][0] is not None:
            return False
        names, values = set(), []
        for _, body in item.branches:
            if len(body) != 1 or not isinstance(body[0], Plain) or body[0].kind != "assign":
                return False
            try:
                name, words = self._target(body[0].words)
            except Unsupported:
                return False
            names.add(name)
            values.append(self._whole(words))
        if (
            len(names) != 1
            or (name := names.pop()) in self.plans
            or any(tree[0] not in ("num", "text") for tree in values)
        ):
            return False
        kinds = {tree[0] for tree in values}
        if len(kinds) > 1:
            return False
        codes = []
        for condition, _ in item.branches[:-1]:
            condition = self._settled(condition)
            self._watch(condition)
            lag, self.writer.may_lag = self.writer.may_lag, not codes
            codes.append(self.writer.condition(condition).text)
            self.writer.may_lag = lag
        texts = [self._cut(name, tree) for tree in values]
        written = [self.writer.value(tree).text for tree in texts]
        if any(text == '""' for text in written):
            return False
        self.writer.kinds[name] = "num" if "num" in kinds else "text"
        self.known.add(name)
        if len(codes) == 1:
            self.add(f"t[{quoted(name)}] = np.where({codes[0]}, {written[0]}, {written[1]})")
        else:
            self.add(f"t[{quoted(name)}] = np.select(")
            self.add("    [")
            for code in codes:
                self.add(f"        {code},")
            self.add("    ],")
            self.add(f"    [{', '.join(written[:-1])}],")
            self.add(f"    default={written[-1]},")
            self.add(")")
        return True

    def _cut(self, name, tree):
        """SAS cuts text to the column's length, and without LENGTH the first value decides that."""
        if tree[0] != "text":
            return tree
        text = tree[1]
        limit = self.lengths.get(name)
        if limit is None and name not in self.known and name not in self.free:
            self.lengths[name] = limit = max(1, len(text))
            self.guessed.add(name)
        if limit is not None and len(text) > limit:
            self.short[name] = limit
            why = "its first value is that long" if name in self.guessed else "LENGTH says so"
            self.writer.note(
                f"SAS cuts {text!r} to {text[:limit]!r}, because {why}. So does this draft. Is that intended?"
            )
            return ("text", text[:limit].rstrip(" "), False)
        return tree

    def _assign(self, item, mask):
        name, words = self._target(item.words)
        tree = self._settled(words.expression())
        if not words.done():
            raise Unsupported(f"{words.token.value!r} isn't understood on line {item.line}.")
        if name in self.plans and not self.plans[name].done:
            self.plans[name].add(item, tree, mask)
            return
        self._watch(tree)
        used = name in _inside(tree) or name in self.writer.early or self.sent
        if name not in self.known and (mask or used):
            self.touched.add(name)
        if name in self.writer.flags:
            raise Unsupported(f"It changes {name}, which SAS sets itself.")
        tree = self._cut(name, tree)
        self.writer.mask = mask
        try:
            code = self.writer.value(tree)
        finally:
            self.writer.mask = ""
        self._put(name, code, mask)

    def _put(self, name, code: Code, mask):
        column = f"t[{quoted(name)}]"
        if code.text == '""':
            code = Code("None", "text", column=False)
        limit = self.lengths.get(name)
        if code.kind in ("text", None) and code.column and limit:
            self.short[name] = limit
            code = Code(f"({code.text}).str[:{limit}]" if code.level else f"{code.text}.str[:{limit}]", "text")
        for plan in self.plans.values():
            plan.before(name)
        kind = "num" if code.kind == "bool" else code.kind
        if code.text == "None" or mask:
            self.add(f"sas.put(t, {quoted(name)}, {code.text}{f', where={mask}' if mask else ''})")
        elif code.kind == "bool":
            self.add(f"{column} = {code.inside(0)}.astype(int)")
        else:
            self.add(f"{column} = {code.text}")
        if kind and (not mask or name not in self.writer.kinds):
            self.writer.kinds[name] = kind
        elif kind is None and not mask:
            self.writer.kinds.pop(name, None)
        if name not in self.lengths and code.kind != "num":
            self.free.add(name)
        self.known.add(name)

    def _loop(self, item, mask):
        ends = [self.writer.constant(part) for part in (item.start, item.stop, item.step)]
        if None in ends or not ends[2]:
            raise Unsupported("It uses a DO loop whose turns depend on the data.")
        value, stop, step = ends
        turns = 0
        before = self.writer.fixed.get(item.name)
        while (value <= stop) if step > 0 else (value >= stop):
            turns += 1
            if turns > MOST_TURNS:
                raise Unsupported(f"It uses a DO loop with more than {MOST_TURNS} turns.")
            self.writer.fixed[item.name] = value
            self._statements(item.body, mask)
            value += step
        if before is None:
            del self.writer.fixed[item.name]
        else:
            self.writer.fixed[item.name] = before
        if not self._hidden(item.name):
            more = f", where={mask}" if mask else ""
            self.add(f"sas.put(t, {quoted(item.name)}, {self.writer._num(repr(value)).text}{more})")
            self.known.add(item.name)

    def _hidden(self, name) -> bool:
        """Whether no table gets this column."""
        if name in self.drop or (self.keep and name not in self.keep):
            return True
        every = [one.options for one in self.outputs]
        return all(name in one.get("drop", ()) or ("keep" in one and name not in one["keep"]) for one in every)

    # --- Writing ---

    def _output(self, item, mask):
        words = item.words
        words.at = 1
        names = [one.name for one in datasets(words)] or [one.name for one in self.outputs]
        for name, value in self.writer.fixed.items():  # the loops that this is in
            if not self._hidden(name):
                more = f", where={mask}" if mask else ""
                self.add(f"sas.put(t, {quoted(name)}, {self.writer._num(repr(value)).text}{more})")
        for name in names:
            if name not in [one.name for one in self.outputs]:
                raise Unsupported(f"OUTPUT names {name}, which isn't on the DATA statement.")
            for plan in self.plans.values():
                if not plan.done:
                    raise Unsupported(f"It writes a row before it is finished with {plan.name}.")
            self.sent.setdefault(name, [])
            part = f"{self.names.write(name)}_{len(self.sent[name]) + 1}"
            self.sent[name].append(part)
            self.add(f"{part} = t[{mask}].copy()" if mask else f"{part} = t.copy()")

    def _send(self):
        for plan in self.plans.values():
            if not plan.done:
                raise Unsupported(f"It keeps {plan.name} from row to row in a way that isn't converted.")
        for one in self.outputs:
            parts = self.sent.get(one.name)
            if self.sent and not parts:
                raise Unsupported(f"Nothing is written to {one.name}.")
            source_ = "t"
            if parts:
                source_ = parts[0] if len(parts) == 1 else f'pd.concat([{", ".join(parts)}]).sort_index(kind="stable")'
            options = one.options
            if set(options) - {"keep", "drop", "rename", "where"}:
                raise Unsupported("The DATA statement has a dataset option that isn't converted.")
            keep, drop, own = self.keep, [*self.drop, *self.drop_flags], dict(options)
            own.pop("where", None)
            if keep:
                drop = []
            elif "keep" in own and not self.rename:  # IN= makes no column, so nothing can keep it
                drop = self.drop
            elif "drop" in own and not self.rename:
                drop += [name for name in own.pop("drop") if name not in drop]
            code = source_
            for kept, dropped, renamed in (
                (keep, drop, self.rename),
                (own.get("keep"), own.get("drop"), own.get("rename")),
            ):
                dropped = [name for name in dropped or () if name not in self.fixed_names]
                more = [f"keep={names_list(kept)}"] if kept else []
                more += [f"drop={names_list(dropped)}"] if dropped else []
                more += [f"rename={_pairs(renamed)}"] if renamed else []
                if more or code == source_ and renamed is not self.rename:
                    code = f"sas.table({', '.join([code, *more])})"
            if "where" in options:
                code = where(code, options["where"], self.writer.formats)
            self.add(f"{self.names.write(one.name)} = {code}")
        # Python needs the rows of FIRST. and LAST. only where a row was taken out after they were worked out.
        edges = self.writer.edges
        self.code = [
            "edge = edge.loc[t.index]" if line == "#edge" else line for line in self.code if line != "#edge" or edges
        ]

    @property
    def fixed_names(self) -> set:
        """A loop's variable that is dropped was never a column here."""
        return self.loop_names - self.known


class _Plan:
    """Works out one retained column from all statements that change it."""

    def __init__(self, step: DataStep, name: str, first):
        self.step, self.name, self.first, self.done = step, name, first, False
        self.resets, self.sums, self.sets, self.best = [], [], [], None

    def before(self, name: str):
        """Another column changes now, and this one may need it as it was."""
        for place, text in enumerate(self.sums if not self.done else ()):
            if f"[{quoted(name)}]" in text:
                self.sums[place] = self.step._mask(text, "part")

    def shorter(self):
        if (self.sums or self.sets or self.best or self.resets) and not self.done:
            raise Unsupported(f"It takes rows out while it is working on {self.name}, which it keeps from row to row.")

    def add(self, item, tree, mask):
        step, writer = self.step, self.step.writer
        constant = writer.constant(tree)
        if item.kind == "sum":
            step._watch(tree)
            self.sums.append(self._part(tree, mask))
        elif constant is not None or tree[0] in ("miss", "text"):
            if not mask:
                raise Unsupported(f"It keeps {self.name} from row to row, and then sets it on every row.")
            if self.sums or self.best or self.sets:
                raise Unsupported(f"It sets {self.name} again after it has used it.")
            self.resets.append((mask, constant if constant is not None else tree))
        elif (found := self._extreme(tree)) is not None:
            if self.best:
                raise Unsupported(f"It changes {self.name} twice.")
            step._watch(found[1])
            self.best = (found[0], self._part(found[1], mask))
        elif self.name in _inside(tree):
            raise Unsupported(f"It works out {self.name} from its own value on the row before.")
        else:
            if not mask:
                raise Unsupported(f"It keeps {self.name} from row to row, and then sets it on every row.")
            if self.sets:
                raise Unsupported(f"It changes {self.name} in several places.")
            step._watch(tree)
            lag, writer.may_lag = writer.may_lag, False
            self.sets.append((mask, writer.value(tree)))
            writer.may_lag = lag
        if step.last.get(self.name) is item:
            self._write()

    def _part(self, tree, mask) -> str:
        writer = self.step.writer
        lag, writer.may_lag = writer.may_lag, not mask
        code = writer._number(tree)
        writer.may_lag = lag
        text = code.text if code.column else f"pd.Series({code.text}, index=t.index)"
        if not mask:
            return text
        return f"{text if code.level == 0 or not code.column else '(' + text + ')'}.where({mask})"

    def _extreme(self, tree):
        """max(x, amount), min(x, amount) and sum(x, amount), where x is this column."""
        if tree[0] == "call" and tree[1] in ("max", "min", "sum") and len(tree[2]) == 2:
            one, two = tree[2]
            if two == ("var", self.name):
                one, two = two, one
            if one == ("var", self.name) and two[0] != "of" and self.name not in _inside(two):
                return tree[1], two
        return None

    def _write(self):
        step, writer = self.step, self.step.writer
        if bool(self.sums) + bool(self.best) + bool(self.sets) > 1:
            raise Unsupported(f"It changes {self.name} in different ways.")
        reset = " | ".join(mask for mask, _ in self.resets)
        column = f"t[{quoted(self.name)}]"
        starts = {repr(value) for _, value in self.resets}
        more = f", reset={reset}" if reset else ""
        if self.sums or (self.best and self.best[0] == "sum"):
            parts = self.sums or [self.best[1]]
            values = {value for _, value in self.resets if isinstance(value, float)}
            if len(values) != len(starts) or len(values) > 1:
                raise Unsupported(f"It starts {self.name} again with something else than one number.")
            base = self.first if isinstance(self.first, float) else 0.0 if self.sums and self.first is None else None
            if base is None or (values and values != {base}):
                # Before the first time it starts again, it would have another value. FIRST. is true on the first row.
                if not (values and all("first." in text for text in self._texts())):
                    raise Unsupported(f"{self.name} has one value at the start, and another one when it starts again.")
                base = values.pop()
            total = parts[0] if len(parts) == 1 else f"ds.row_sum({', '.join(parts)})"
            code = f'ds.running({total}, "sum"{more})'
            step.add(f"{column} = {code}" + (f" + {writer._num(repr(base)).text}" if base else ""))
            writer.kinds[self.name] = "num"
        elif self.best:
            if self.first is not None or any(value != ("miss", "") for _, value in self.resets):
                raise Unsupported(f"It starts the {self.best[0].upper()} in {self.name} with a value.")
            step.add(f'{column} = ds.running({self.best[1]}, "{self.best[0]}"{more})')
        elif self.sets:
            if self.first is not None or self.resets:
                raise Unsupported(f"It keeps {self.name} from row to row, with a first value.")
            mask, code = self.sets[0]
            text = code.text if code.column else f"pd.Series({code.text}, index=t.index)"
            step.add(f"{column} = sas.hold({text}, {mask})")
            if code.kind:
                writer.kinds[self.name] = code.kind
        else:
            raise Unsupported(f"It keeps {self.name} from row to row, and only sets it to single values.")
        self.done = True
        step.known.add(self.name)

    def _texts(self):
        """What each mask for starting again stands for."""
        made = dict(line.split(" = ", 1) for line in self.step.code if re.match(r"\w+ = ", line))
        return [made.get(mask, mask) for mask, _ in self.resets]


def _flat(tree):
    for item in tree:
        if isinstance(item, list):
            yield from _flat(item)
        elif isinstance(item, If):
            for _, body in item.branches:
                yield from _flat(body)
        elif isinstance(item, Loop):
            yield item
            yield from _flat(item.body)
        else:
            yield item


def _names(item: Plain) -> set:
    if isinstance(item.words, tuple):
        return _inside(item.words)
    return {token.value.lower() for token in item.words.tokens if token.kind == "name"}


def _inside(tree) -> set:
    """Every column that an expression uses."""
    if not isinstance(tree, (tuple, list)):
        return set()
    if isinstance(tree, tuple) and tree and tree[0] == "var":
        return {tree[1]}
    return set().union(*(_inside(part) for part in tree)) if tree else set()


def _numbered(first: str, last: str) -> list:
    one, two = re.fullmatch(r"(.*?)(\d+)", first), re.fullmatch(r"(.*?)(\d+)", last)
    if not one or not two or one[1] != two[1]:
        raise Unsupported(f"The list {first}-{last} isn't understood.")
    width = len(one[2]) if one[2].startswith("0") else 1
    return [f"{one[1]}{place:0{width}d}" for place in range(int(one[2]), int(two[2]) + 1)]


def python_name(name: str) -> str:
    made = re.sub(r"\W", "_", name.removeprefix("work.").lower())
    made = made if re.match(r"[a-z_]", made) else f"table_{made}"
    return made + "_" if keyword.iskeyword(made) or hasattr(builtins, made) or made in OURS else made


def names_list(names: list) -> str:
    return "[" + ", ".join(map(quoted, names)) + "]"


def names_of(names: list) -> str:
    return quoted(names[0]) if len(names) == 1 else names_list(names)


def flags_of(flags: list) -> str:
    return "[" + ", ".join(quoted(flag) if flag else "None" for flag in flags) + "]"


def _pairs(pairs: dict) -> str:
    return "{" + ", ".join(f"{quoted(old)}: {quoted(new)}" for old, new in pairs.items()) + "}"
