"""Takes a SAS program apart: into words, then statements, then steps, then expressions.

It says so when it doesn't understand something, and never skips it.
"""

import re
from bisect import bisect_right
from dataclasses import dataclass, field

from ..scan import MACRO_WORDS


class Unsupported(Exception):
    """A person has to convert this. The message says why, in words that a SAS user knows."""


@dataclass(frozen=True)
class Token:
    kind: str  # name, number, text, date, datetime, time, macro, call or sign
    value: str
    start: int
    end: int
    double: bool = False  # text in double quotes, where macro variables count


@dataclass
class Statement:
    tokens: list
    source: str
    start: int
    end: int
    line: int
    call: str = ""  # the macro call that wrote it

    @property
    def first(self) -> str:
        return self.tokens[0].value.lower() if self.tokens and self.tokens[0].kind in ("name", "call") else ""

    def raw(self, tokens=None) -> str:
        tokens = self.tokens if tokens is None else tokens
        return self.source[tokens[0].start : tokens[-1].end] if tokens else ""


@dataclass
class Step:
    kind: str  # data, proc, macro, end or open
    name: str
    statements: list = field(default_factory=list)

    @property
    def line(self) -> int:
        return self.statements[0].line


TOKEN = re.compile(
    r"""(?P<space>\s+)
    |(?P<comment>/\*.*?\*/)
    |(?P<text>'(?:[^']|'')*'|"(?:[^"]|"")*")(?P<suffix>dt|d|t|n|x)?(?![A-Za-z0-9_])
    |(?P<name>(?:&+\w+\.?|[A-Za-z_])(?:\w|&+\w+\.?)*)
    |(?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
    |(?P<call>%[A-Za-z_]\w*)
    |(?P<sign>\*\*|\|\||!!|<=:|>=:|=:|\^=:|~=:|<=|>=|\^=|~=|¬=|=<|=>|=\*|<>|><|[-+*/=<>^~¬|&(){}\[\],.:$?%@\#])""",
    re.X | re.S,
)
INLINE = re.compile(r"(?:data)?(?:lines|cards)(4?)$|parmcards(4?)$", re.I)
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def statements(code: str, place=None) -> list:
    """Every statement with its words. Comments are left out, and lines of data under DATALINES too."""
    starts = [0, *(match.end() for match in re.finditer("\n", code))]
    place = place or (lambda offset: (bisect_right(starts, offset), ""))
    found, tokens, position = [], [], 0
    while position < len(code):
        if not tokens:
            position = re.compile(r"\s*").match(code, position).end()
            if code.startswith(("*", "%*"), position):
                end = code.find(";", position)
                position = len(code) if end < 0 else end + 1
                continue
        if position >= len(code):
            break
        if code[position] == ";":
            if tokens:
                found.append(Statement(tokens, code, tokens[0].start, position + 1, *place(tokens[0].start)))
                if (data := INLINE.match(found[-1].raw())) and len(tokens) == 1:
                    stop = r"^;;;;" if any(data.groups()) else r"^[^\n]*;"
                    end = re.compile(stop, re.M).search(code, code.find("\n", position) + 1 or len(code))
                    found[-1].end = position = end.end() if end else len(code)
                    tokens = []
                    continue
            tokens, position = [], position + 1
            continue
        match = TOKEN.match(code, position)
        if not match:
            raise Unsupported(
                f"Line {place(position)[0]} can't be read: there's a quote or comment without an end, or an odd sign."
            )
        position = match.end()
        if token := _token(match):
            tokens.append(token)
    if tokens:
        found.append(Statement(tokens, code, tokens[0].start, len(code), *place(tokens[0].start)))
    return [part for one in found for part in _apart(one, place)]


def _apart(one: Statement, place_of) -> list:
    """A macro call needs no semicolon, so the next statement can follow it at once."""
    first = one.tokens[0]
    if first.kind != "call" or first.value[1:].lower() in MACRO_WORDS:
        return [one]
    place, depth = 1, 0
    if len(one.tokens) > 1 and one.tokens[1].value == "(":
        while place < len(one.tokens):
            depth += (one.tokens[place].value == "(") - (one.tokens[place].value == ")")
            place += 1
            if not depth:
                break
    rest = one.tokens[place:]
    if not rest:
        return [one]
    call = Statement(one.tokens[:place], one.source, one.start, one.tokens[place - 1].end, one.line, one.call)
    after = Statement(rest, one.source, rest[0].start, one.end, *place_of(rest[0].start))
    return [call, *_apart(after, place_of)]


def _token(match) -> Token | None:
    kind = match.lastgroup
    start, end = match.span()
    if match["space"] or match["comment"]:
        return None
    if match["text"]:
        quote, suffix = match["text"][0], (match["suffix"] or "").lower()
        value = match["text"][1:-1].replace(quote * 2, quote)
        kind = {"d": "date", "dt": "datetime", "t": "time", "n": "name", "x": "hex", "": "text"}[suffix]
        return Token(kind, value, start, end, quote == '"')
    return Token(kind, match.group(), start, end)


OPENERS = {"data", "proc"}
# Statements that stand alone between steps.
ALONE = set("libname filename options title footnote ods x dm systask endsas skip page run quit".split())


def steps(found: list) -> list:
    """Statements that belong together. A step ends at RUN or QUIT, or where the next one begins."""
    made, step, depth = [], None, 0
    for one in found:
        first = one.first
        if depth:  # everything up to %MEND belongs to the macro
            step.statements.append(one)
            # A macro can end with text that has no semicolon, so %MEND isn't always the first word.
            depth += (first == "%macro") - any(t.kind == "call" and t.value.lower() == "%mend" for t in one.tokens)
            if not depth:
                step = None
            continue
        if first == "%macro":
            name = one.tokens[1].value.lower() if len(one.tokens) > 1 else ""
            step, depth = Step("macro", name, [one]), 1
            made.append(step)
            continue
        starts_data = first == "data" and not (len(one.tokens) > 1 and one.tokens[1].value == "=")
        if first == "proc" or starts_data:
            name = one.tokens[1].value.lower() if first == "proc" and len(one.tokens) > 1 else ""
            step = Step("proc" if first == "proc" else "data", name, [one])
            made.append(step)
        elif first in ("run", "quit"):
            if step and (first == "run" and step.kind == "proc" and step.name in ("sql", "reg", "datasets")):
                continue  # these go on until QUIT or the next step
            step = None
        elif step is None or (first.startswith("%") and step.kind != "data" and first != "%let"):
            step = None
            made.append(Step("open", first, [one]))
        elif re.fullmatch(r"(?:title|footnote)\d*|libname|filename|options|ods", first):
            step.statements.append(one)
        else:
            step.statements.append(one)
    return made


# --- Expressions ----------------------------------------------------------------------
# A tree of tuples. The first part says what it is:
#   num, text, date, datetime, miss (letter), var (name), edge (first or last, name), elem (array, index), of (words)
#   call (name, args, words), neg, not, bin (sign, a, b), cmp (sign, a, b, prefix), and, or, in (x, items, no)
#   between (x, a, b, no), null (x, no), like (x, text, no), has (x, y, no), case (x, pairs, other)
#   star (table), calc (name), col (table, name), sub (query), exists (query)

COMPARE = {"=": "=", "eq": "=", "^=": "!=", "~=": "!=", "¬=": "!=", "ne": "!=", "<": "<", "lt": "<", ">": ">"}
COMPARE |= {"gt": ">", "<=": "<=", "le": "<=", "=<": "<=", ">=": ">=", "ge": ">=", "=>": ">="}
STARTS = {"=:": "=", "<=:": "<=", ">=:": ">=", "^=:": "!=", "~=:": "!="}
WITH_FORMATS = {"put", "input", "putn", "putc", "inputn", "inputc"}


class Words:
    """Goes through a list of tokens."""

    def __init__(self, statement: Statement, tokens: list, sql: bool = False):
        self.statement, self.tokens, self.at, self.sql = statement, tokens, 0, sql

    def peek(self, ahead: int = 0) -> str:
        place = self.at + ahead
        if place >= len(self.tokens):
            return ""
        token = self.tokens[place]
        return token.value.lower() if token.kind in ("name", "sign", "call") else ""

    @property
    def token(self) -> Token | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def next(self) -> Token:
        if self.token is None:
            raise Unsupported("The statement ends too early.")
        self.at += 1
        return self.tokens[self.at - 1]

    def take(self, *words: str) -> str:
        if self.peek() in words and self.peek():
            return self.next().value.lower()
        return ""

    def need(self, word: str):
        if not self.take(word):
            found = self.token.value if self.token else "the end"
            raise Unsupported(f"There is {found!r} where {word!r} was expected.")

    def done(self) -> bool:
        return self.at >= len(self.tokens)

    def name(self) -> str:
        if self.token is None or self.token.kind != "name":
            raise Unsupported(f"There is {self.token.value if self.token else 'the end'!r} where a name was expected.")
        return plain_name(self.next().value)

    # --- From the weakest sign to the strongest ---

    def expression(self):
        left = self._and()
        while self.take("or", "|"):
            left = ("or", left, self._and())
        return left

    def _and(self):
        left = self._not() if self.sql else self._compare()
        while self.take("and", "&"):
            left = ("and", left, self._not() if self.sql else self._compare())
        return left

    def _not(self):
        if self.take("not", "^", "~", "¬"):
            return ("not", self._not())
        return self._compare()

    def _compare(self):
        left = self._joined()
        found = None
        while True:
            word, no = self.peek(), False
            if self.sql and word == "is":
                self.next()
                no = bool(self.take("not"))
                if not self.take("null", "missing"):
                    raise Unsupported("IS can only be followed by NULL or MISSING.")
                return ("null", left, no)
            if word in ("not", "^", "~", "¬") and self.peek(1) in ("in", "between", "like", "contains", "?"):
                self.next()
                word, no = self.peek(), True
            if word == "in":
                self.next()
                return self._in(left, no)
            if word == "between":
                self.next()
                low = self._joined()
                self.need("and")
                return ("between", left, low, self._joined(), no)
            if word == "like":
                self.next()
                return ("like", left, self._joined(), no)
            if word in ("contains", "?"):
                self.next()
                return ("has", left, self._joined(), no)
            if word == "=*":
                raise Unsupported("It uses the sounds-like operator, =*, which only SAS has.")
            if word in STARTS:
                self.next()
                new = ("cmp", STARTS[word], left, self._joined(), True)
            elif word in COMPARE or (word == "<>" and self.sql):
                self.next()
                new = ("cmp", "!=" if word == "<>" else COMPARE[word], left, self._joined(), False)
            else:
                return found or left
            found = ("and", found, new) if found else new  # 600 <= score < 720
            left = new[3]

    def _in(self, left, no):
        if self.peek() not in ("(",):
            raise Unsupported("IN with an array isn't converted.")
        self.next()
        if self.sql and self.peek() == "select":
            return ("in", left, ("sub", self._query()), no)
        items = []
        while not self.take(")"):
            low = self._unary()
            if self.take(":"):
                items.append(("range", low, self._unary()))
            else:
                items.append(low)
            self.take(",")
        return ("in", left, items, no)

    def _joined(self):
        left = self._sum()
        while self.take("||", "!!"):
            left = ("bin", "||", left, self._sum())
        return left

    def _sum(self):
        left = self._product()
        while sign := self.take("+", "-"):
            left = ("bin", sign, left, self._product())
        return left

    def _product(self):
        left = self._unary()
        while sign := self.take("*", "/"):
            left = ("bin", sign, left, self._unary())
        return left

    def _unary(self):
        if self.take("-"):
            return ("neg", self._unary())
        if self.take("+"):
            return self._unary()
        if not self.sql and self.take("not", "^", "~", "¬"):
            inside = self._unary()
            if self.peek() in COMPARE or self.peek() in ("in", "between"):
                raise Unsupported(
                    "NOT stands before a comparison without parentheses. SAS applies it to the first part only."
                )
            return ("not", inside)
        if self.peek() in ("<>", "><") and not self.sql:
            raise Unsupported("It uses <> or ><, which mean MAX and MIN in a DATA step.")
        left = self._primary()
        if self.take("**"):
            return ("bin", "**", left, self._unary())
        if self.peek() in ("<>", "><") and not self.sql:
            raise Unsupported("It uses <> or ><, which mean MAX and MIN in a DATA step.")
        return left

    def _query(self):
        """The words up to the closing parenthesis, for the SQL converter."""
        start, depth = self.at, 1
        while depth:
            word = self.peek()
            self.next()
            depth += (word == "(") - (word == ")")
        return self.tokens[start : self.at - 1]

    def _primary(self):
        token = self.next()
        value = token.value
        if token.kind == "number":
            return ("num", value)
        if token.kind == "text":
            return ("text", value.rstrip(" "), token.double)
        if token.kind in ("date", "datetime"):
            return (token.kind, day(value))
        if token.kind in ("time", "hex"):
            raise Unsupported(f"It has {'a time' if token.kind == 'time' else 'text in hexadecimal'}, {value!r}.")
        if token.kind == "call":
            raise Unsupported(f"It uses {value} inside a statement.")
        if value == ".":
            after = self.token
            if after and after.kind == "name" and after.start == token.end and re.fullmatch(r"[A-Za-z_]", after.value):
                return ("miss", self.next().value.lower())
            return ("miss", "")
        if value == "(":
            if self.sql and self.peek() == "select":
                return ("sub", self._query())
            inside = self.expression()
            self.need(")")
            return inside
        if value == "*" and self.sql:
            return ("star", "")
        if token.kind != "name":
            raise Unsupported(f"{value!r} isn't understood here.")
        return self._named(token)

    def _named(self, token):
        name = plain_name(token.value)
        if self.sql and name == "case":
            return self._case()
        if self.sql and name == "calculated":
            return ("calc", self.name())
        if self.sql and name == "exists" and self.peek() == "(":
            self.next()
            return ("exists", self._query())
        if self.sql and name == "distinct":
            return ("distinct", self._joined())
        if self.sql and name == "null":
            return ("miss", "")
        if self.peek() == "." and self.token.start == token.end:
            self.next()
            if self.sql and self.take("*"):
                return ("star", name)
            other = self.name()
            if self.sql:
                return ("col", name, other)
            if name in ("first", "last"):
                return ("edge", name, other)
            raise Unsupported(f"It uses {name}.{other}, a method or column that isn't understood here.")
        if self.peek() == "(" and not (self.sql and name in ("and", "or", "not")):
            self.next()
            return self._call(name)
        if self.peek() in ("{", "["):
            closer = {"{": "}", "[": "]"}[self.next().value]
            index = self.expression()
            self.need(closer)
            return ("elem", name, index)
        return ("var", name)

    def _call(self, name):
        args = []
        while not self.take(")"):
            if self.peek() == "of":
                self.next()
                begin = self.at
                depth = 0
                while not (depth == 0 and self.peek() in (",", ")")):
                    depth += self.peek() in ("(", "{", "[")
                    depth -= self.peek() in (")", "}", "]")
                    self.next()
                args.append(("of", self.statement.raw(self.tokens[begin : self.at]).lower()))
            elif self.peek() == ",":
                args.append(None)  # an argument that is left out, as in compress(x, , 'kd')
            elif name in WITH_FORMATS and len(args) == 1:
                args.append(("format", self._format()))
            else:
                args.append(self.expression())
            if self.peek() != ")":
                self.need(",")
        return ("call", name, args)

    def _format(self) -> str:
        begin = self.at
        while self.peek() != ")":
            self.next()
        return self.statement.raw(self.tokens[begin : self.at]).lower()

    def _case(self):
        what = None if self.peek() == "when" else self.expression()
        pairs, other = [], ("miss", "")
        while self.take("when"):
            condition = self.expression()
            self.need("then")
            pairs.append((condition, self.expression()))
        if self.take("else"):
            other = self.expression()
        self.need("end")
        return ("case", what, pairs, other)


def plain_name(name: str) -> str:
    if "&" in name:
        raise Unsupported(f"It uses {name}, a macro variable that nothing in this file sets before.")
    return name.lower()


def day(value: str) -> str:
    """'01JAN2026'd or '01JAN2026:10:30'dt, the ISO way."""
    found = re.fullmatch(
        r"\s*(\d{1,2})[-/ ]?([a-z]{3})[-/ ]?(\d{4})(?:[: ](\d{1,2}):(\d{2})(?::(\d{2}))?)?\s*", value.lower()
    )
    if not found or found[2] not in MONTHS:
        raise Unsupported(f"The date {value!r} isn't written in full, such as 01JAN2026.")
    made = f"{found[3]}-{MONTHS.index(found[2]) + 1:02d}-{int(found[1]):02d}"
    return made if found[4] is None else f"{made} {int(found[4]):02d}:{found[5]}:{found[6] or '00'}"
