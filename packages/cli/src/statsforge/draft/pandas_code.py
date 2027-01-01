"""Writes SAS expressions as pandas code that gives the same result, or says why it can't."""

import json
import re
from dataclasses import dataclass, replace

from .reading import Unsupported

ATOM, POWER, TIMES, PLUS, AND, OR, COMPARED = range(7)  # how tightly Python holds each together

DATES = re.compile(
    r"(?:date|day|monyy|year|month|qtr|weekdat|worddat|julian|downame|monname|[mdy]{6}|yymm|mmyy|yyq|[be]8601da|nldate)"
    r"[a-z]*\d*\.\d*$"
)
NUMBERS = re.compile(r"(?:comma|dollar|best|percent|z|f|negparen|commax|dollarx)?\d*\.\d*$")
DATE_TEXTS = {
    "mmddyy": {"10": "%m/%d/%Y", "8": "%m/%d/%y"},
    "ddmmyy": {"10": "%d/%m/%Y", "8": "%d/%m/%y"},
    "yymmdd": {"10": "%Y-%m-%d", "8": "%Y%m%d"},
    "date": {"9": "%d%b%Y", "7": "%d%b%y"},
}
SIMPLE = {  # SAS function: code, kind of result, kind of argument
    "upcase": ("{}.str.upper()", "text"),
    "lowcase": ("{}.str.lower()", "text"),
    "strip": ("{}.str.strip()", "text"),
    "trim": ("{}.str.rstrip()", "text"),
    "trimn": ("{}.str.rstrip()", "text"),
    "left": ("{}.str.lstrip()", "text"),
    "length": ("sas.length({})", "num"),
    "abs": ("{}.abs()", "num"),
    "exp": ("np.exp({})", "num"),
    "log": ("sas.log({})", "num"),
    "log10": ("sas.log10({})", "num"),
    "sqrt": ("sas.sqrt({})", "num"),
    "int": ("sas.whole({})", "num"),
    "ceil": ("sas.ceil({})", "num"),
    "floor": ("sas.floor({})", "num"),
    "year": ("{}.dt.year", "num"),
    "month": ("{}.dt.month", "num"),
    "day": ("{}.dt.day", "num"),
    "qtr": ("{}.dt.quarter", "num"),
    "weekday": ("(({}.dt.day_of_week + 1) % 7 + 1)", "num"),
    "datepart": ("{}.dt.normalize()", "date"),
}
ACROSS = {"sum": "sum", "mean": "mean", "min": "min", "max": "max", "n": "n", "nmiss": "nmiss"}
LETTERS = {"d": r"\d", "kd": r"\D", "a": "[A-Za-z]", "ka": "[^A-Za-z]", "s": r"\s"}


@dataclass(frozen=True)
class Code:
    text: str
    kind: str | None = None  # num, text, date, bool, or None if nothing says
    level: int = ATOM
    column: bool = True  # False for a single value

    def inside(self, level: int) -> str:
        """With parentheses where Python would otherwise read it in another way."""
        return f"({self.text})" if self.level > level else self.text


def quoted(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


class Writer:
    """Knows what the names in one DATA step stand for."""

    def __init__(self, table: str = "t", formats=None):
        self.table, self.formats = table, formats or {}
        self.kinds: dict[str, str] = {}
        self.flags: dict[str, str] = {}  # IN=, END= and _N_
        self.arrays: dict[str, list] = {}
        self.fixed: dict[str, float] = {}  # a DO loop's variable while the loop is written out
        self.edges, self.notes = False, []
        self.mask = ""  # the rows that a statement runs on
        self.may_lag = True
        self.split = False  # one statement is written several times, for each element of an array
        self.made, self.early = set(), set()  # columns that the step has made, and ones used before that
        self.seen: dict = {"numbers": [], "text": [], "dates": []}  # columns that have to hold this

    def note(self, text: str):
        if text not in self.notes:
            self.notes.append(text)

    # --- Values -------------------------------------------------------------------------

    def value(self, tree) -> Code:
        return getattr(self, f"_{tree[0]}")(*tree[1:])

    def condition(self, tree) -> Code:
        """As True or False for each row."""
        code = self.value(tree)
        if not code.column:
            raise Unsupported("It tests something that is the same for every row.")
        if code.kind == "bool":
            return code
        if code.kind in ("text", "date"):
            raise Unsupported("It uses text or a date as a condition.")
        return Code(f"sas.true({code.text})", "bool")

    def expect(self, tree, kind: str | None):
        """Python would say that 5 and "5" differ, and go on. SAS changes one of them first."""
        name = {"num": "numbers", "text": "text", "date": "dates"}.get(kind or "")
        if name and tree[0] == "var" and tree[1] not in self.kinds and tree[1] not in self.seen[name]:
            if tree[1] not in self.fixed and tree[1] not in self.flags:
                self.seen[name].append(tree[1])

    def expected(self) -> str:
        return "".join(
            f", {kind}=[{', '.join(map(quoted, sorted(names)))}]" for kind, names in self.seen.items() if names
        )

    def column(self, name: str) -> str:
        return f"{self.table}[{quoted(name)}]"

    def _num(self, text):
        number = float(text)
        return Code(
            str(int(number)) if number.is_integer() and abs(number) < 1e15 else repr(number), "num", column=False
        )

    def _text(self, text, double=False):
        if double and re.search(r"[&%][A-Za-z_]", text):
            raise Unsupported(f"The text {text!r} has a macro or macro variable in it that isn't known.")
        return Code(quoted(text), "text", column=False)

    def _date(self, day):
        return Code(f'pd.Timestamp("{day}")', "date", column=False)

    _datetime = _date

    def _miss(self, letter):
        if letter:
            raise Unsupported(f"It uses the special missing value .{letter.upper()}, and Python has only one kind.")
        return Code("None", None, column=False)

    def _var(self, name):
        if name in self.fixed:
            return self._num(str(self.fixed[name]))
        if name in self.flags:
            return Code(self.flags[name], "num" if name == "_n_" else "bool")
        if name in self.arrays:
            raise Unsupported(f"It uses the array {name} without saying which element.")
        if name.startswith("_") and name.endswith("_"):
            raise Unsupported(f"It uses {name.upper()}.")
        if name not in self.made:
            self.early.add(name)
        return Code(self.column(name), self.kinds.get(name) or ("date" if name in self.seen["dates"] else None))

    def _edge(self, which, name):
        self.edges = True
        return Code(f'edge["{which}.{name}"]', "bool")

    def element(self, name: str, index) -> str:
        """The column behind an array's element, when the program itself says which one it is."""
        if name not in self.arrays:
            raise Unsupported(f"{name} isn't an array in this step.")
        place = self.constant(index)
        if place is None:
            raise Unsupported(f"Which element of the array {name} it uses depends on the data.")
        if not 1 <= place <= len(self.arrays[name]) or place != int(place):
            raise Unsupported(f"The array {name} has no element {place:g}.")
        return self.arrays[name][int(place) - 1]

    def _elem(self, name, index):
        found = self.element(name, index)
        return self._num(found) if isinstance(found, float) else self._var(found)

    def constant(self, tree) -> float | None:
        """Numbers that are known without the data."""
        if tree[0] == "num":
            return float(tree[1])
        if tree[0] == "var":
            return self.fixed.get(tree[1])
        if tree[0] == "neg":
            inner = self.constant(tree[1])
            return None if inner is None else -inner
        if tree[0] == "call" and tree[1] in ("dim", "hbound") and len(tree[2]) == 1 and tree[2][0][0] == "var":
            return float(len(self.arrays[tree[2][0][1]])) if tree[2][0][1] in self.arrays else None
        if tree[0] == "bin" and tree[1] in "+-*/":
            one, two = self.constant(tree[2]), self.constant(tree[3])
            if one is None or two is None or (tree[1] == "/" and not two):
                return None
            return {"+": one + two, "-": one - two, "*": one * two, "/": one / two if two else 0}[tree[1]]
        return None

    # --- Signs --------------------------------------------------------------------------

    def _number(self, tree) -> Code:
        """For arithmetic, where True counts as 1."""
        code = self.value(tree)
        if code.kind == "text":
            raise Unsupported("It calculates with text.")
        if tree[0] == "miss":
            raise Unsupported("It calculates with a missing value.")
        return (
            replace(code, text=f"{code.inside(ATOM)}.astype(int)", kind="num", level=ATOM)
            if code.kind == "bool"
            else code
        )

    def _neg(self, tree):
        code = self._number(tree)
        return Code(f"-{code.inside(ATOM)}", "num", TIMES, code.column)

    def _bin(self, sign, left, right):
        known = self.constant(("bin", sign, left, right))
        if known is not None:
            return self._num(repr(known))
        if sign == "||":
            return self._joined(left, right)
        if sign == "-":  # days between a date and something: that has to be a date as well, or nothing works
            for tree, other in ((left, right), (right, left)):
                if tree[0] in ("date", "datetime"):
                    self.expect(other, "date")
        one, two = self._number(left), self._number(right)
        column = one.column or two.column
        if sign == "**":
            return Code(f"{one.inside(ATOM)} ** {two.inside(ATOM)}", "num", POWER, column)
        if sign in "+-":
            if "date" in (one.kind, two.kind):
                return self._days(sign, one, two)
            return Code(f"{one.inside(PLUS)} {sign} {two.inside(TIMES)}", self._both(one, two), PLUS, column)
        if "date" in (one.kind, two.kind):
            raise Unsupported("It multiplies or divides a date.")
        if sign == "/" and two.column:
            return Code(f"sas.divide({one.text}, {two.text})", "num")
        if sign == "/" and self.constant(right) == 0:
            raise Unsupported("It divides by zero.")
        return Code(f"{one.inside(TIMES)} {sign} {two.inside(ATOM)}", "num", TIMES, column)

    @staticmethod
    def _both(one, two):
        return "num" if "num" in (one.kind, two.kind) else None

    def _days(self, sign, one, two):
        """Dates plus or minus days. Python keeps the days between two dates as a length of time."""
        if one.kind == two.kind == "date" and sign == "-":
            whole = f"({one.inside(PLUS)} - {two.inside(TIMES)})"
            return Code(f"{whole}.dt.days" if one.column or two.column else f"{whole}.days", "num", ATOM, True)
        if one.kind == "date" and two.kind == "num":
            step = f"pd.Timedelta(days={two.text})" if not two.column else f'pd.to_timedelta({two.text}, unit="D")'
            return Code(f"{one.inside(PLUS)} {sign} {step}", "date", PLUS, one.column or two.column)
        if sign == "+" and two.kind == "date" and one.kind == "num":
            return self._days(sign, two, one)
        if sign == "-" and "date" in (one.kind, two.kind) and None in (one.kind, two.kind):
            # The other one has to be a date too. If it's a number, Python stops here.
            whole = f"({one.inside(PLUS)} - {two.inside(TIMES)})"
            return Code(f"{whole}.dt.days", "num")
        raise Unsupported("It calculates with a date in a way that isn't clear without the data.")

    def _joined(self, left, right):
        """||. SAS pads each column to its length, so only trimmed text is the same in Python."""
        parts = []
        for tree in (left, right):
            padded = tree[0] not in ("text", "call") and not (tree[0] == "bin" and tree[1] == "||")
            padded = padded or (tree[0] == "call" and tree[1] not in ("trim", "strip", "cats", "catx", "trimn"))
            if padded and tree is left:
                raise Unsupported("It joins text with ||, and SAS adds spaces up to the column's length first.")
            parts.append(self.value(tree))
        one, two = parts
        if any(part.kind not in ("text", None) for part in parts):
            raise Unsupported("It joins a number to text. SAS adds spaces before the number.")
        whole = [tree[0] == "bin" for tree in (left, right)]  # joined before, so it has no gaps
        pieces = [
            part.text if done or not part.column else f'{part.inside(ATOM)}.fillna("")'
            for part, done in zip(parts, whole, strict=True)
        ]
        return Code(" + ".join(pieces), "text", PLUS, one.column or two.column)

    # --- Conditions -----------------------------------------------------------------------

    def _and(self, left, right):
        return self._logic("&", AND, left, right)

    def _or(self, left, right):
        return self._logic("|", OR, left, right)

    def _logic(self, sign, level, left, right):
        before, self.may_lag = self.may_lag, False
        one, two = self.condition(left), self.condition(right)
        self.may_lag = before
        return Code(f"{one.inside(level)} {sign} {two.inside(level)}", "bool", level)

    def _not(self, tree):
        return Code(f"~{self.condition(tree).inside(ATOM)}", "bool")

    def _cmp(self, sign, left, right, prefix):
        if left[0] == "miss" or right[0] == "miss":
            return self._with_missing(sign, left, right)
        if right[0] == "text" and not right[1].strip() or left[0] == "text" and not left[1].strip():
            return self._with_missing(
                sign, ("miss", "") if left[0] == "text" else left, ("miss", "") if right[0] == "text" else right
            )
        one, two = self.value(left), self.value(right)
        if {one.kind, two.kind} in ({"text", "num"}, {"text", "date"}):
            raise Unsupported("It compares text with a number or a date.")
        if "bool" in (one.kind, two.kind):
            one, two = self._number(left), self._number(right)
        if "date" in (one.kind, two.kind) and "num" in (one.kind, two.kind):
            raise Unsupported("It compares a date with a number of days.")
        if not two.column:
            self.expect(left, two.kind)
        elif not one.column:
            self.expect(right, one.kind)
        if prefix:
            return self._prefix(sign, one, two)
        if not one.column and not two.column:
            raise Unsupported("It compares two things that are the same for every row.")
        if not one.column:  # the column goes first
            one, two = two, one
            sign = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}.get(sign, sign)
        if not two.column and sign in ("=", "!=", ">", ">="):
            # A missing value is never equal to these or more than them, in SAS and in Python.
            return Code(f"{one.inside(PLUS)} {'==' if sign == '=' else sign} {two.inside(PLUS)}", "bool", COMPARED)
        return Code(f'ds.holds({one.text}, "{sign}", {two.text})', "bool")

    def _with_missing(self, sign, left, right):
        """Anything is at least as much as a missing value, and more than it unless it is missing too."""
        if left[0] == "miss":
            left, right = right, left
            sign = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}.get(sign, sign)
        letter = right[1]
        if left[0] == "miss" or (letter and not (letter == "z" and sign in ("<=", ">"))):
            raise Unsupported(f"It uses the special missing value .{letter.upper()}, and Python has only one kind.")
        code = self.value(left)
        if not code.column:
            raise Unsupported("It compares two things that are the same for every row.")
        if sign in ("=", "<="):
            return Code(f"sas.missing({code.text})", "bool")
        if sign in ("!=", ">"):
            return Code(f"~sas.missing({code.text})", "bool")
        raise Unsupported("It asks for less than missing, or at least missing.")

    def _prefix(self, sign, one, two):
        if sign not in ("=", "!=") or two.column or not two.text.startswith('"') or not one.column:
            raise Unsupported("It compares the beginning of a text in a way that isn't converted.")
        no = "~" if sign == "!=" else ""
        return Code(f"{no}{one.inside(ATOM)}.str.startswith({two.text}, na=False)", "bool")

    def _in(self, left, items, no):
        code, found, blank = self.value(left), [], False
        for item in items:
            if item[0] == "range":
                low, high = self.constant(item[1]), self.constant(item[2])
                if low is None or high is None or high - low > 1000:
                    raise Unsupported("It has a range in IN that isn't two plain numbers.")
                found += [self._num(str(place)).text for place in range(int(low), int(high) + 1)]
            elif item[0] == "miss" or (item[0] == "text" and not item[1].strip()):
                self.value(item if item[0] == "miss" else ("text", "", False))
                blank = True
            else:
                part = self.value(item)
                if part.column:
                    raise Unsupported("It has a column inside IN.")
                if code.kind and part.kind and code.kind != part.kind:
                    raise Unsupported("It compares text with a number.")
                found.append(part.text)
        kinds = {item[0] if item[0] != "range" else "num" for item in items} - {"miss"}
        self.expect(left, {"neg": "num"}.get(min(kinds), min(kinds)) if kinds else None)
        made = f"{code.inside(ATOM)}.isin([{', '.join(found)}])"
        if blank:
            made = f"({made} | sas.missing({code.text}))"
        return Code(f"~{made}" if no else made, "bool")

    def _between(self, left, low, high, no):
        both = ("and", ("cmp", ">=", left, low, False), ("cmp", "<=", left, high, False))
        return self._not(both) if no else self.value(both)

    def _null(self, left, no):
        return Code(f"{'~' if no else ''}sas.missing({self.value(left).text})", "bool")

    def _like(self, left, text, no):
        if text[0] != "text" or "_" in text[1]:
            raise Unsupported("It uses LIKE with a pattern that isn't converted.")
        pattern = ".*".join(re.escape(part) for part in text[1].split("%"))
        return Code(
            f"{'~' if no else ''}{self.value(left).inside(ATOM)}.str.fullmatch({quoted(pattern)}, na=False)", "bool"
        )

    def _has(self, left, text, no):
        made = f"{self.value(left).inside(ATOM)}.str.contains({self.value(text).text}, regex=False, na=False)"
        return Code(f"{'~' if no else ''}{made}", "bool")

    # --- Functions ------------------------------------------------------------------------

    def _call(self, name, args):
        if name in self.arrays and len(args) == 1:
            return self._elem(name, args[0])
        if name in SIMPLE and len(args) == 1 and args[0]:
            pattern, kind = SIMPLE[name]
            if name in ("year", "month", "day", "qtr", "weekday", "datepart"):
                self.expect(args[0], "date")
            inner = self.value(args[0]) if kind == "text" or name == "length" else self._number(args[0])
            if not inner.column:
                raise Unsupported(f"{name.upper()} of a single value isn't converted.")
            if (kind == "text" or name == "length") and inner.kind in ("num", "date"):
                raise Unsupported(f"{name.upper()} gets a number. SAS turns it into text with spaces first.")
            return Code(
                pattern.format(
                    inner.inside(ATOM)
                    if pattern.startswith("{}") or "({}" in pattern and "{}." in pattern
                    else inner.text
                ),
                kind,
            )
        if name in ACROSS:
            return self._across(ACROSS[name], args)
        if re.fullmatch(r"(?:lag|dif)\d*", name):
            return self._earlier(name, args)
        handler = getattr(self, f"_f_{name}", None)
        if not handler:
            raise Unsupported(f"The function {name.upper()} isn't converted.")
        try:
            return handler(*args)
        except TypeError:
            raise Unsupported(f"{name.upper()} has {len(args)} arguments here, and that isn't converted.") from None

    def _across(self, name, args):
        parts, column = [], False
        for tree in args:
            if tree[0] == "of":
                parts.append(self._list(tree[1]))
                column = True
                continue
            code = self._number(tree)
            if code.kind == "date":
                raise Unsupported(f"{name.upper()} with dates isn't converted.")
            column |= code.column
            parts.append(code.text)
        if not column:
            raise Unsupported(f"{name.upper()} of single values isn't converted.")
        return Code(f"ds.row_{name}({', '.join(parts)})", "num")

    def _list(self, words: str) -> str:
        """After OF: column lists, or a whole array."""
        names = []
        for word in re.sub(r"\s*(--?)\s*", r"\1", words).split():
            if found := re.fullmatch(r"(\w+)[\[{(]\*[\]})]", word):
                if found[1] not in self.arrays:
                    raise Unsupported(f"{found[1]} isn't an array in this step.")
                names += self.arrays[found[1]]
            elif word in self.arrays:
                names += self.arrays[word]
            else:
                names.append(word)
        if any("&" in name for name in names):
            raise Unsupported("It has a macro variable in a list of columns.")
        return f"{self.table}[ds.columns({self.table}, {', '.join(map(quoted, names))})]"

    def _earlier(self, name, args):
        if self.fixed or self.split:
            raise Unsupported(f"{name.upper()} is in a DO loop or beside an array, and remembers each turn.")
        if len(args) != 1 or not self.may_lag:
            raise Unsupported(f"{name.upper()} runs only on some rows here, and which ones isn't clear.")
        inner = self.value(args[0])
        if not inner.column:
            raise Unsupported(f"{name.upper()} of a single value isn't converted.")
        kind, count = name[:3], name[3:]
        more = (f", {count}" if count and count != "1" else "") + (f", when={self.mask}" if self.mask else "")
        return Code(f"ds.{kind}({inner.text}{more})", inner.kind if kind == "lag" else "num")

    def _f_missing(self, tree):
        code = self.value(tree)
        if not code.column:
            raise Unsupported("MISSING of a single value isn't converted.")
        return Code(f"sas.missing({code.text})", "bool")

    def _f_round(self, tree, unit=("num", "1")):
        size = self.constant(unit)
        if not size or size < 0:
            raise Unsupported("ROUND to a unit that depends on the data isn't converted.")
        return Code(f"ds.round_to({self._number(tree).text}, {self._num(repr(size)).text})", "num")

    def _f_mod(self, tree, by):
        if not self.constant(by):
            raise Unsupported("MOD by something that depends on the data isn't converted.")
        return Code(f"np.fmod({self._number(tree).text}, {self.value(by).text})", "num")

    def _f_coalesce(self, *args):
        codes = [self.value(tree) for tree in args]
        if not codes[0].column:
            raise Unsupported("COALESCE that begins with a single value isn't converted.")
        kinds = {code.kind for code in codes} - {None}
        return Code(f"sas.first({', '.join(code.text for code in codes)})", kinds.pop() if len(kinds) == 1 else None)

    _f_coalescec = _f_coalesce

    def _f_ifn(self, test, yes, no):
        codes = [self.value(yes), self.value(no)]
        kinds = {code.kind for code in codes}
        if kinds - {"num", "text"} or len(kinds) > 1:
            raise Unsupported("IFN or IFC with values of an unclear kind isn't converted.")
        return Code(f"sas.choose({self.condition(test).text}, {codes[0].text}, {codes[1].text})", kinds.pop())

    _f_ifc = _f_ifn

    def _f_substr(self, tree, start, length=None):
        begin, size = self.constant(start), self.constant(length) if length else None
        if begin is None or begin < 1 or (length and not size):
            raise Unsupported("SUBSTR with places that depend on the data isn't converted.")
        code = self.value(tree)
        if code.kind in ("num", "date"):
            raise Unsupported("SUBSTR gets a number. SAS turns it into text with spaces first.")
        end = int(begin - 1 + size) if size else ""
        return Code(f"{code.inside(ATOM)}.str[{int(begin) - 1 or ''}:{end}]", "text")

    def _f_scan(self, tree, place, at=None):
        which = self.constant(place)
        if not which or (at and at[0] != "text"):
            raise Unsupported("SCAN with a place or separators that depend on the data isn't converted.")
        # The reader drops spaces at the end of a text, and here a space can be the separator.
        more = f", {quoted(at[1] or ' ')}" if at else ""
        return Code(f"sas.scan({self.value(tree).text}, {int(which)}{more})", "text")

    def _f_index(self, tree, part):
        if part[0] != "text" or not part[1]:
            raise Unsupported("INDEX or FIND with something else than a plain text isn't converted.")
        return Code(f"sas.index({self.value(tree).text}, {self.value(part).text})", "num")

    _f_find = _f_index

    def _f_compress(self, tree, letters=None, what=None):
        code = self.value(tree)
        if code.kind in ("num", "date"):
            raise Unsupported("COMPRESS gets a number. SAS turns it into text with spaces first.")
        if what:
            pattern = LETTERS.get(what[1].lower()) if what[0] == "text" and not letters else None
            if not pattern:
                raise Unsupported("COMPRESS with these options isn't converted.")
            return Code(f'{code.inside(ATOM)}.str.replace(r"{pattern}", "", regex=True)', "text")
        if letters and letters[0] != "text":
            raise Unsupported("COMPRESS with letters that depend on the data isn't converted.")
        return Code(f"sas.compress({code.text}{f', {quoted(letters[1])}' if letters and letters[1] else ''})", "text")

    def _f_tranwrd(self, tree, old, new):
        if old[0] != "text" or new[0] != "text" or not old[1]:
            raise Unsupported("TRANWRD with something else than plain texts isn't converted.")
        # An empty text is one space in SAS.
        return Code(
            f"{self.value(tree).inside(ATOM)}.str.replace({quoted(old[1])}, {quoted(new[1] or ' ')}, regex=False)",
            "text",
        )

    def _f_cats(self, *args):
        codes = [self.value(tree) for tree in args]
        if any(code.kind == "date" for code in codes):
            raise Unsupported("CATS or CATX with a date isn't converted. SAS joins the number behind it.")
        return Code(f"sas.cats({', '.join(code.text for code in codes)})", "text")

    def _f_catx(self, sep, *args):
        if sep[0] != "text":
            raise Unsupported("CATX with a separator that depends on the data isn't converted.")
        return Code(self._f_cats(*args).text[:-1] + f", sep={quoted(sep[1] or ' ')})", "text")

    def _f_put(self, tree, format_):
        name, code = format_[1].strip(), self.value(tree)
        if "&" in name:
            raise Unsupported("The format of PUT comes from a macro variable.")
        plain = name.rstrip(".")
        if plain in self.formats:
            return Code(f"sas.shown({code.text}, {self.formats[plain]})", "text")
        bare = re.sub(r"\d*\.\d*$", "", name)
        if bare in self.formats:
            return Code(f"sas.shown({code.text}, {self.formats[bare]})", "text")
        if not (DATES.match(name) or NUMBERS.match(name) or re.fullmatch(r"\$(?:char)?\d*\.", name)):
            raise Unsupported(f"The format {name} isn't in this file.")
        if NUMBERS.match(name) and not name.startswith("z"):
            self.note(f"PUT with {name} has no spaces before the number here. In SAS it has, unless you take them out.")
        return Code(f"sas.shown({code.text}, {quoted(name)})", "text")

    def _f_input(self, tree, format_):
        name = format_[1].strip().lstrip("?").strip()
        code = self.value(tree)
        if found := re.fullmatch(r"([a-z]+)(\d+)\.", name):
            if pattern := DATE_TEXTS.get(found[1], {}).get(found[2]):
                return Code(f'pd.to_datetime({code.text}, format="{pattern}", errors="coerce")', "date")
        if re.fullmatch(r"(?:comma|dollar|best|f)?\d*\.", name):
            return Code(f"sas.number({code.text})", "num")
        raise Unsupported(f"INPUT with {name} isn't converted.")

    def _f_mdy(self, month, day, year):
        codes = [self._number(tree) for tree in (month, day, year)]
        if not any(code.column for code in codes):
            known = [self.constant(tree) for tree in (month, day, year)]
            if None in known:
                raise Unsupported("MDY with these values isn't converted.")
            return self._date(f"{int(known[2]):04d}-{int(known[0]):02d}-{int(known[1]):02d}")
        return Code(f"sas.mdy({', '.join(code.text for code in codes)})", "date")

    def _f_today(self):
        self.note("It uses today's date, so a comparison with an older SAS result can differ.")
        return Code("pd.Timestamp.today().normalize()", "date", column=False)

    _f_date = _f_today

    def _interval(self, tree) -> str:
        if tree[0] != "text" or tree[1].lower() not in ("day", "week", "month", "qtr", "quarter", "semiyear", "year"):
            raise Unsupported("INTCK or INTNX with this interval isn't converted.")
        return quoted(tree[1].lower())

    def _f_intck(self, interval, start, end):
        self.expect(start, "date")
        self.expect(end, "date")
        codes = self.value(start), self.value(end)
        if not any(code.column for code in codes):
            raise Unsupported("INTCK of two single dates isn't converted.")
        return Code(f"sas.intck({self._interval(interval)}, {codes[0].text}, {codes[1].text})", "num")

    def _f_intnx(self, interval, start, count, place=None):
        if place and place[0] != "text":
            raise Unsupported("INTNX with an alignment that depends on the data isn't converted.")
        self.expect(start, "date")
        codes = self.value(start), self._number(count)
        if not any(code.column for code in codes):
            raise Unsupported("INTNX of a single date isn't converted.")
        more = f", {quoted(place[1].lower())}" if place else ""
        return Code(f"ds.intnx({self._interval(interval)}, {codes[0].text}, {codes[1].text}{more})", "date")

    def _f_dim(self, tree):
        known = self.constant(("call", "dim", [tree]))
        if known is None:
            raise Unsupported("DIM of something that isn't an array.")
        return self._num(repr(known))

    def _star(self, *_):
        raise Unsupported("There is a * where a value was expected.")
