# ruff: noqa: E501, S102, S311, S608
"""Drafts of SAS programs give what SAS gives.

There is no SAS here. Each DATA step runs twice on the same made-up data: as a draft, and row by row in sas_rows.py.
"""

import random
import re
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from statsforge.draft.program import draft, module, write
from statsforge_sas import drafts

sys.path.insert(0, str(Path(__file__).parent))
import sas_rows  # noqa: E402

STEPS = {
    "choices": """data out; set a; length band $8;
        if missing(x) then band = 'Unknown'; else if x < 2 then band = 'Low'; else if x <= 4 then band = 'Medium';
        else band = 'High'; run;""",
    "cut": "data out; set a; if x > 2 then c = 'Yes'; else c = 'Never'; run;",
    "missing is lowest": "data out; set a; if x < y then s = 1; else s = 0; if x <= . then m = 1; z = (x <= y); run;",
    "signs": "data out; set a; if x ne y then p = 1; if x = y then q = 1; if x > y then r = 1; if x >= y then o = 1; run;",
    "not": "data out; set a; if not (x < 3) then p = 1; if not (x = 3 or y > 2) then q = 1; run;",
    "two rules": "data out; set a; if 1 <= x < 4 and g in ('A', 'B') then p = x * 2; else p = y - 1; run;",
    "in": "data out; set a; if x in (1, 3:5, .) then p = 1; if g not in ('A', ' ') then q = 1; run;",
    "nested": """data out; set a; if g = 'A' then do; if x > 2 then p = 1; else if x > 1 then p = 2; q = x + 1; end;
        else do; p = 9; if y = . then delete; end; run;""",
    "select": """data out; set a; select (g); when ('A') p = 1; when ('B', 'C') do; p = 2; q = x; end; otherwise p = 0; end;
        run;""",
    "select without a value": "data out; set a; select; when (x > 3) p = 1; when (y > 3) p = 2; otherwise; end; run;",
    "filter and drop": "data out(drop=y); set a; if x > 1; if g = 'C' then delete; z = x / y; drop d; run;",
    "where": "data out; set a(where=(x > 1 or g = 'A') rename=(y=w)); where w ne 2; z = x + w; run;",
    "keep": "data out; set a(keep=id x g); keep id x; rename x = value; run;",
    "sum statement": "data out; set a; total + x; n + 1; run;",
    "running by group": """data out; set a; by id; retain most least; if first.id then do; total = 0; n = 0; most = .; least = .; end;
        total + x; n + 1; most = max(most, x); least = min(least, y); if last.id; run;""",
    "other start": "data out; set a; by id; if first.id then total = 10; total + x; run;",
    "start": "data out; set a; retain total 5; total = sum(total, x); run;",
    "sums in branches": """data out; set a; by id; if first.id then b = 0; if g = 'A' then b + x; else if g = 'B' then b + (-y);
        run;""",
    "a part that changes": "data out; set a; total + x; x = x + y; if g = 'A' then total + x; run;",
    "held": "data out; set a; retain seen; if g = 'B' then seen = x; run;",
    "count until": "data out; set a; by id; if first.id then k = 0; if x > 2 then k + 1; if k > 1 then p = 1; run;",
    "lag": "data out; set a; before = lag(x); two = lag2(x); change = dif(y); if g = 'A' then other = lag(y); run;",
    "lag in an else": "data out; set a; if x > 2 then p = 1; else p = lag(x); run;",
    "lag first": "data out; set a; by id; before = lag(x); if first.id then before = .; gap = x - before; run;",
    "first and last": """data out; set a; by id g; p = first.id; q = last.id; r = first.g; s = last.g; if first.g and last.g then
        alone = 1; run;""",
    "two tables": "data out few(keep=id x); set a; if x > 2 then output few; output out; x = x + 1; run;",
    "split": "data low high; set a; if x < 3 then output low; else output high; run;",
    "rows from one": "data out; set a; do i = 1 to 3; z = x * i; output; end; run;",
    "arrays": """data out; set a; array v{2} x y; array w{2}; do i = 1 to 2; w{i} = v{i} * 10; if v{i} = . then v{i} = 0; end;
        drop i; run;""",
    "array place": """data out; set a; by id; array q{4} q1-q4; retain q1-q4; if first.id then do i = 1 to 4; q{i} = 0; end;
        q{qtr(d)} = sum(q{qtr(d)}, x); drop i; if last.id; run;""",
    "array place, no retain": "data out; set a; array q{4}; q{qtr(d)} = x; total = sum(of q{*}); run;",
    "array with dim": "data out; set a; array v{*} x y; n = 0; do i = 1 to dim(v); if v{i} > 2 then n = n + 1; end; run;",
    "merge": """data out; merge a(in=ina) b(in=inb); by id; if ina and not inb then only = 1; both = ina and inb; z = sum(x, k);
        run;""",
    "merge, keep both": "data out; merge a(in=ina) b(in=inb); by id; if ina and inb; z = k * x; run;",
    "merge, same column": "data out; merge a(keep=id x) c; by id; run;",
    "stack": "data out; set b(in=inb) c; from = inb; run;",
    "stack by": "data out; set b c; by id; f = first.id; run;",
    "last row": "data out; set a end=last; n = _n_; total + x; if last then p = 1; run;",
    "last row, filter": "data out; set a end=last; if _n_ > 2; total + x; if last or _n_ = 4; run;",
    "numbers": """data out; set a; p = round(x / 3, .01); q = int(-y / 2); r = mod(x, 2); s = abs(-x); t = sqrt(y); u = log(x);
        v = x ** 2; w = floor(x / 2) + ceil(y / 2); z = -x + 3 * (y - 1) / 2; run;""",
    "across": """data out; set a; p = sum(x, y); q = mean(x, y, 3); r = max(x, y); s = n(x, y); t = nmiss(x, y);
        u = sum(of x y); v = coalesce(x, y, 0); w = ifn(x > y, 1, 2); run;""",
    "text": """data out; set a; p = upcase(name); q = scan(name, 2); r = substr(name, 1, 3); s = length(name); t = index(name, 'a');
        u = compress(name); v = tranwrd(name, 'an', 'XX'); w = catx('-', g, name); z = cats(g, x); run;""",
    "text conditions": "data out; set a; if name =: 'an' then p = 1; if g = ' ' then q = 1; if g > 'A' then r = 1; run;",
    "trim and join": "data out; set a; p = trim(name) || '/' || g; run;",
    "length": "data out; set a; length s $3; s = name; if g = 'A' then s = 'abcdef'; run;",
    "dates": """data out; set a; y1 = year(d); m = month(d); k = qtr(d); days = d - '01JAN2026'd; if d >= '01JUN2026'd then p = 1;
        next = d + 30; run;""",
    "months": """data out; merge a b; by id; m = intck('month', d, '15AUG2026'd); if m < 3 then soon = 1; if m > 5 then late = 1;
        first = intnx('month', d, 1); last = intnx('month', d, x, 'end'); same = intnx('month', d, 1, 'same'); run;""",
    "true and false": "data out; set a; p = (x > 2) + (y > 2); if x then q = 1; if not x then r = 1; if x and y then s = 1; run;",
    "missing": "data out; set a; if missing(x) or missing(g) then p = 1; x = .; if y = . then y = 0; run;",
    "divide": "data out; set a; p = x / (y - 2); q = (x + y) / 2; r = x / y / 2; run;",
    "retain for order": "data out; retain id d x; set a; run;",
    "several changes": "data out; set a; x = x + 1; if x > 3 then x = x * 2; else x = 0; y = x; run;",
}


def made_up(seed: int) -> dict:
    """Small tables with many missing values and ties."""
    chance = random.Random(seed)

    def one(values, gone=0.25):
        return None if chance.random() < gone else chance.choice(values)

    a = [
        {
            "id": chance.randint(1, 4),
            "g": one(["A", "B", "C"]),
            "x": one([1.0, 2.0, 3.0, 4.0, 5.0]),
            "y": one([0.5, 2.0, 3.0, 4.0]),
            "name": one(["anna maria", "bob", "jan de-wit", "ana"]),
            "d": datetime(2026, 1, 1) + timedelta(days=chance.randint(0, 364)),
        }
        for _ in range(chance.choice([0, 1, 7, 15]) if seed else 12)
    ]
    a.sort(key=lambda row: (row["id"], row["g"] or ""))
    b = [{"id": place, "k": one([10.0, 20.0])} for place in range(1, 6) if chance.random() < 0.7]
    c = [{"id": place, "x": one([7.0, 8.0])} for place in range(1, 6) if chance.random() < 0.7]
    return {"a": a, "b": b, "c": c}


KINDS = {
    "id": "int64",
    "g": "str",
    "x": "float64",
    "y": "float64",
    "name": "str",
    "d": "datetime64[us]",
    "k": "float64",
}


def frames(tables: dict) -> dict:
    columns = {"a": ["id", "g", "x", "y", "name", "d"], "b": ["id", "k"], "c": ["id", "x"]}
    return {
        name: pd.DataFrame(rows, columns=columns[name]).astype({one: KINDS[one] for one in columns[name]})
        for name, rows in tables.items()
    }


def run_draft(code: str, tables: dict) -> dict:
    made = draft("program.sas", code)
    assert not made.error, made.error
    assert not made.marked, [part.why for part in made.marked]
    text = module(made)
    place: dict = {"__name__": "draft"}
    exec(compile(text, "draft", "exec"), place)
    return place["program"](*(tables[name] for name in made.inputs))


def plain(rows, columns) -> list:
    """Rows in one form, so that both ways can be compared."""

    def value(one):
        if one is None or one is pd.NaT or one != one or one == "":
            return None
        if isinstance(one, str):
            return one
        return pd.Timestamp(one).isoformat() if hasattr(one, "year") else round(float(one), 9)

    return [{name: value(row.get(name)) for name in columns} for row in rows]


@pytest.mark.parametrize("name", STEPS)
def test_data_step_gives_what_sas_gives(name):
    for seed in range(25):
        tables = made_up(seed)
        results = run_draft(STEPS[name], frames(tables))
        expected = sas_rows.run(STEPS[name], tables)
        assert set(results) == set(expected)
        for table, rows in expected.items():
            found = results[table].to_dict("records")
            columns = sorted({column for row in rows for column in row} | (set(results[table]) if rows else set()))
            assert plain(found, columns) == plain(rows, columns), f"data {seed}, table {table}"
            if rows:  # a column that only one of them has
                assert set(results[table]) == set(rows[0]) | (set(results[table]) & set(columns)), seed
                assert set(rows[0]) <= set(results[table])


def made_up_step(chance: random.Random) -> str:
    """A DATA step from random statements."""

    def number():
        return chance.choice(
            ["x", "y", "x", "p", "q", "k", "1", "2.5", ".", "lag(x)", "sum(x, p)", "x + y", "p * 2", "abs(y)"]
        )

    def test():
        plain = chance.choice(
            ["x > 2", "y <= 3", "x = .", "g = 'A'", "g ne 'B'", "x < y", "p", "first.id", "last.id", "x in (1, .)"]
        )
        more = chance.choice(["", "", " and y > 1", " or g = 'C'"])
        return f"not ({plain})" if chance.random() < 0.15 else plain + more

    def simple():
        return chance.choice(
            [
                f"{chance.choice('pqxy')} = {number()};",
                f"w = {chance.choice(['g', 'name', chr(39) + 'abc' + chr(39), 'upcase(g)'])};",
                f"total + {chance.choice(['x', 'y', '1', '(-x)'])};",
                "if first.id then total = 0;",
                f"most = max(most, {chance.choice(['x', 'y'])});",
                "if first.id then most = .;",
                f"v{{{chance.choice(['1', '2', 'i', 'qtr(d)'])}}} = {number()};",
                f"do i = 1 to 4; v{{i}} = {number()}; end;",
            ]
        )

    def statement(depth=0):
        kind = chance.random()
        if kind < 0.45 or depth > 1:
            return simple()
        if kind < 0.85:
            inner = " ".join(statement(depth + 1) for _ in range(chance.randint(1, 3)))
            text = f"if {test()} then do; {inner} end;"
            if chance.random() < 0.5:
                text += f" else {chance.choice([simple(), f'do; {statement(depth + 1)} end;'])}"
            return text if text.count("else do i") == 0 else simple()
        if kind < 0.9:
            return f"if {test()} then delete;"
        return "output;" if kind < 0.94 else f"if {test()};" if not depth else simple()

    source = chance.choice(["set a;", "set a;", "merge a(in=ina) b(in=inb);", "merge a c(rename=(x=q));", "set a c;"])
    begin = f"data out; {source} by id; retain most; array v{{4}};"
    return " ".join([begin, *(statement() for _ in range(chance.randint(2, 6))), "run;"])


def test_random_steps_give_what_sas_gives():
    chance, compared = random.Random(48), 0
    for number in range(900):
        code = made_up_step(chance)
        made = draft("program.sas", code)
        if made.marked:
            continue
        tables = made_up(number)
        try:
            results = run_draft(code, frames(tables))
        except KeyError:  # a column that nothing makes. In SAS it's missing, with a note.
            continue
        except ValueError as stopped:  # a draft that says that it can't do this
            assert any(
                why in str(stopped) for why in ("SAS keeps the change", "SAS reads it", "SAS stops there too")
            ), code
            continue
        expected = sas_rows.run(code, tables)["out"]
        columns = sorted({column for row in expected for column in row})
        found = plain(results["out"].to_dict("records"), columns)
        assert found == plain(expected, columns), f"data {number}: {code}"
        compared += 1
    assert compared > 80


# --- Other steps, where the conversion guide and small examples say what comes out --------------------------


ROOT = Path(__file__).resolve().parents[1]


def test_drafts_agree_with_the_conversion_guide():
    guide = (ROOT / "docs" / "guides" / "convert-sas-programs.md").read_text(encoding="utf-8")
    names, tested = {"__name__": "guide"}, set()
    blocks = re.findall(r"```(sas|python)\n(.*?)```", guide, re.S)
    for kind, code in blocks:
        if kind == "python":
            exec(compile(code, "guide", "exec"), names)
    for kind, code in blocks:
        made = draft("program.sas", code) if kind == "sas" else None
        if not made or made.error or made.marked or not made.outputs:
            continue
        place = {"__name__": "draft"}
        exec(compile(module(made), "draft", "exec"), place)
        results = place["program"](*(names[name] for name in made.inputs))
        for name, table in results.items():
            if name in names and name != "customers":
                ours = table[[column for column in table if column in names[name]]]
                theirs = names[name].reset_index(drop=True)
                assert list(ours) == list(theirs), name
                rows = [plain(part.to_dict("records"), list(theirs)) for part in (ours, theirs)]
                assert rows[0] == rows[1], name
                tested.add(name)
    assert tested >= {
        "deposits",
        "bands",
        "large",
        "small",
        "everything",
        "ordered",
        "latest",
        "totals",
        "stats",
        "regions",
    }


def test_the_guide_shows_what_a_draft_looks_like():
    guide = (ROOT / "docs" / "guides" / "draft-python.md").read_text(encoding="utf-8")
    sas, python = re.search(r"```sas\n(.*?)```\n\n```python\n(.*?)```", guide, re.S).groups()
    assert python in module(draft("bands.sas", sas))


SALES = pd.DataFrame(
    {
        "id": [1, 2, 3, 4, 5, 6],
        "region": ["EAST", "WEST", "EAST", None, "WEST", "EAST"],
        "kind": ["a", "a", "b", "b", "b", "a"],
        "amount": [10.0, 20.0, None, 40.0, 50.0, 60.0],
        "day": pd.to_datetime(["2026-01-05", "2026-01-20", "2026-02-01", "2026-02-14", "2026-03-01", "2026-03-31"]),
    }
)
FEW = {"few": pd.DataFrame({"id": [2, 2, 9, None], "extra": ["x", "y", "z", "w"]})}


@pytest.mark.parametrize(
    "code, expected",
    [
        ("proc sort data=sales out=out; by descending amount id; run;", "id: 6 5 4 2 1 3"),
        ("proc sort data=sales(keep=region id) out=out nodupkey; by region; run;", "id: 4 1 2"),
        ("proc sort data=sales out=out; where kind = 'a'; by id; run;", "id: 1 2 6"),
        (
            "proc means data=sales noprint nway; class region; var amount; output out=out sum=total n(amount)=n; run;",
            "region: EAST WEST; _type_: 1 1; _freq_: 3 2; total: 70 70; n: 2 2",
        ),
        (
            "proc means data=sales noprint nway missing; class region; var amount; output out=out(drop=_type_) max=; run;",
            "region: . EAST WEST; _freq_: 1 3 2; amount: 40 60 50",
        ),
        (
            "proc summary data=sales; var amount id; output out=out mean= sum(id)=ids / autoname; run;",
            "_type_: 0; _freq_: 6; amount_mean: 36; id_mean: 3.5; ids: 21",
        ),
        (
            "proc sort data=sales; by region; run; proc means data=sales noprint; by region; var amount; "
            "output out=out n=n; run;",
            "region: . EAST WEST; _type_: 0 0 0; _freq_: 1 3 2; n: 1 2 2",
        ),
        (
            "proc freq data=sales noprint; tables region / out=out; run;",
            "region: . EAST WEST; count: 1 3 2; percent: . 60 40",
        ),
        (
            "proc freq data=sales noprint; tables region*kind / missing out=out; weight id; run;",
            "region: . EAST EAST WEST WEST; kind: b a b a b; count: 4 7 3 2 5",
        ),
        (
            "proc transpose data=sales out=out(drop=_name_) prefix=k_; by id; id kind; var amount; run;",
            "",
        ),
        (
            "proc transpose data=sales out=out prefix=K_; by id; id kind; var amount; run;",
            "id: 1 2 3 4 5 6; _name_: amount amount amount amount amount amount; k_a: 10 20 . . . 60; k_b: . . . 40 50 .",
        ),
        ("data part; set sales; if id > 4; run; proc append base=part data=sales(obs=2) force; run;", ""),
        (
            """proc format; value $r 'EAST' = 'E' 'WEST' = 'W' ' ' = '?'; value size low -< 20 = 'small' 20 - 40 = 'middle'
            other = 'rest'; run; data out; set sales; r = put(region, $r.); s = put(amount, size.); keep r s; run;""",
            "r: E W E ? W E; s: small middle rest middle rest rest",
        ),
        (
            """%let top = 30; %macro part(k, low=0); data out_&k; set sales; where kind = "&k" and amount > &low; keep id; run;
            %mend; %part(a) %part(b, low=&top) data out; set out_a out_b; run;""",
            "id: 1 2 6 4 5",
        ),
        (
            "%macro all; data out; set %do i = 1 %to 2; sales(obs=&i keep=id) %end; ; run; %mend; %all",
            "id: 1 1 2",
        ),
        (
            "proc sql; create table out as select a.id, b.extra from sales a left join few b on a.id = b.id where a.id < 4 "
            "order by a.id desc, extra; quit;",
            "id: 3 2 2 1; extra: . x y .",
        ),
        (
            "proc sql; create table out as select region, sum(amount) as total from sales group by region; quit;",
            "region: . EAST WEST; total: 40 70 70",
        ),
        (
            "proc sql; create table out as select id, amount / sum(amount) as part from sales where kind = 'a' "
            "group by region; quit;",
            "id: 1 6 2; part: 0.142857143 0.857142857 1",
        ),
        ("proc sql; create table out as select id from sales where amount < 20; quit;", "id: 1 3"),
        ("proc sql; create table out as select id from sales where region ne 'EAST' order by id; quit;", "id: 2 4 5"),
        (
            "proc sql; create table out as select id from sales where region not in ('EAST') and not (amount >= 50); quit;",
            "id: 2 4",
        ),
        ("proc sql; create table out as select distinct region from sales; quit;", "region: . EAST WEST"),
        ("proc sql outobs=2; create table out as select id from sales order by id desc; quit;", "id: 6 5"),
        (
            "proc sql; create table out as select id, round(amount / 7, .1) as r, intck('month', day, '31DEC2026'd) as m, "
            "case kind when 'a' then 1 else 2 end as k from sales where id in (select id from few) order by id; quit;",
            "id: 2; r: 2.9; m: 11; k: 1",
        ),
        ("data out; set sales(where=(day >= '01FEB2026'd) keep=id day) ; drop day; run;", "id: 3 4 5 6"),
    ],
)
def test_other_steps(code, expected):
    made = draft("program.sas", code)
    if not expected:  # has an option that it says no to, or only has to run
        if made.marked:
            assert "options" in made.marked[0].why
            return
    results = run_draft(code, {"sales": SALES, **FEW})
    wanted = {}
    for part in filter(None, expected.split("; ")):
        name, _, values = part.partition(": ")
        wanted[name] = [None if value == "." else value for value in values.split(" ")]
    if not wanted:
        assert results["part"]["id"].tolist() == [5, 6, 1, 2]
        return
    found = results["out"].reset_index(drop=True)
    for name, values in wanted.items():
        shown = [
            None if value is None or value != value else f"{value:.9g}" if not isinstance(value, str) else value
            for value in found[name]
        ]
        assert shown == values, name


def test_models_and_printed_tables(capsys):
    code = """title 'By region'; proc print data=sales(obs=2) noobs; var region id; run;
        proc means data=sales n sum maxdec=1; class region; var amount; format region $2.; run;
        title; proc freq data=sales order=freq; tables region region*kind / chisq norow nocol nopercent; run;
        proc reg data=sales; model amount = id / vif; output out=fitted p=guess r=left; run; quit;
        proc univariate data=sales; var amount; histogram amount; run;
        proc contents data=sales; run;
        proc sql; select region, count(*) as n from sales group by region; quit;"""
    results = run_draft(code, {"sales": SALES})
    assert list(results["fitted"])[-2:] == ["guess", "left"]
    printed = capsys.readouterr().out
    assert "By region" in printed and "EAST" in printed and "WE" in printed


REFUSED = {
    "data out; set a; array v{*} _numeric_; run;": "",
    "data out; do i = 1 to 3; output; end; run;": "no SET",
    "data out; infile 'x'; input a; run;": "no SET",
    "data out; set a; if _n_ = 1 then set b; run;": "several places",
    "data out; merge a b; run;": "without BY",
    "data out; set a; x = input(y, mystery8.); run;": "MYSTERY8",
    "data out; set a; call symputx('n', 1); run;": "CALL",
    "data out; set a; x = lag(y); if z then w = ranuni(1); run;": "RANUNI",
    "data out; set a; if first.id then n = 1; run;": "without BY",
    "data out; set a; total = total + x; retain total 0; run;": "its own value",
    "data out; set &lib..a; run;": "&lib",
    "data out; set a; if x = .A then y = 1; run;": ".A",
    "data out; set a; x = y || 'a'; run;": "spaces",
    "data out; set a; if not x = 1 then y = 1; run;": "NOT",
    "data out; set a; y = x <> 2; run;": "MAX",
    "data out; set a; do while (x < 3); x + 1; end; run;": "WHILE",
    "data out; set a; if x then goto end; end: run;": "",
    "data out; set a; x = '5' * 2; run;": "text",
    "proc means data=a noprint; class g; var x; output out=out sum=; run;": "NWAY",
    "proc means data=a; var x; weight w; run;": "WEIGHT",
    "proc tabulate data=a; class g; table g; run;": "TABULATE",
    "proc logistic data=a; model y = x; run;": "EVENT=",
    "proc sql; select count(*) into :n from a; quit;": "INTO",
    "proc sql; insert into a values (1); quit;": "INSERT",
    "proc sql; create table out as select soundex(x) as y from a; quit;": "SOUNDEX",
    "proc sql; create table out as select sum(x) from a; quit;": "no name",
    "%include 'other.sas';": "another program",
    "%nightly(2026)": "isn't in this file",
    "x 'rm file';": "command",
}


@pytest.mark.parametrize("code", REFUSED)
def test_what_it_cant_convert_is_marked(code):
    made = draft("program.sas", code)
    assert made.marked and REFUSED[code].lower() in made.marked[0].why.lower(), made.marked[0].why
    text = module(made)
    compile(text, "draft", "exec")
    assert f"# NOT CONVERTED: {made.marked[0].why}" in text
    assert f"#     {made.marked[0].original}" in text


def test_a_draft_stops_at_a_table_it_cant_make():
    made = draft("program.sas", "data one; infile 'x'; run; proc print data=one; run; data two; set one; run;")
    place = {"__name__": "draft"}
    exec(compile(module(made), "draft", "exec"), place)
    with pytest.raises(drafts.NotConverted, match="Line 1 of the SAS program"):
        place["program"]()


def test_values_that_only_exist_while_sas_runs_are_never_used():
    code = "%let n = 5; proc sql noprint; select count(*) into :n from a; quit; data out; set a; if x > &n; run;"
    assert "&n" in draft("program.sas", code).marked[-1].why
    code = "%let n = 5; data _null_; set a; call symputx('n', x); run; data out; set a; if x > &n; run;"
    assert "&n" in draft("program.sas", code).marked[-1].why
    code = "%let n = 5; %macro m; %let n = %sysfunc(today()); %other; %if &n %then %do; %end; %mend; %m data o; set a(obs=&n); run;"
    assert "&n" in draft("program.sas", code).marked[-1].why


@pytest.mark.parametrize(
    "code, tables, why",
    [
        ("data out; set a; total + x; run;", {"total": [1.0], "x": [1.0]}, "already has 'total'"),
        ("data out; set a; if x = 1; run;", {"x": ["1"]}, "expects numbers in 'x'"),
        ("data out; set a(where=(x = '1')); run;", {"x": [1]}, "expects text in 'x'"),
        (
            "data out; set a; if y then c = 'abc'; else c = 'abcdef'; run;",
            {"y": [1], "c": ["abcdef"]},
            "its length there",
        ),
        ("data out; set a; x = 1; run;", {"X": [1], "x": [2]}, "Capital letters"),
    ],
)
def test_a_draft_stops_where_the_data_changes_the_answer(code, tables, why):
    with pytest.raises((ValueError, TypeError), match=why):
        run_draft(code, {"a": pd.DataFrame(tables)})


@pytest.mark.parametrize("text", ['"', '"""', "\\", "\\n", '""" + x + """', "{x}", "#"])
def test_odd_texts_stay_as_they_are(text):
    more = ", ".join(f"id + {place} as name{place}" for place in range(12))
    for columns in (f"'{text}' as x", f"'{text}' as x, {more}"):  # on one line, and on several
        results = run_draft(f"proc sql; create table out as select {columns} from sales; quit;", {"sales": SALES})
        assert results["out"]["x"].unique().tolist() == [text]
    results = run_draft(f"title '{text}'; data out; set sales; x = '{text}'; run;", {"sales": SALES})
    assert results["out"]["x"].unique().tolist() == [text]


def test_tables_get_plain_numbers_and_small_names():
    given = pd.DataFrame(
        {
            "A": pd.array([1, None], dtype="Int64"),
            "b": pd.array([True, None], dtype="boolean"),
            "c": [Decimal("1.5"), None],
            "d": ["x ", " "],
            "e": [datetime(2026, 1, 5).date(), None],
            "f": [True, False],
            "g": pd.to_timedelta(["3 days", None]),
        }
    )
    made = drafts.table(given)
    assert list(made) == list("abcdefg")
    assert [str(kind) for kind in made.dtypes] == [
        "float64",
        "float64",
        "float64",
        "str",
        "datetime64[us]",
        "int64",
        "float64",
    ]
    assert made["d"].tolist()[0] == "x" and made["d"].isna().tolist() == [False, True] and made["g"][0] == 3
    with pytest.raises(TypeError, match="length of time"):
        drafts.table(pd.DataFrame({"g": pd.to_timedelta(["3 hours"])}))


def test_passwords_stay_out(tmp_path):
    code = "%let db_password = Hidden1;\nlibname x oracle user=me password='Hidden2';\nproc sql; connect to oracle\n(password=Hidden3); quit; data a; set x.b; y = \"&db_password\"; run;"
    (tmp_path / "load.sas").write_text(code)
    write(tmp_path, tmp_path / "out")
    for file in (tmp_path / "out").iterdir():
        text = file.read_text(encoding="utf-8")
        assert "Hidden2" not in text and "Hidden3" not in text, file


def sample_tables() -> dict:
    chance = random.Random(3)
    customers = pd.DataFrame(
        {
            "customer_id": range(1, 61),
            "region": [chance.choice(["EAST", "WEST", "NORTH"]) for _ in range(60)],
            "segment": [chance.choice(["PERSONAL", "BUSINESS"]) for _ in range(60)],
            "score": [None if chance.random() < 0.1 else float(chance.randint(500, 800)) for _ in range(60)],
            "opened": [pd.Timestamp("2015-01-01") + pd.Timedelta(days=chance.randint(0, 3000)) for _ in range(60)],
        }
    )
    rows = [
        {
            "customer_id": chance.randint(1, 55),
            "posted": pd.Timestamp("2026-01-01") + pd.Timedelta(days=chance.randint(0, 364)),
            "amount": None if chance.random() < 0.05 else round(chance.uniform(5, 900), 2),
            "type": chance.choice(["D", "P"]),
            "flagged": int(chance.random() < 0.1),
        }
        for _ in range(500)
    ]
    return {"customers": customers, "transactions": pd.DataFrame(rows)}


@pytest.mark.parametrize(
    "name", ["01_monthly_summary", "02_region_frequencies", "03_customer_totals", "06_risk_models"]
)
def test_sample_programs_run(name, capsys):
    made = draft(f"{name}.sas", (ROOT / "examples" / "sas-programs" / f"{name}.sas").read_text(encoding="utf-8"))
    assert not made.marked
    place = {"__name__": "draft"}
    exec(compile(module(made), "draft", "exec"), place)
    tables = sample_tables()
    results = place[name[3:]](*(tables[one] for one in made.inputs))
    if name.startswith("03"):
        paid = tables["transactions"].query("type == 'D'").groupby("customer_id")["amount"].sum()
        found = results["customer_totals"].set_index("customer_id")["deposits"]
        assert (found[found > 0] - paid[paid > 0]).abs().max() < 1e-6


def test_the_running_balance_matches_sas():
    """The hardest sample: a merge, RETAIN, FIRST., an array and two outputs."""
    code = (ROOT / "examples" / "sas-programs" / "04_running_balance.sas").read_text(encoding="utf-8")
    step = "data work.balances" + code.split("data work.balances")[1].split("run;")[0] + "run;"
    step = step.replace("work.", "").replace("  format next_review date9. balance largest change dollar12.2;\n", "")
    tables = sample_tables()
    tables["transactions"] = tables["transactions"].sort_values(["customer_id", "posted"], kind="stable")
    step = re.sub(r"\n  months_open.*?;\n  next_review.*?;", "", step).replace(" months_open", "")
    results = run_draft(step, {"customers_sorted": tables["customers"], "transactions_sorted": tables["transactions"]})
    rows = {
        f"{name}_sorted": [{k: None if v != v else v for k, v in row.items()} for row in frame.to_dict("records")]
        for name, frame in tables.items()
    }
    expected = sas_rows.run(step, rows)
    for name, wanted in expected.items():
        columns = sorted(wanted[0])
        assert plain(results[name].to_dict("records"), columns) == plain(wanted, columns)
    assert len(expected["balances"]) > 400


def test_a_drafts_own_test_compares_with_tables_from_sas(tmp_path, monkeypatch):
    """Parquet files stand in for the ones that SAS saves."""
    (tmp_path / "small totals.sas").write_text("data work.big; set work.a; where x > 1; y = x * 2; run;")
    write(tmp_path / "small totals.sas", tmp_path)
    for when in ("before", "after"):
        (tmp_path / "small_totals" / when).mkdir(parents=True)
    pd.DataFrame({"x": [1, 2, 3]}).to_parquet(tmp_path / "small_totals" / "before" / "a.parquet")
    pd.DataFrame({"x": [2, 3], "y": [4, 6]}).to_parquet(tmp_path / "small_totals" / "after" / "big.parquet")
    monkeypatch.syspath_prepend(str(tmp_path))
    place = {"__file__": str(tmp_path / "test_small_totals.py"), "__name__": "test_small_totals"}
    exec(compile((tmp_path / "test_small_totals.py").read_text(), "test", "exec"), place)
    place["test_same_as_sas"]()
    pd.DataFrame({"x": [2, 3], "y": [4, 7]}).to_parquet(tmp_path / "small_totals" / "after" / "big.parquet")
    with pytest.raises(AssertionError, match="big"):
        place["test_same_as_sas"]()
