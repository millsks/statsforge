"""Writes PROC steps with the helpers that do the same."""

import re

from . import sql
from .data_step import Dataset, column_list, dataset, names_list, names_of, source, where
from .pandas_code import quoted
from .reading import Step, Unsupported, Words

STATS = set(
    "n nmiss sum mean std stddev stderr var cv min max range median mode p1 p5 p10 p25 p50 p75 p90 p95 p99 q1 q3 "
    "qrange skewness kurtosis uss css t probt prt clm lclm uclm".split()
)
OUTPUT_STATS = STATS - {"clm", "t", "probt", "prt"}
QUIET = {"title", "footnote", "ods", "options", "label", "run", "quit", "format"}
# Statements that only change how something looks. The numbers stay the same.
LOOKS = {"histogram", "qqplot", "probplot", "inset", "plot"}


class Proc:
    """One PROC step: the options of its first statement, and its other statements by name."""

    def __init__(self, step: Step, names, formats: dict, title: str, notes: list):
        self.step, self.names, self.formats, self.title, self.notes = step, names, formats, title, notes
        self.code: list = []
        words = Words(step.statements[0], step.statements[0].tokens[2:])
        self.options = self._options(words)
        self.rest: dict = {}
        for one in step.statements[1:]:
            self.rest.setdefault(one.first, []).append(one)

    def convert(self) -> list:
        handler = getattr(self, f"_{self.step.name}", None)
        if not handler:
            raise Unsupported(f"PROC {self.step.name.upper()} isn't converted.")
        handler()
        return self.code

    # --- What every PROC has ---

    def add(self, line: str):
        self.code.append(line)

    def _options(self, words: Words, stop: str = "") -> dict:
        found = {}
        while not words.done() and words.peek() != (stop or None):
            token = words.next()
            name = token.value.lower()
            if token.kind != "name":
                raise Unsupported(f"{token.value!r} isn't understood in the PROC statement.")
            if words.peek() == "(" and words.peek(1) != "where":  # such as plots(only)
                _skip(words)
            if not words.take("="):
                found[name] = True
                continue
            if name in ("data", "out", "base", "outest", "outstat", "dupout", "new", "cntlout", "cntlin"):
                found[name] = dataset(words)
            elif words.take("("):
                words.at -= 1
                found[name] = _skip(words)
            else:
                found[name] = words.next().value
        return found

    def allow(self, *known, statements=()):
        """Anything else could change the result."""
        for name in self.options:
            if name not in known:
                raise Unsupported(f"The option {name.upper()} of PROC {self.step.name.upper()} isn't converted.")
        for name, found in self.rest.items():
            plain = re.sub(r"\d+$", "", name)
            if name not in statements and plain not in QUIET:
                raise Unsupported(
                    f"The statement {name.upper() or '?'} of PROC {self.step.name.upper()} isn't converted."
                )
            if plain == "ods" and re.search(r"\boutput\b", found[0].raw().lower()):
                raise Unsupported("ODS OUTPUT saves a printed table as a dataset.")

    def words(self, name: str) -> str:
        """The rest of a statement, in small letters. Empty if the step doesn't have it."""
        found = self.rest.get(name, [])
        if len(found) > 1:
            raise Unsupported(f"It has the statement {name.upper()} more than once.")
        return found[0].raw(found[0].tokens[1:]).lower() if found else ""

    def data(self) -> str:
        item = self.options.get("data") or Dataset("_last_")
        code = source(self.names, item, self.formats)
        if found := self.rest.get("where"):
            words = Words(found[0], found[0].tokens[1:])
            code = where(code, words.expression(), self.formats)
            if len(found) > 1 or not words.done():
                raise Unsupported("The WHERE statement isn't understood.")
        return code

    def column_formats(self, *columns) -> dict:
        """Formats in this step that decide which rows are one group."""
        found = {}
        for one in self.rest.get("format", ()):
            waiting = []
            for word in one.raw(one.tokens[1:]).lower().split():
                if re.search(r"\.\d*$", word):
                    bare = re.sub(r"\d*\.\d*$", "", word)
                    known = self.formats.get(word.rstrip("."), self.formats.get(bare))
                    if not known and not re.fullmatch(
                        r"\$?(?:date|monyy|year|month|qtr|comma|dollar|best|percent|z|f|mmddyy|yymmdd|ddmmyy|char)?\d*\.\d*",
                        word,
                    ):
                        if set(waiting) & set(columns):
                            raise Unsupported(f"The format {word} isn't in this file.")
                        known = ""
                    if known != "":
                        found |= {name: known or quoted(word) for name in waiting}
                    waiting = []
                else:
                    waiting.append(word)
        return {name: code for name, code in found.items() if name in columns}

    def show(self, code: str):
        self.add(f"sas.show({code}{f', {quoted(self.title)}' if self.title else ''})")

    def out(self, name="out") -> str:
        item = self.options[name]
        if item.options:
            raise Unsupported(f"The dataset in {name.upper()}= has options that aren't converted.")
        return self.names.write(item.name)

    # --- Tables ---

    def _sort(self):
        self.allow("data", "out", "nodupkey", "force", "equals", "tagsort", "threads", statements=("by", "where"))
        found, down, next_down = [], [], False
        for word in self.words("by").split():
            if word == "descending":
                next_down = True
                continue
            if "&" in word or not re.fullmatch(r"\w+", word):
                raise Unsupported("The list of columns in BY isn't understood.")
            found.append(word)
            down += [word] if next_down else []
            next_down = False
        if not found:
            raise Unsupported("It has no BY statement.")
        code = self.data()
        if "out" not in self.options and ("where" in self.rest or self.options.get("data", Dataset("")).options):
            raise Unsupported("It sorts a part of a table and replaces the whole table with it.")
        more = f", descending={names_list(down)}" if down else ""
        more += ", nodupkey=True" if "nodupkey" in self.options else ""
        target = (
            self.out() if "out" in self.options else self.names.write(self.options.get("data", Dataset("_last_")).name)
        )
        self.add(f"{target} = ds.sort({code}, {names_of(found)}{more})")

    def _print(self):
        looks = (
            "data",
            "noobs",
            "label",
            "split",
            "n",
            "obs",
            "double",
            "width",
            "round",
            "heading",
            "style",
            "rows",
            "l",
        )
        self.allow(*looks, statements=("var", "id", "where"))
        code = self.data()
        columns = [*column_list(self.words("id")), *column_list(self.words("var"))] if "var" in self.rest else []
        if columns:
            inside = ", ".join(map(quoted, columns))
            plain = all(re.fullmatch(r"\w+", name) for name in columns)
            code = f"{code}[[{inside}]]" if plain else f"sas.table({code}, keep=[{inside}])"
        self.show(code)

    def _contents(self):
        self.allow("data", "varnum", "short", "order", "details", statements=())
        self.show(f'{self.data()}.dtypes.rename_axis("column").reset_index(name="type")')

    def _append(self):
        self.allow("base", "data", "new", "force", "nowarn", statements=())
        base, data = self.options.get("base"), self.options.get("data") or self.options.get("new")
        if not base or not data or base.options:
            raise Unsupported("It doesn't say which two tables to put together.")
        code = source(self.names, data, self.formats)
        now = self.names.read(base.name)
        self.add(f"{self.names.write(base.name)} = sas.append({now}, {code})")
        self.notes.append("If the first table doesn't exist yet, SAS makes it. This draft expects it.")

    def _datasets(self):
        self.allow("library", "lib", "nolist", "nowarn", "kill", "memtype", "mt", statements=("delete",))
        self.add("# Nothing to delete. A table is gone when this function ends.")

    def _transpose(self):
        self.allow("data", "out", "prefix", "name", statements=("var", "by", "id"))
        if "out" not in self.options or "var" not in self.rest:
            raise Unsupported("Without OUT= or VAR, what it makes depends on the data.")
        ids = column_list(self.words("id"))
        if len(ids) > 1 or "descending" in self.words("by") or "notsorted" in self.words("by"):
            raise Unsupported("It has several ID columns, or BY with an option.")
        columns = column_list(self.words("var"))
        given = names_list(columns)
        if not all(re.fullmatch(r"\w+", name) for name in columns):
            raise Unsupported("VAR has a list of columns that depends on the data.")
        more = f", by={names_list(column_list(self.words('by')))}" if "by" in self.rest else ""
        more += f", id_={quoted(ids[0])}" if ids else ""
        more += f", prefix={quoted(self.options['prefix'].lower())}" if "prefix" in self.options else ""
        more += f", name={quoted(self.options['name'].lower())}" if "name" in self.options else ""
        code = self.data()
        self.add(f"{self.out()} = sas.transpose({code}, {given}{more})")
        self.notes.append("SAS adds the column _LABEL_ if the columns have labels. There is none here.")

    # --- Statistics ---

    def _means(self):
        stats = [name for name in self.options if name in STATS]
        known = (
            "data",
            "maxdec",
            "nway",
            "noprint",
            "print",
            "missing",
            "alpha",
            "fw",
            "nonobs",
            "nolabels",
            "threads",
        )
        self.allow(*known, *stats, statements=("var", "class", "by", "where", "output"))
        for name in ("maxdec", "alpha"):
            if not re.fullmatch(r"\d*\.?\d+", str(self.options.get(name, "0"))):
                raise Unsupported(f"{name.upper()}= isn't a number.")
        if "/" in self.words("class") or "/" in self.words("var"):
            raise Unsupported("CLASS or VAR has options that aren't converted.")
        columns, groups, by = (column_list(self.words(name)) for name in ("var", "class", "by"))
        if groups and by:
            raise Unsupported("It has both CLASS and BY.")
        code = self.data()
        silent = "noprint" in self.options or (self.step.name == "summary" and "print" not in self.options)
        formats = self.column_formats(*groups, *by)
        shared = ", missing=True" if "missing" in self.options or by else ""
        shared += f", formats={_code_pairs(formats)}" if formats else ""
        if not silent:
            parts = [code, names_list(columns) if columns else "None"]
            if groups or by:
                parts.append(names_list(groups or by))
            text = ", ".join(parts) + (f", statistics={names_list(stats)}" if stats else "")
            text += f", maxdec={self.options['maxdec']}" if "maxdec" in self.options else ""
            text += f", alpha={self.options['alpha']}" if "alpha" in self.options else ""
            self.show(f"proc.means({text}{shared})")
        for one in self.rest.get("output", ()):
            if formats:
                raise Unsupported(
                    "It groups by a format, and saves the result. SAS keeps the first value of each group."
                )
            if groups and "nway" not in self.options:
                raise Unsupported("It saves totals for every combination of its groups, because it has no NWAY.")
            self._output(one, code, columns, groups or by, by, shared)

    _summary = _means

    def _output(self, one, code, columns, groups, by, shared):
        words = Words(one, one.tokens[1:])
        target, wanted, autoname = None, {}, False
        while not words.done():
            if words.take("/"):
                while not words.done():
                    option = words.name()
                    if option != "autoname":
                        raise Unsupported(f"The OUTPUT option {option.upper()} isn't converted.")
                    autoname = True
                break
            name = words.name()
            if name == "out":
                words.need("=")
                target = dataset(words)
                continue
            if name not in OUTPUT_STATS:
                raise Unsupported(f"{name.upper()} in the OUTPUT statement isn't converted.")
            of = columns
            if words.take("("):
                of = []
                while not words.take(")"):
                    of.append(words.name())
            words.need("=")
            called = []
            while words.token and words.token.kind == "name" and words.peek(1) not in ("=", "("):
                called.append(words.name())
            wanted[name, tuple(of)] = called
        if not target or not wanted:
            raise Unsupported("The OUTPUT statement has no OUT=, or names no statistics.")
        stats = {}
        for name, of in wanted:
            called = wanted[name, of]
            if not of or len(called) > len(of):
                raise Unsupported("The OUTPUT statement doesn't say which columns it means.")
            for place, column in enumerate(of):
                made = called[place] if place < len(called) else f"{column}_{name}" if autoname else column
                if called and place >= len(called):
                    continue
                if made in stats:
                    raise Unsupported("Two results in the OUTPUT statement have the same name.")
                stats[made] = f"({quoted(column)}, {quoted(name)})"
        options = dict(target.options)
        dropped = options.pop("drop", [])
        totals = not {"_type_", "_freq_"} <= set(dropped)
        dropped = [name for name in dropped if totals or name not in ("_type_", "_freq_")]
        text = f"sas.summarize({code}, {_code_pairs(stats)}" + (f", by={names_list(groups)}" if groups else "")
        text += shared + (")" if totals else ", totals=False)")
        if by and totals:
            text += ".assign(_type_=0)"
        if dropped:
            options["drop"] = dropped
        if options:
            if set(options) - {"keep", "drop", "rename"}:
                raise Unsupported("OUT= has dataset options that aren't converted.")
            text = f"sas.table({text}" + "".join(f", {key}={_python(value)}" for key, value in options.items()) + ")"
        self.add(f"{self.names.write(target.name)} = {text}")

    def _freq(self):
        self.allow("data", "order", "noprint", "nlevels", statements=("tables", "table", "weight", "where"))
        code = self.data()
        if "nlevels" in self.options or "/" in self.words("weight"):
            raise Unsupported("NLEVELS, or WEIGHT with an option, isn't converted.")
        weight = self.words("weight")
        requests = [*self.rest.get("tables", ()), *self.rest.get("table", ())]
        if not requests:
            raise Unsupported("It has no TABLES statement, so it counts every column.")
        for one in requests:
            self._tables(one, code, weight)

    def _tables(self, one, code, weight):
        words = Words(one, one.tokens[1:])
        begin = words.at
        while words.token and words.peek() != "/":
            words.next()
        asked = one.raw(words.tokens[begin : words.at]).lower()
        words.take("/")
        options = self._options(words)
        hidden = {"norow": "row_percent", "nocol": "col_percent", "nopercent": "percent", "nofreq": "frequency"}
        known = {
            *hidden,
            "chisq",
            "missing",
            "list",
            "out",
            "noprint",
            "nocum",
            "expected",
            "plots",
            "format",
            "missprint",
        }
        if extra := set(options) - known:
            raise Unsupported(f"The TABLES option {min(extra).upper()} isn't converted.")
        tables = [re.sub(r"\s*\*\s*", "*", part) for part in re.sub(r"\s*\*\s*", "*", asked).split()]
        if any(not re.fullmatch(r"\w+(?:\*\w+)*", part) for part in tables):
            raise Unsupported("The TABLES statement has a list that isn't converted.")
        for part in tables:
            columns = part.split("*")
            formats = self.column_formats(*columns)
            more = f", weight={quoted(weight)}" if weight else ""
            more += ", missing=True" if "missing" in options else ""
            if not ("noprint" in options or "noprint" in self.options):
                if len(columns) > 2:
                    raise Unsupported("It makes a table for each value of a third column.")
                text = more + (", chisq=True" if "chisq" in options else "")
                shown = [name for option, name in hidden.items() if option not in options and option != "nofreq"]
                if len(columns) == 2 and (len(shown) < 3 or "expected" in options):
                    shown = [
                        "frequency",
                        *(["expected"] if "expected" in options else []),
                        *sorted(shown, reverse=True),
                    ]
                    text += f", show={names_list(shown)}"
                if "order" in self.options:
                    text += f", order={quoted(str(self.options['order']).lower())}"
                text += f", formats={_code_pairs(formats)}" if formats else ""
                self.show(f"proc.freq({code}, {quoted(' * '.join(columns))}{text})")
            if "out" in options and part == tables[-1]:
                if formats or "order" in self.options:
                    raise Unsupported("It saves counts in another order, or by a format.")
                if options["out"].options:
                    raise Unsupported("OUT= has dataset options that aren't converted.")
                self.add(f"{self.names.write(options['out'].name)} = sas.counts({code}, {names_list(columns)}{more})")

    def _univariate(self):
        self.allow("data", "normal", "pctldef", "noprint", "plot", "plots", statements=("var", "where", *LOOKS))
        if self.options.get("pctldef", "5") != "5" or "noprint" in self.options or "var" not in self.rest:
            raise Unsupported("It uses another way to work out percentiles, or doesn't say which columns.")
        code = self.data()
        for name in column_list(self.words("var")):
            more = ", normal=True" if "normal" in self.options else ""
            self.show(f"proc.univariate({code}, {quoted(name)}{more})")

    # --- Models ---

    def _model(self) -> tuple:
        found = self.rest.get("model", ())
        if len(found) != 1:
            raise Unsupported("It has no MODEL, or several ones.")
        words = Words(found[0], found[0].tokens[1:])
        if words.peek(1) == ":":
            raise Unsupported("The model has a name, which isn't converted.")
        y, event = words.name(), None
        if words.take("("):
            if words.name() != "event":
                raise Unsupported("It doesn't say with EVENT= which outcome it is about.")
            words.need("=")
            event = words.next().value
            words.need(")")
        words.need("=")
        x = []
        while words.token and words.peek() != "/":
            x.append(words.name())
            if words.peek() in ("*", "|", "@", "("):
                raise Unsupported("The model has combinations of columns.")
        words.take("/")
        return y, event, x, self._options(words)

    def _saved(self, result: str, known: dict):
        """OUTPUT OUT= with names for what the model adds to each row."""
        for one in self.rest.get("output", ()):
            words, target, pairs = Words(one, one.tokens[1:]), None, {}
            while not words.done():
                name = words.name()
                words.need("=")
                if name == "out":
                    target = dataset(words)
                    continue
                if name not in known:
                    raise Unsupported(f"{name.upper()} in the OUTPUT statement isn't converted.")
                pairs[known[name]] = words.name()
            if not target or target.options:
                raise Unsupported("The OUTPUT statement has no plain OUT=.")
            extra = [name for name in dict.fromkeys(known.values()) if name not in pairs]
            renamed = {old: new for old, new in pairs.items() if old != new}
            more = (f", drop={names_list(extra)}" if extra else "") + (
                f", rename={_python(renamed)}" if renamed else ""
            )
            self.add(f"{self.names.write(target.name)} = sas.table({result}.output{more})")

    def _reg(self):
        self.allow("data", "plots", "noprint", "alpha", statements=("model", "output", "where", "var"))
        y, event, x, options = self._model()
        if event or set(options) - {"vif", "clb", "noint", "tol"} or not x:
            raise Unsupported("The model has options that aren't converted.")
        more = "".join(f", {name}=True" for name in ("vif", "clb") if name in options)
        more += ", intercept=False" if "noint" in options else ""
        self.add(f"model = proc.reg({self.data()}, {quoted(y)}, {names_list(x)}{more})")
        if "noprint" not in self.options:
            self.show("model")
        known = {
            "p": "predicted",
            "predicted": "predicted",
            "pred": "predicted",
            "r": "residual",
            "residual": "residual",
        }
        known |= {"student": "student", "rstudent": "rstudent", "h": "leverage", "cookd": "cooksd"}
        self._saved("model", known)

    def _logistic(self):
        self.allow("data", "plots", "noprint", statements=("model", "class", "output", "where", "units"))
        y, event, x, options = self._model()
        if event is None:
            raise Unsupported("It doesn't say with EVENT= which outcome it is about. SAS takes the first one.")
        if set(options) or "units" in self.rest or not x:
            raise Unsupported("The model has options that aren't converted, such as SELECTION=.")
        groups, param = {}, "effect"
        if "class" in self.rest:
            one = self.rest["class"][0]
            words = Words(one, one.tokens[1:])
            while words.token and words.peek() != "/":
                name = words.name()
                groups[name] = None
                if words.take("("):
                    if words.name() != "ref":
                        raise Unsupported("CLASS has an option that isn't converted.")
                    words.need("=")
                    groups[name] = words.next().value
                    words.need(")")
                    if groups[name].lower() in ("first", "last"):
                        raise Unsupported("CLASS takes the first or last group to compare with.")
            words.take("/")
            given = self._options(words)
            param = str(given.pop("param", "effect")).lower()
            if given or param not in ("effect", "ref", "reference"):
                raise Unsupported("CLASS has an option that isn't converted.")
        number = re.fullmatch(r"-?\d+", event.strip())
        more = f", event={event.strip() if number else quoted(event)}"
        more += f", class_={_python(groups)}" if groups else ""
        more += ', param="ref"' if param.startswith("ref") else ""
        if number:
            self.notes.append(f"The event is the number {event.strip()}. If {y} holds text, write it in quotes.")
        self.add(f"model = proc.logistic({self.data()}, {quoted(y)}, {names_list(x)}{more})")
        if "noprint" not in self.options:
            self.show("model")
        self._saved("model", {"p": "predicted", "predicted": "predicted", "pred": "predicted", "prob": "predicted"})

    # --- Files ---

    def _import(self):
        self.allow(
            "datafile", "file", "out", "dbms", "replace", statements=("getnames", "guessingrows", "sheet", "datarow")
        )
        file, kind = self.options.get("datafile") or self.options.get("file"), str(self.options.get("dbms", "")).lower()
        if not file or "out" not in self.options or kind not in ("csv", "xlsx") or "&" in str(file):
            raise Unsupported("It imports something else than a CSV or Excel file with a plain name.")
        if self.words("getnames").strip("= ") not in ("", "yes") or "datarow" in self.rest:
            raise Unsupported("The file has no row with names, or begins at another row.")
        sheet = self.words("sheet").strip("= \"'")
        given = f"{quoted(file)}{f', sheet_name={quoted(sheet)}' if sheet else ''}"
        self.add(f"{self.out()} = sas.table(pd.read_{'csv' if kind == 'csv' else 'excel'}({given}))")
        self.notes.append("SAS and pandas guess the kind of each column in their own way. Look at dates above all.")

    def _export(self):
        self.allow("data", "outfile", "file", "dbms", "replace", "label", statements=("sheet", "putnames"))
        file, kind = self.options.get("outfile") or self.options.get("file"), str(self.options.get("dbms", "")).lower()
        if not file or kind not in ("csv", "xlsx") or "&" in str(file) or "no" in self.words("putnames"):
            raise Unsupported("It exports something else than a CSV or Excel file with a plain name.")
        sheet = self.words("sheet").strip("= \"'")
        more = f", sheet_name={quoted(sheet)}" if sheet and kind == "xlsx" else ""
        self.add(f"{self.data()}.to_{'csv' if kind == 'csv' else 'excel'}({quoted(file)}, index=False{more})")
        self.notes.append("SAS writes values in their formats, such as 01JAN2026. Here they are written as they are.")


def proc_format(step: Step, names, formats: dict, notes: list) -> list:
    """PROC FORMAT. What it can convert is added to ``formats``, and the rest is in the error."""
    code, refused = [], []
    words = Words(step.statements[0], step.statements[0].tokens[2:])
    if not words.done():
        refused.append("It saves formats in a library, or reads them from a table.")
    for one in step.statements[1:]:
        if one.first in QUIET:
            continue
        name = ""
        try:
            words = Words(one, one.tokens[1:])
            name = ("$" if words.take("$") else "") + words.name()
            if one.first != "value":
                raise Unsupported(f"{one.first.upper()} isn't converted.")
            code += _value(words, name, names, formats, notes)
        except Unsupported as error:
            refused.append(f"{name or one.first}: {error}")
    if refused and not code:
        raise Unsupported(" ".join(refused))
    notes += [f"Not converted here, {why}" for why in refused]
    return code


def _value(words: Words, name: str, names, formats, notes) -> list:
    if words.peek() == "(":
        _skip(words)
        notes.append(f"The format {name} has options, such as a width, that aren't in the draft.")
    labels, other = {}, None
    while not words.done():
        keys = []
        while not words.take("="):
            keys.append(_key(words, name))
            words.take(",")
        token = words.next()
        if token.kind != "text":
            raise Unsupported("A label isn't a plain text.")
        label = token.value
        for key in keys:
            if key == "other":
                other = label
            else:
                labels[key] = label
    variable = names.spare(name.strip("$"))
    lines = [f"{variable} = fm.value_format(", f"    {quoted(name)},", "    {"]
    lines += [f"        {_python(key)}: {quoted(label)}," for key, label in labels.items()]
    lines += ["    },", *([f"    other={quoted(other)},"] if other is not None else []), ")"]
    formats[name] = variable
    return lines


def _key(words: Words, name: str):
    """One value or range in PROC FORMAT, as value_format wants it."""

    def end():
        if words.take("low", "high"):
            return words.tokens[words.at - 1].value.lower()
        if name.startswith("$"):
            token = words.next()
            if token.kind != "text":
                raise Unsupported("It has a value that isn't a plain text.")
            return token.value
        minus = "-" if words.take("-") else ""
        if words.take("."):
            letter = words.token
            if letter and letter.start == words.tokens[words.at - 1].end and re.fullmatch("[A-Za-z_]", letter.value):
                return "." + words.next().value.upper()
            return "."
        token = words.next()
        if token.kind != "number":
            raise Unsupported(f"It has {token.value!r} where a number was expected.")
        return minus + token.value

    if words.take("other"):
        return "other"
    first = end()
    left = words.take("<")
    if not words.take("-"):
        if left:
            raise Unsupported("It has a range that isn't understood.")
        return first
    right = words.take("<")
    last = end()
    if name.startswith("$"):
        if left or right or "low" in (first, last) or "high" in (first, last):
            raise Unsupported("It has a range of texts that isn't converted.")
        return (first, last)
    return f"{first} {left}-{right} {last}"


def proc_sql(step: Step, names, title: str, notes: list, line) -> list:
    """``line(statement, code, error)`` takes the result of each statement. One can work where another doesn't."""
    words = Words(step.statements[0], step.statements[0].tokens[2:])
    limit, silent = "", False
    while not words.done():
        option = words.next().value.lower()
        if words.take("="):
            value = words.next().value
            if option != "outobs":
                raise Unsupported(f"The option {option.upper()} of PROC SQL isn't converted.")
            limit = value
        elif option == "noprint":
            silent = True
        elif option not in ("print", "feedback", "nofeedback", "stimer", "nostimer", "threads", "nowarnrecurs"):
            raise Unsupported(f"The option {option.upper()} of PROC SQL isn't converted.")
    for one in step.statements[1:]:
        if re.match(r"title\d*$", one.first):
            title = line(one, None, None)
            continue
        if one.first in ("run", "quit", "footnote", "options", "ods"):
            continue
        before, mine = names.now(), []
        try:
            if one.first == "drop":
                line(one, ["# Nothing to drop. A table is gone when this function ends."], mine)
                continue
            made, text, tables = sql.convert(one, names, mine, limit)
            if silent and not made:
                line(one, ["# It shows nothing, because of NOPRINT."], mine)
                continue
            given = "".join(f", {name}={code}" for name, code in tables.items())
            if "\n" in text:
                text = text.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
                inner = "\n".join("    " + part if part else part for part in text.split("\n"))
                query = f'"""\n{inner}\n    """'
            else:
                query = quoted(text)
            code = f"sas.sql({query}{given})"
            if made:
                code = f"{names.write(made)} = {code}"
            else:
                code = f"sas.show({code}{f', {quoted(title)}' if title else ''})"
            line(one, code.split("\n"), mine)
        except Unsupported as error:
            names.back(before)
            line(one, None, error)
    return []


def _skip(words: Words) -> str:
    """Over something in parentheses. Gives it back as text."""
    begin, depth = words.at, 0
    while True:
        word = words.next().value
        depth += (word == "(") - (word == ")")
        if not depth:
            return words.statement.raw(words.tokens[begin : words.at])


def _code_pairs(pairs: dict) -> str:
    return "{" + ", ".join(f"{quoted(name)}: {code}" for name, code in pairs.items()) + "}"


def _python(value) -> str:
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_python(key)}: {_python(one)}" for key, one in value.items()) + "}"
    if isinstance(value, list):
        return names_list(value)
    if isinstance(value, tuple):
        return "(" + ", ".join(map(_python, value)) + ")"
    return quoted(value) if isinstance(value, str) else repr(value)
