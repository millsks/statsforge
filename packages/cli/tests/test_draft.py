# ruff: noqa: E501, S102, S311
"""`statsforge draft` without pandas, as on a computer that only has the command."""

import ast
import random
import re
from pathlib import Path

import pytest
from statsforge import main
from statsforge.draft import program
from statsforge.draft.macros import carry_out
from statsforge.draft.reading import statements, steps

SAMPLES = Path(__file__).resolve().parents[3] / "examples" / "sas-programs"


def test_the_samples_become_files_that_python_can_read(tmp_path, capsys):
    assert main.main(["draft", str(SAMPLES), "--to", str(tmp_path)]) == 0
    files = sorted(path.name for path in tmp_path.glob("*.py"))
    assert "customer_totals.py" in files and "test_customer_totals.py" in files
    for file in tmp_path.glob("*.py"):
        ast.parse(file.read_text(encoding="utf-8"))
    report = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "| 03_customer_totals.sas | [customer_totals.py](customer_totals.py) | 2 of 2 | 0 |" in report
    assert "- [ ] **Line 36, PROC REPORT:** PROC REPORT isn't converted." in report
    assert "EXAMPLE-NOT-REAL" not in "".join(path.read_text(encoding="utf-8") for path in tmp_path.iterdir())
    assert "customer_totals.sas: 2 of 2 steps converted" in capsys.readouterr().out


def test_changed_drafts_are_left_alone(tmp_path, capsys):
    source, folder = tmp_path / "one.sas", tmp_path / "out"
    source.write_text("data b; set a; run;")
    command = ["draft", str(source), "--to", str(folder)]
    main.main(command)
    (folder / "one.py").write_text("mine")
    main.main(command)
    assert (folder / "one.py").read_text() == "mine"
    assert "Left alone" in capsys.readouterr().out
    main.main([*command, "--replace"])
    assert "def one(a):" in (folder / "one.py").read_text()


def test_programs_with_the_same_name_dont_replace_each_other(tmp_path):
    for folder in ("east", "west"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "daily.sas").write_text("data b; set a; run;")
    program.write(tmp_path, tmp_path / "out")
    assert sorted(path.name for path in (tmp_path / "out").glob("[!t]*.py")) == ["daily.py", "west_daily.py"]


@pytest.mark.parametrize(
    "code", ["data a; set b; x = 'no end; run;", "%macro x; data a;", "data a; set b; x = (1; run;"]
)
def test_programs_that_cant_be_read_say_so(tmp_path, code):
    (tmp_path / "odd.sas").write_text(code)
    drafts, _ = program.write(tmp_path, tmp_path / "out")
    assert drafts[0].error or drafts[0].marked
    assert "odd.sas" in (tmp_path / "out" / "README.md").read_text()


def test_nothing_to_draft(tmp_path, capsys):
    assert main.main(["draft", str(tmp_path)])
    assert main.main(["draft", str(tmp_path / "gone")])


@pytest.mark.parametrize(
    "code, written",
    [
        ("%let a = 1; x &a;", "x 1;"),
        ("%let a = b; %let b = 2; x &&&a;", "x 2;"),
        ("%let n = 2; %let v2 = yes; x &&v&n;", "x yes;"),
        ("%let a = lib; x &a..t;", "x lib.t;"),
        ("x '&a' \"&a\";", "x '&a' \"&a\";"),
        ("%macro m(a, b=2); x &a &b; %mend; %m(1) %m(1, b=3)", "x 1 2; x 1 3;"),
        ("%macro m(a); %if &a = 1 %then x one; %else %if &a > 1 %then %do; x more; %end; %mend; %m(1) %m(5) %m(0)", "x one; x more;"),
        ("%macro m; %do i = 1 %to 3; x&i %end; %mend; %m;", "x1 x2 x3 ;"),
        ("%macro m; %let i = 1; %do %while(%scan(a b c, &i) ne ); x %scan(a b c, &i); %let i = %eval(&i + 1); %end; %mend; %m",
         "x a; x b; x c;"),
        ("%let a = 1; %macro m; %local a; %let a = 2; x &a; %mend; %m x &a;", "x 2; x 1;"),
        ("%let a = %upcase(east); x %eval(7/2) %length(&a) %substr(&a, 2, 2);", "x 3 4 AS;"),
        ("%macro m(text); x &text; %mend; %m(%str(a, b))", "x a, b;"),
        ("%put hello; %* nothing; x; /* &a */", "x; /* &a */"),
        ("%let d = %sysfunc(today()); x &d;", "x &d;"),
        ("%macro m; x; %if %sysevalf(1.5 > 1) %then y; %mend; %m", "%m"),
    ],
)  # fmt: skip
def test_macros_write_what_sas_writes(code, written):
    assert " ".join(carry_out(code).code.split()) == written


def test_lines_are_those_of_the_program():
    made = carry_out("%macro m;\n  data a;\n  set b;\n  run;\n%mend;\n\n%m\n%m\ndata c;\nset a;\nrun;")
    found = steps(statements(made.code, made.place))
    assert [(step.line, step.statements[0].call) for step in found] == [
        (2, "%m on line 7"),
        (2, "%m on line 8"),
        (9, ""),
    ]


def test_damaged_programs_still_give_files_that_python_can_read():
    """Words are taken out, doubled or changed at random."""
    chance = random.Random(48)
    texts = [file.read_text(encoding="utf-8") for file in sorted(SAMPLES.glob("*.sas"))]
    for _ in range(600):
        words = re.findall(r"\s+|\w+|.", chance.choice(texts), re.S)
        for _ in range(chance.randint(1, 4)):
            place = chance.randrange(len(words))
            odd = [
                ";",
                "(",
                ")",
                "%",
                "&x",
                "'",
                '"',
                "=",
                "end",
                "do",
                "*",
                "%end",
                "%if",
                "{",
                ".",
                "8",
                chance.choice(words),
            ]
            words[place : place + chance.randint(0, 2)] = [chance.choice(odd)] if chance.random() < 0.7 else []
        made = program.draft("odd.sas", "".join(words))
        program.report([made])
        if not made.error:
            ast.parse(program.module(made))
            ast.parse(program.test_file(made))
