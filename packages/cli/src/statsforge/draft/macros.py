"""Does what SAS's macro language does, as far as the program alone says what comes out.

Macros write SAS code. So they are carried out here, and what they write is converted like any other code. What depends
on the data, the system or other files stays as it is, and the step around it is marked for a person.
"""

import re
from bisect import bisect_right
from dataclasses import dataclass, field

from .reading import Unsupported

PIECE = re.compile(
    r"""(?P<comment>/\*.*?\*/|%\*[^;]*;)
    |(?P<single>'(?:[^']|'')*')
    |(?P<double>"(?:[^"]|"")*")
    |(?P<word>%[A-Za-z_]\w*)
    |(?P<variable>&+[A-Za-z_]\w*\.?(?:&+\w+\.?|\w)*)
    |(?P<end>;)
    |(?P<open>\()|(?P<close>\))
    |(?P<plain>[^%&'"/;()]+|.)""",
    re.X | re.S,
)
# What gives a macro variable its value while the program runs: INTO in PROC SQL, and CALL SYMPUT.
SETS = re.compile(r"""\binto\s*:\s*(\w+)|[,-]\s*:\s*(\w+)|\bsymputx?\s*\(\s*(?:['"]\s*(\w+)\s*['"]\s*,)?""", re.I)
VARIABLE = re.compile(r"(&+)([A-Za-z_]\w*)\.?")
QUOTING = {"str", "nrstr", "quote", "nrquote", "bquote", "nrbquote", "superq", "unquote"}
TURNS, MOST = 500, 600_000  # of one loop, and letters in all


class CantTell(Unsupported):
    """What a macro writes isn't clear from the program alone."""


@dataclass
class Macro:
    name: str
    parameters: dict  # with None where there is no default
    named: set
    body: str
    line: int


@dataclass
class Written:
    """The code without macros, and where each part of it comes from."""

    code: str
    places: list  # (offset, line in the program, macro call it comes from)
    refused: dict = field(default_factory=dict)  # (line, macro) -> why
    values: dict = field(default_factory=dict)  # what %LET sets outside of macros
    unknown: list = field(default_factory=list)  # (line, macro) that isn't in this file
    macros: dict = field(default_factory=dict)
    calls: dict = field(default_factory=dict)  # macro -> how often it was carried out

    def place(self, offset: int) -> tuple:
        _, line, call = self.places[max(bisect_right([place[0] for place in self.places], offset) - 1, 0)]
        begin = self.places[max(bisect_right([place[0] for place in self.places], offset) - 1, 0)][0]
        return line + self.code.count("\n", begin, offset), call


def carry_out(code: str) -> Written:
    made = _Macros()
    made.run(code, 1)
    made.result.code = "".join(made.parts)
    made.result.values = {name: value for name, value in made.scopes[0].items() if value is not None}
    made.result.macros = made.macros
    return made.result


class _Macros:
    def __init__(self):
        self.parts, self.size = [], 0
        self.result = Written("", [(0, 1, "")])
        self.scopes: list = [{}]  # a variable with the value None is one that can't be known
        self.macros: dict = {}
        self.calls: list = []
        self.statement = ""  # the one that is being written

    # --- Writing ---

    def write(self, text: str, line: int):
        if not text:
            return
        self.result.places.append((self.size, line, self.calls[0] if self.calls else ""))
        self.parts.append(text)
        self.size += len(text)
        if self.size > MOST:
            raise CantTell("The macros write too much code.")
        self.statement += text
        if text.rstrip().endswith(";"):
            for found in SETS.finditer(self.statement):
                several = found.group().startswith("-")  # :name1 - :name9
                self.forget(None if several else next(filter(None, found.groups()), None))
            self.statement = ""

    def forget(self, name):
        """The program sets this variable while it runs, or any variable if there's no name."""
        for scope in self.scopes:
            for known in list(scope) if name is None else [name.lower()]:
                if known in scope or scope is self.scopes[0]:
                    scope[known] = None

    # --- Variables ---

    def find(self, name: str):
        for scope in reversed(self.scopes):
            if name.lower() in scope:
                return scope[name.lower()]
        return None

    def set(self, name: str, value):
        for scope in reversed(self.scopes):
            if name.lower() in scope:
                scope[name.lower()] = value
                return
        self.scopes[-1][name.lower()] = value

    def resolve(self, text: str) -> str:
        """Puts the values of variables in. Text with one that isn't known stays as it is."""
        found = text
        for _ in range(20):
            if "&" not in found:
                return found
            missing = []

            def value(match, missing=missing):
                half, odd = divmod(len(match[1]), 2)  # two become one, for the next round
                if not odd:
                    return "&" * half + match[0][len(match[1]) :]
                known = self.find(match[2])
                if known is None:
                    missing.append(match[2])
                    return match[0]
                return "&" * half + known

            made = VARIABLE.sub(value, found)
            if missing:
                return text
            if made == found:
                return found
            found = made
        return text

    def value(self, text: str) -> str:
        """Resolves variables and macro functions, or stops."""
        made, place = [], 0
        while place < len(text):
            match = PIECE.match(text, place)
            place = match.end()
            if match["comment"]:
                continue
            if match["word"]:
                name = match["word"][1:].lower()
                inner, place = _bracket(text, place)
                made.append(self.function(name, inner))
            elif match["single"]:
                made.append(match.group())
            else:
                made.append(self.resolve(match.group()))
        found = "".join(made)
        if left := re.search(r"&\w+", re.sub(r"'[^']*'", "", found)):
            raise CantTell(f"It depends on {left[0]}, which this program doesn't set to a plain value before.")
        return found

    def function(self, name: str, inner) -> str:
        if inner is None or name not in {*QUOTING, *FUNCTIONS}:
            if name in self.macros:
                raise CantTell(f"It uses the result of the macro %{name} as a value.")
            raise CantTell(f"It depends on %{name}.")
        if name in QUOTING:
            return inner if name == "nrstr" else self.value(inner)
        args = [self.value(part).strip() for part in _split(inner)]
        try:
            return FUNCTIONS[name](*args)
        except (TypeError, ValueError, IndexError):
            raise CantTell(f"It uses %{name} in a way that isn't understood.") from None

    def test(self, text: str) -> bool:
        found = whole_number(self.value(text))
        if not found.lstrip("-").isdigit():
            raise CantTell("It has an %IF that isn't a test.")
        return found != "0"

    # --- Code ---

    def run(self, text: str, line: int):
        place, fresh = 0, True
        while place < len(text):
            here = line + text.count("\n", 0, place)
            if fresh and (match := re.compile(r"(\s*)(\*[^;]*;)").match(text, place)):
                place = match.end()
                self.write(" ", here)
                continue
            data = re.compile(r"\s*(?:datalines|cards|lines)\s*;.*?^[^\n]*;", re.I | re.S | re.M)
            if fresh and (match := data.match(text, place)):
                self.write(match.group(), here)
                place = match.end()
                continue
            match = PIECE.match(text, place)
            place = match.end()
            if match["word"]:
                place = self.word(text, match, here)
                fresh = text[place - 1 : place] == ";"
                continue
            if match["comment"]:
                self.write(" " if match["comment"].startswith("%") else match["comment"], here)
                continue
            if match["double"] or match["variable"]:
                found = self.resolve(match.group())
                self.write(found, here)
                fresh = found.rstrip().endswith(";") and not match["double"]
                continue
            self.write(match.group(), here)
            if match.group().strip():
                fresh = match.group() == ";"

    def word(self, text: str, match, here: int) -> int:
        """Goes on after a word with %. Gives the place after it."""
        name, place = match["word"][1:].lower(), match.end()
        if name == "macro":
            return self.define(text, place, here)
        if name == "let":
            end = _statement(text, place)
            variable, _, value = text[place : end - 1].partition("=")
            variable = self.resolve(variable).strip()
            try:
                known = self.value(value).strip()
            except CantTell:
                known = None
            if re.fullmatch(r"[A-Za-z_]\w*", variable):
                self.set(variable, known)
            else:
                self.forget(None)
            return end
        if name in ("put", "global", "local", "symdel"):
            end = _statement(text, place)
            for one in (
                re.findall(r"[A-Za-z_]\w*", self.resolve(text[place:end])) if name in ("global", "local") else ()
            ):
                (self.scopes[0] if name == "global" else self.scopes[-1]).setdefault(one.lower(), "")
            return end
        if name == "if":
            return self.choose(text, place, here)
        if name == "do":
            return self.repeat(text, place, here)
        if name in (
            "end",
            "else",
            "then",
            "to",
            "by",
            "goto",
            "return",
            "abort",
            "while",
            "until",
            "window",
            "display",
        ):
            raise CantTell(f"It uses %{name.upper()} in a way that isn't understood.")
        if name in self.macros:
            return self.call(text, place, name, here)
        if name in QUOTING or name in FUNCTIONS:
            inner, end = _bracket(text, place)
            try:
                self.write(self.function(name, inner), here)
                return end
            except CantTell:
                self.write(match["word"], here)
                return place
        if name not in ("include", "inc", "sysfunc", "qsysfunc", "sysexec", "mend"):
            self.result.unknown.append((here, name))
        self.write(match["word"], here)
        return place

    def define(self, text: str, place: int, here: int) -> int:
        end = _statement(text, place)
        head = re.fullmatch(r"\s*([A-Za-z_]\w*)\s*(\(.*\))?\s*(?:/.*)?", text[place : end - 1], re.S)
        depth, at = 1, end
        while depth:
            if at >= len(text):
                raise CantTell("A %MACRO has no %MEND.")
            match = PIECE.match(text, at)
            at = match.end()
            if match["word"]:
                depth += (match["word"].lower() == "%macro") - (match["word"].lower() == "%mend")
        after = _statement(text, at)
        if not head:
            return after
        parameters, named = {}, set()
        for part in _split(_bracket(head[2], 0)[0]) if head[2] else ():
            part = re.sub(r"/\*.*?\*/", "", part, flags=re.S)
            name, equals, default = part.partition("=")
            if name.strip():
                parameters[name.strip().lower()] = default.strip() if equals else None
                if equals:
                    named.add(name.strip().lower())
        body = text[end : match.start()]
        self.macros[head[1].lower()] = Macro(
            head[1].lower(), parameters, named, body, here + text.count("\n", place, end)
        )
        return after

    def call(self, text: str, place: int, name: str, here: int) -> int:
        macro = self.macros[name]
        inner, end = _bracket(text, place) if macro.parameters or re.match(r"\s*\(", text[place:]) else (None, place)
        written = f"%{name}" + (f"({' '.join(inner.split())})" if inner else "")
        kept = len(self.parts), self.size, len(self.result.places), [dict(scope) for scope in self.scopes]
        outer, turns = list(self.calls), dict(self.result.calls)
        try:
            if len(self.scopes) > 20:
                raise CantTell(f"%{name} calls itself.")
            values, order = {key: default or "" for key, default in macro.parameters.items()}, list(macro.parameters)
            for position, part in enumerate(_split(inner) if inner else ()):
                key, equals, value = part.partition("=")
                if equals and re.fullmatch(r"\s*[A-Za-z_]\w*\s*", key):
                    if key.strip().lower() not in values:
                        raise CantTell(f"%{name} has no parameter {key.strip()}.")
                    values[key.strip().lower()] = self.value(value).strip()
                elif part.strip():
                    if position >= len(order) or order[position] in macro.named:
                        raise CantTell(f"The call of %{name} has more values than the macro has parameters.")
                    values[order[position]] = self.value(part).strip()
            self.scopes.append(values)
            self.calls.append(f"{written} on line {here}")
            self.run(macro.body, macro.line)
            self.scopes.pop()
            self.result.calls[name] = self.result.calls.get(name, 0) + 1
        except CantTell as error:
            del self.parts[kept[0] :]
            del self.result.places[kept[2] :]
            self.size, self.scopes, self.result.calls = kept[1], kept[3], turns
            self.calls = outer
            if outer:
                raise  # the outermost call is the one to mark
            self.result.refused[(here, name)] = str(error)
            self.forget_from(macro, set())
            self.write(text[match_start(text, place) : end], here)
            return end
        self.calls = outer
        return end

    def forget_from(self, macro: Macro, seen: set):
        """A macro that wasn't carried out can still have set variables."""
        if macro.name in seen:
            return
        seen.add(macro.name)
        for found in re.findall(r"%let\s+(\w+)|into\s*:\s*(\w+)|symputx?\s*\(\s*['\"](\w+)", macro.body, re.I):
            self.forget(next(filter(None, found)))
        for name in re.findall(r"%(\w+)", macro.body):
            if name.lower() in self.macros:
                self.forget_from(self.macros[name.lower()], seen)

    # --- %IF and %DO ---

    def choose(self, text: str, place: int, here: int) -> int:
        then = _word(text, place, "%then")
        test = text[place : then[0]]
        begin, stop, after = _action(text, then[1])
        other = re.compile(r"(?:\s|/\*.*?\*/|%\*[^;]*;)*%else\b", re.I | re.S).match(text, after)
        first = begin, stop
        second = None
        if other:
            *second, after = _action(text, other.end())
        chosen = first if self.test(test) else second
        if chosen:
            self.run(text[chosen[0] : chosen[1]], here + text.count("\n", place, chosen[0]))
        return after

    def repeat(self, text: str, place: int, here: int) -> int:
        end = _statement(text, place)
        head, (stop, after) = text[place : end - 1].strip(), _block(text, end)
        body, line = text[end:stop], here + text.count("\n", place, end)
        if not head:
            self.run(body, line)
            return after
        if found := re.fullmatch(r"%(while|until)\s*\((.*)\)", head, re.I | re.S):
            for _ in range(TURNS):
                if found[1].lower() == "while" and not self.test(found[2]):
                    return after
                self.run(body, line)
                if found[1].lower() == "until" and self.test(found[2]):
                    return after
            raise CantTell(f"A %DO loop has more than {TURNS} turns.")
        found = re.fullmatch(r"(\w+)\s*=(.*?)%to\b(.*?)(?:%by\b(.*))?", head, re.I | re.S)
        if not found:
            raise CantTell("It has a %DO that isn't understood.")
        try:
            low, high, step = (int(whole_number(self.value(part or "1"))) for part in found.groups()[1:])
        except ValueError:
            raise CantTell("It has a %DO loop without plain whole numbers.") from None
        if not step or abs((high - low) // step) > TURNS:
            raise CantTell(f"A %DO loop has more than {TURNS} turns.")
        number = low
        while number <= high if step > 0 else number >= high:
            self.set(found[1], str(number))
            self.run(body, line)
            number += step
        self.set(found[1], str(number))
        return after


def match_start(text: str, place: int) -> int:
    return text.rindex("%", 0, place)


def _bracket(text: str, place: int) -> tuple:
    """What is between the parentheses that begin here, and the place after them. None if there are none."""
    start = re.compile(r"\s*\(").match(text, place)
    if not start:
        return None, place
    depth, at = 1, start.end()
    while depth:
        if at >= len(text):
            raise CantTell("A parenthesis has no end.")
        match = PIECE.match(text, at)
        depth += bool(match["open"]) - bool(match["close"])
        at = match.end()
    return text[start.end() : at - 1], at


def _split(text: str) -> list:
    """At commas that aren't in parentheses or quotes."""
    parts, depth, place = [""], 0, 0
    while place < len(text):
        match = PIECE.match(text, place)
        place = match.end()
        depth += bool(match["open"]) - bool(match["close"])
        if match["plain"] and not depth:
            first, *more = match.group().split(",")
            parts[-1] += first
            parts += more
        else:
            parts[-1] += match.group()
    return parts


def _statement(text: str, place: int) -> int:
    """The place after the next semicolon."""
    while place < len(text):
        match = PIECE.match(text, place)
        place = match.end()
        if match["end"]:
            return place
    return len(text) + 1


def _word(text: str, place: int, word: str) -> tuple:
    while place < len(text):
        match = PIECE.match(text, place)
        place = match.end()
        if match["word"] and match["word"].lower() == word:
            return match.start(), place
    raise CantTell(f"An %IF has no {word.upper()}.")


def _block(text: str, place: int) -> tuple:
    """Where the %END of a %DO begins, and the place after its semicolon."""
    depth = 1
    while place < len(text):
        match = PIECE.match(text, place)
        place = match.end()
        if match["word"]:
            depth += (match["word"].lower() == "%do") - (match["word"].lower() == "%end")
            if not depth:
                after = re.compile(r"\s*;").match(text, place)
                return match.start(), after.end() if after else place
    raise CantTell("A %DO has no %END.")


def _action(text: str, place: int) -> tuple:
    """What comes after %THEN or %ELSE: where it begins and ends, and where the program goes on."""
    begin = re.compile(r"(?:\s|/\*.*?\*/)*").match(text, place).end()
    if re.compile(r"%do\b", re.I).match(text, begin):
        _, after = _block(text, _statement(text, begin))
        return begin, after, after
    if re.compile(r"%if\b", re.I).match(text, begin):
        then = _word(text, begin, "%then")
        *_, after = _action(text, then[1])
        while other := re.compile(r"\s*%else\b", re.I).match(text, after):
            *_, after = _action(text, other.end())
        return begin, after, after
    after = _statement(text, begin)
    return begin, after, after


# --- %EVAL ---

PARTS = re.compile(r"\s*(<=|>=|\^=|~=|[-+*/()<>=|&^~]|[^\s\-+*/()<>=|&^~]+)")
SAME = {
    "eq": "=",
    "ne": "!=",
    "^=": "!=",
    "~=": "!=",
    "lt": "<",
    "gt": ">",
    "le": "<=",
    "ge": ">=",
    "and": "&",
    "or": "|",
}
SAME |= {"not": "^", "~": "^"}


def whole_number(text: str) -> str:
    """%EVAL: whole numbers, and comparisons of text."""
    words = [SAME.get(word.lower(), word) for word in PARTS.findall(text)]
    place = 0

    def peek():
        return words[place] if place < len(words) else ""

    def next_():
        nonlocal place
        place += 1
        return words[place - 1]

    def either():
        left = both()
        while peek() == "|":
            next_()
            right = both()
            left = str(int(left != "0" or right != "0"))
        return left

    def both():
        left = turned()
        while peek() == "&":
            next_()
            right = turned()
            left = str(int(left != "0" and right != "0"))
        return left

    def turned():
        if peek() == "^":
            next_()
            return str(int(turned() == "0"))
        left = added()
        while peek() in ("=", "!=", "<", ">", "<=", ">="):
            sign, right = next_(), added()
            one, two = (int(left), int(right)) if _whole(left) and _whole(right) else (left, right)
            if any(re.fullmatch(r"-?\d*\.\d*", str(part)) for part in (one, two)):
                raise CantTell("It compares numbers with decimals, which %IF and %EVAL take as text.")
            tests = {
                "=": one == two,
                "!=": one != two,
                "<": one < two,
                ">": one > two,
                "<=": one <= two,
                ">=": one >= two,
            }
            left = str(int(tests[sign]))
        return left

    def added():
        left = times()
        while peek() in ("+", "-"):
            sign, right = next_(), times()
            left = str(_int(left) + _int(right) if sign == "+" else _int(left) - _int(right))
        return left

    def times():
        left = single()
        while peek() in ("*", "/"):
            sign, right = next_(), single()
            if sign == "/" and not _int(right):
                raise CantTell("It divides by zero.")
            left = str(_int(left) * _int(right) if sign == "*" else int(_int(left) / _int(right)))
        return left

    def single():
        if peek() == "(":
            next_()
            inside = either()
            if peek() != ")":
                raise CantTell("It has an %IF or %EVAL that isn't understood.")
            next_()
            return inside
        if peek() in ("-", "+"):
            sign = next_()
            return str(-_int(single())) if sign == "-" else single()
        found = []
        while peek() and not re.fullmatch(r"<=|>=|!=|[-+*/()<>=|&^]", peek()):
            found.append(next_())
        if any(word.lower() in ("in", "#") for word in found):
            raise CantTell("It uses IN in an %IF.")
        return " ".join(found)

    made = either()
    if place < len(words):
        raise CantTell("It has an %IF or %EVAL that isn't understood.")
    return made


def _whole(text: str) -> bool:
    return bool(re.fullmatch(r"-?\d+", text))


def _int(text: str) -> int:
    if not _whole(text):
        raise CantTell(f"It calculates with {text!r} in a macro, which isn't a whole number.")
    return int(text)


def _scan(text, place, at=" !$%&()*+,-./;<^|"):
    words = [word for word in re.split(f"[{re.escape(at or ' ')}]+", text) if word]
    number = int(whole_number(place))
    return words[number - 1 if number > 0 else number] if 0 < abs(number) <= len(words) else ""


def _substr(text, start, length=None):
    begin = int(whole_number(start)) - 1
    if begin < 0:
        raise ValueError
    return text[begin : begin + int(whole_number(length)) if length else None]


FUNCTIONS = {
    "upcase": str.upper,
    "qupcase": str.upper,
    "lowcase": str.lower,
    "eval": whole_number,
    "length": lambda text="": str(len(text)),
    "index": lambda text, part: str(text.find(part) + 1),
    "scan": _scan,
    "qscan": _scan,
    "substr": _substr,
    "qsubstr": _substr,
    "trim": str.strip,
    "left": str.strip,
}
