"""Turns one SAS program into a Python function, step by step."""

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..scan import PASSWORD
from .data_step import DataStep, python_name
from .macros import carry_out
from .pandas_code import quoted
from .procs import Proc, proc_format, proc_sql
from .reading import Step, Unsupported, statements, steps

# What a mistake in a program, or in the rules, can cause. One odd step must not stop the rest of a folder.
ODD = (AttributeError, IndexError, KeyError, RecursionError, TypeError, ValueError)
SILENT = {"options", "page", "skip", "dm", "run", "quit", "footnote"}  # nothing that changes a table
MAKES_TABLES = re.compile(
    r"\b(?:out|outest|outstat|cntlout)\s*=|\bods\s+output\b|^\s*output\b|\bcreate\s+table\b", re.I | re.M
)


@dataclass
class Part:
    """One step, or one statement of PROC SQL."""

    line: int
    what: str
    code: list
    why: str = ""  # why a person has to convert it
    original: str = ""
    notes: list = field(default_factory=list)
    call: str = ""
    step: bool = True  # False for something that is only good to know


@dataclass
class Draft:
    name: str
    parts: list = field(default_factory=list)
    inputs: dict = field(default_factory=dict)  # dataset -> variable
    outputs: dict = field(default_factory=dict)
    values: dict = field(default_factory=dict)
    error: str = ""  # the whole program can't be read

    @property
    def marked(self) -> list:
        return [part for part in self.parts if part.why]

    @property
    def steps(self) -> int:
        return sum(part.step for part in self.parts)

    @property
    def done(self) -> int:
        return self.steps - len(self.marked)


class Names:
    """Which Python variable stands for which dataset."""

    def __init__(self):
        self.variables, self.inputs, self.made, self.last = {}, {}, {}, ""
        self.taken: set = set()

    @staticmethod
    def key(name: str) -> str:
        return name.lower().removeprefix("work.")

    def spare(self, name: str) -> str:
        made, number = python_name(name), 1
        while made in self.taken:
            number += 1
            made = f"{python_name(name)}_{number}"
        self.taken.add(made)
        return made

    def variable(self, name: str) -> str:
        key = self.key(name)
        if key == "_last_":
            if not self.last:
                raise Unsupported("It uses the table that was made last, and there is none in this program.")
            key = self.last
        if key not in self.variables:
            bare = python_name(key.split(".")[-1])
            self.variables[key] = self.spare(bare if bare not in self.taken else key.replace(".", "_"))
        return self.variables[key]

    def read(self, name: str) -> str:
        made = self.variable(name)
        key = self.last if self.key(name) == "_last_" else self.key(name)
        if key not in self.made:
            self.inputs[key] = made
        return made

    def write(self, name: str) -> str:
        if name == "_last_":
            name = self.last
        made = self.variable(name)
        self.made[self.key(name)] = made
        self.last = self.key(name)
        return made

    def now(self):
        return dict(self.variables), dict(self.inputs), dict(self.made), self.last, set(self.taken)

    def back(self, state):
        self.variables, self.inputs, self.made, self.last, self.taken = (
            state[0].copy(),
            state[1].copy(),
            state[2].copy(),
            state[3],
            set(state[4]),
        )


def draft(name: str, code: str) -> Draft:
    made = Draft(name)
    try:
        written = carry_out(code)
        found = steps(statements(written.code, written.place))
    except (Unsupported, *ODD) as error:
        made.error = str(_reason(error))
        return made
    made.values = {key: value for key, value in written.values.items() if f"&{key}" in code.lower()}
    _Program(made, written).convert(found)
    return made


class _Program:
    def __init__(self, made: Draft, written):
        self.draft, self.written, self.names = made, written, Names()
        self.formats: dict = {}
        self.titles: dict = {}

    def convert(self, found: list):
        for step in found:
            if step.kind == "open":
                if step.name == "endsas":
                    self.part(step, "ENDSAS", ["# The program ends here in SAS."])
                    break
                self._open(step)
            elif step.kind == "macro":  # only if it couldn't be stored
                self.refuse(step, "%MACRO", Unsupported("This macro isn't understood."))
            else:
                self._step(step)
        self.draft.inputs, self.draft.outputs = self.names.inputs, self.names.made

    @property
    def title(self) -> str:
        return " – ".join(text for _, text in sorted(self.titles.items()) if text)

    def part(self, step, what, code, notes=(), why="", step_=True):
        original = _shown(step)
        self.draft.parts.append(Part(step.line, what, code, why, original, list(notes), step.statements[0].call, step_))

    def refuse(self, step, what, error, made=None):
        """Marks a step. If it makes tables, the draft stops there, because what follows needs them."""
        text = "\n".join(one.raw() for one in step.statements)
        tables = self._tables(step, text) if made is None else made
        stops = bool(tables) or bool(MAKES_TABLES.search(text)) or made == []
        names = [self.names.write(name) for name in tables if re.match(r"[a-z_]", name)]
        why = str(error)
        call = f"sas.todo({step.line}, {quoted(why)})"
        code = [" = ".join([*dict.fromkeys(names), call])] if stops else []
        self.part(step, what, code, why=why)

    @staticmethod
    def _tables(step: Step, text: str) -> list:
        """The names of the datasets that a marked step makes, as far as they can be read."""
        if step.kind == "data":
            head = re.sub(r"\((?:[^()]|\([^()]*\))*\)", " ", step.statements[0].raw().split(None, 1)[-1]).rstrip("; ")
            found = re.findall(r"(?<![&\w.])[A-Za-z_]\w*(?:\.\w+)?(?![\w.&])", head.split("/")[0])
        else:
            found = re.findall(r"\b(?:out|base)\s*=\s*([A-Za-z_]\w*(?:\.\w+)?)(?![\w&])", text, re.I)
        return [name for name in dict.fromkeys(map(str.lower, found)) if name not in ("_null_", "_data_", "work")]

    # --- Statements between steps ---

    def _open(self, step: Step):
        one, first = step.statements[0], step.name
        if match := re.fullmatch(r"title(\d*)", first):
            self._title(one, int(match[1] or 1))
        elif first in SILENT:
            return
        elif first == "libname":
            words = one.raw().split()
            if len(words) > 2 and words[2].lower() not in ("clear", "list"):
                why = f'An administrator sets up libraries. Read it with lib("{words[1].lower()}") then.'
                self.part(step, "LIBNAME", [], [why], step_=False)
        elif first == "filename":
            self.refuse(step, "FILENAME", Unsupported("It names a file, a command or an email outside the program."))
        elif first == "ods":
            if re.match(
                r"ods\s+(?:_all_|graphics|listing|noproctitle|proctitle|\w+\s+close|html\s*;?$|select|exclude)",
                one.raw().lower(),
            ):
                return
            why = "It saves a report as a file. Reports and presentations show how: docs/guides/reports.md."
            self.refuse(step, "ODS", Unsupported(why))
        elif first.startswith("%"):
            self._call(step, first)
        elif first in ("x", "systask"):
            self.refuse(step, first.upper(), Unsupported("It runs a command of the operating system."), made=[])
        else:
            self.refuse(
                step, "Statement", Unsupported(f"{first.upper() or one.raw()[:20]!r} isn't understood here."), made=[]
            )

    def _title(self, one, place):
        text = "".join(token.value for token in one.tokens[1:] if token.kind == "text")
        self.titles = {key: value for key, value in self.titles.items() if key < place}
        if text:
            self.titles[place] = text

    def _call(self, step, first):
        name = first[1:]
        why = self.written.refused.get((step.line, name))
        if first in ("%include", "%inc"):
            why = "It runs another program. Draft that one too, and import what you need from it."
        elif name in ("sysexec",):
            why = "It runs a command of the operating system."
        elif not why:
            why = (
                f"The macro {first} isn't in this file. It can change any table or macro variable that comes after it."
            )
        self.refuse(step, first, Unsupported(why), made=[])

    # --- Steps ---

    def _step(self, step: Step):
        name = step.name.upper() if re.fullmatch(r"\w+", step.name) else "?"
        what = "DATA step" if step.kind == "data" else f"PROC {name}"
        state, notes, formats = self.names.now(), [], dict(self.formats)
        for one in step.statements[1:]:
            if step.name != "sql" and (match := re.fullmatch(r"title(\d*)", one.first)):
                self._title(one, int(match[1] or 1))
        try:
            if step.name == "sql" and step.kind == "proc":
                self._sql(step)
                return
            self._known(step)
            if step.kind == "data":
                code = DataStep(self.names, self.formats)
                lines = code.convert(step.statements)
                notes += code.writer.notes
            elif step.name == "format":
                lines = proc_format(step, self.names, self.formats, notes)
            else:
                lines = Proc(step, self.names, self.formats, self.title, notes).convert()
        except (Unsupported, *ODD) as error:
            self.names.back(state)
            self.formats = formats
            self.refuse(step, what, _reason(error))
            return
        self.part(step, what, lines, notes)

    @staticmethod
    def _known(step: Step):
        """Nothing of the macro language can be left."""
        for one in step.statements:
            for token in one.tokens:
                if token.kind == "call":
                    raise Unsupported(f"It uses {token.value}, and what that gives isn't known from this file.")
                if "&" in token.value and token.kind == "name":
                    raise Unsupported(f"It uses {token.value}, which this program doesn't set to a plain value before.")

    def _sql(self, step: Step):
        try:
            for one in step.statements[:1]:
                self._known(Step("proc", "sql", [one]))
            proc_sql(step, self.names, self.title, [], self._sql_line)
        except (Unsupported, *ODD) as error:
            self.refuse(step, "PROC SQL", _reason(error))

    def _sql_line(self, one, code, outcome):
        alone = Step("proc", "sql", [one])
        if code is None and outcome is None:
            self._title(one, int(one.first[5:] or 1))
            return self.title
        what = f"PROC SQL, {one.first.upper()}"
        if code is None:
            found = re.match(r"create\s+(?:table|view)\s+(\w+(?:\.\w+)?)", one.raw(), re.I)
            changes = re.match(
                r"(?:insert\s+into|update|delete\s+from|alter\s+table)\s+(\w+(?:\.\w+)?)", one.raw(), re.I
            )
            name = found or changes
            self.refuse(alone, what, outcome, made=[name[1].lower()] if name else None)
            return None
        self.part(alone, what, code, outcome)
        return None


def _reason(error) -> Unsupported:
    return error if isinstance(error, Unsupported) else Unsupported("The rules don't understand how this is written.")


def _shown(step: Step) -> str:
    """The step as it is in the program, without passwords."""
    source = step.statements[0].source
    text = source[step.statements[0].start : step.statements[-1].end]
    return "\n".join(
        "(a line with a password)" if PASSWORD.search(line) else line.rstrip() for line in text.split("\n")
    )


# --- Files -----------------------------------------------------------------------------------


def function_name(name: str) -> str:
    made = re.sub(r"\W+", "_", Path(name).stem.lower()).strip("_")
    made = re.sub(r"^(\d+)_(?=[a-z])", "", made)
    return python_name(made if made and not made[0].isdigit() else f"program_{made}")


def module(made: Draft) -> str:
    """The Python file."""
    lines, used = [], function_name(made.name)
    for part in made.parts:
        where = f"line {part.line}" + (f", from {part.call}" if part.call else "")
        lines += ["", f"# {_line(part.what)}, {_line(where)}"]
        if part.why:
            lines.append(f"# NOT CONVERTED: {_line(part.why)}")
            lines += [f"#     {line}".rstrip() for line in part.original.split("\n")]
        lines += [f"# CHECK: {_line(note)}" for note in part.notes]
        lines += part.code
    body = "\n".join(lines)
    given = list(made.inputs.values())
    head = [f"def {used}({', '.join(given)}):"]
    head.append(
        f'    """What {made.name} does. It gives back every table that the program makes, by its name in SAS."""'
    )
    head += [f"    {name} = sas.table({name})" for name in given]
    results = [f"{quoted(name)}: {variable}" for name, variable in made.outputs.items()]
    results = (
        ", ".join(results) if sum(map(len, results)) < 90 else "\n        " + ",\n        ".join(results) + ",\n    "
    )
    inside = [f"    {line}" if line else "" for line in body.split("\n")]
    text = "\n".join([*head, *inside, "", f"    return {{{results}}}"])
    imports = _imports(text, made)
    about = [f"Draft of {made.name}, made by `statsforge draft`. Nobody has reviewed it yet.", ""]
    about.append(f"{made.done} of {made.steps} steps are converted.")
    if made.marked:
        about.append("Look for NOT CONVERTED. The draft stops at the first of those that has to make a table.")
    about.append("Compare the result with SAS before you use it. The test beside this file does that.")
    if made.values:
        about += ["", "The program sets these with %LET, and the draft has the values in it:"]
        about += [f"    {key} = {'(hidden)' if _secret(key) else value}" for key, value in made.values.items()]
    return (
        '"""'
        + "\n".join(about).replace("\\", "\\\\").replace('"""', "'''")
        + f'\n"""\n\n{imports}\n\n\n{text}\n{_main(made, used)}'
    )


def _line(text: str) -> str:
    """On one line, so that a comment stays a comment."""
    return " ".join(text.split())


def _secret(name: str) -> bool:
    return bool(re.search(r"pass|pwd|secret|token|key", name))


def _imports(text: str, made: Draft) -> str:
    code = re.sub(r"^\s*#.*$", "", text, flags=re.M)
    found = [line for name, line in (("np", "import numpy as np"), ("pd", "import pandas as pd")) if f"{name}." in code]
    ours = []
    for name, line in (
        ("ds", "from statsforge_sas import datastep as ds"),
        ("sas", "from statsforge_sas import drafts as sas"),
        ("fm", "from statsforge_sas import formats as fm"),
        ("proc", "from statsforge_sas import procedures as proc"),
    ):
        if re.search(rf"\b{name}\.\w", code):
            ours.append(line)
    if made.inputs:
        ours.insert(0, "from statsforge_sas import lib")
    return "\n".join(found) + ("\n\n" if found and ours else "") + "\n".join(ours)


def _main(made: Draft, used: str) -> str:
    lines = ["", "", 'if __name__ == "__main__":', f"    results = {used}("]
    for name, variable in made.inputs.items():
        library, _, table = name.rpartition(".")
        where = library or "the_library"
        more = "" if library else "  # it was in WORK, so say where it is now"
        lines.append(f"        {variable}=lib({quoted(where)})[{quoted(table)}].read(),{more}")
    lines += ["    )", "    for name, table in results.items():", '        print(f"{name}: {len(table):,} rows")', ""]
    if not made.inputs:
        lines[3:5] = [f"    results = {used}()"]
    return "\n".join(lines)


def test_file(made: Draft) -> str:
    """Compares each table with the one that SAS makes."""
    used = function_name(made.name)
    short = {name: name.split(".")[-1] for name in [*made.inputs, *made.outputs]}
    by_library: dict = {}
    for when, names in (("before", made.inputs), ("after", made.outputs)):
        for name in names:
            by_library.setdefault((when, name.rpartition(".")[0] or "work"), []).append(short[name])
    saving = []
    for when, text in (("before", "First, before the program:"), ("after", "And after it:")):
        found = [(library, names) for (time, library), names in by_library.items() if time == when]
        if found:
            saving += ["", text, "", f"    libname {when} '/your/folder/{used}/{when}';"]
            saving += [
                f"    proc copy in={library} out={when}; select {' '.join(names)}; run;" for library, names in found
            ]
    inputs = "".join(
        f'\n        {variable}=sas.saved(FOLDER / "before", {quoted(short[name])}),'
        for name, variable in made.inputs.items()
    )
    call = f"{used}({inputs}\n    )" if inputs else f"{used}()"
    keys = "".join(f"\n    {quoted(name)}: None," for name in made.outputs)
    listed = "\n".join(saving)
    return f'''"""Compares the draft of {made.name} with what SAS makes from the same data.

Save the tables in SAS, and put the folder beside this file. Without it, this test is skipped.
{listed}
"""

from pathlib import Path

import pytest
from {used} import {used}
from statsforge_sas import compare
from statsforge_sas import drafts as sas

FOLDER = Path(__file__).parent / {quoted(used)}
# The columns that identify a row, such as ["customer_id"]. With None, rows are compared in order.
KEYS = {{{keys}
}}


@pytest.mark.skipif(not FOLDER.exists(), reason="There are no tables from SAS yet")
def test_same_as_sas():
    results = {call}
    different = []
    for name, key in KEYS.items():
        found = compare(results[name], sas.saved(FOLDER / "after", name.split(".")[-1]), key=key)
        if not found.matches:
            different.append(f"{{name}}\\n{{found}}")
    assert not different, "\\n\\n".join(different)
'''


def report(drafts: list) -> str:
    """What is converted in each program, and what isn't."""
    lines = ["# Drafts", "", "Made by `statsforge draft`. Each one needs a review, and a comparison with SAS.", ""]
    lines += ["| Program | Draft | Steps converted | To do by hand |", "|---|---|---|---|"]
    for made in drafts:
        file = f"{function_name(made.name)}.py"
        if made.error:
            lines.append(f"| {_cell(made.name)} | none | 0 | the whole program |")
            continue
        lines.append(f"| {_cell(made.name)} | [{file}]({file}) | {made.done} of {made.steps} | {len(made.marked)} |")
    for made in drafts:
        if not made.marked and not made.error and not any(part.notes for part in made.parts):
            continue
        lines += ["", f"## {made.name}", ""]
        if made.error:
            lines.append(f"It can't be read: {made.error}")
            continue
        for part in made.parts:
            if part.why:
                lines.append(f"- [ ] **Line {part.line}, {part.what}:** {part.why}")
            lines += [f"- [ ] Line {part.line}, {part.what}, check: {note}" for note in part.notes]
    return "\n".join(lines) + "\n"


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def write(source: Path, folder: Path, replace: bool = False) -> tuple:
    """Drafts one program or a folder of them. Gives the drafts, and the files that were left alone."""
    files = (
        [source] if source.is_file() else sorted(path for path in source.rglob("*") if path.suffix.lower() == ".sas")
    )
    drafts, kept, used = [], [], set()
    for file in files:
        made = draft(str(file.relative_to(source) if source.is_dir() else file.name), _text(file))
        drafts.append(made)
        if made.error:
            continue
        name = function_name(made.name)
        if name in used:  # two programs with the same name in different folders
            made.name = "_".join(Path(made.name).with_suffix("").parts) + ".sas"
            name = function_name(made.name)
        used.add(name)
        folder.mkdir(parents=True, exist_ok=True)
        for path, text in ((folder / f"{name}.py", module(made)), (folder / f"test_{name}.py", test_file(made))):
            if path.exists() and not replace and path.read_text(encoding="utf-8") != text:
                kept.append(path)
                continue
            path.write_text(text, encoding="utf-8", newline="\n")
    if drafts:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "README.md").write_text(report(drafts), encoding="utf-8", newline="\n")
    return drafts, kept


def _text(file: Path) -> str:
    data = file.read_bytes()
    try:
        return data.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace").replace("\r\n", "\n")
