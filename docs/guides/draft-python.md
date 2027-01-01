# Draft Python from SAS programs

`statsforge draft` writes a first Python version of a SAS program, and a test that compares it with SAS. It works with fixed rules. It doesn't use AI, needs no copy of SAS, and sends nothing over the network.

It converts a step only if it knows Python that gives the same result. Everything else is **marked with the line and the reason, and never guessed**. A person reviews each draft.

## Run it

The command needs Python 3.11 or later, on Linux, macOS or Windows. The drafts themselves run in a Statsforge session, or anywhere with the `statsforge_sas` library. PROC SQL also needs DuckDB, which the data science pack has.

```
pip install statsforge
statsforge draft path/to/programs --to drafts
```

Name one `.sas` file or a folder. Try it on the [nine examples](../../examples/sas-programs) first. For each program you get:

| File | What it is |
| --- | --- |
| `customer_totals.py` | A function that takes the tables the program reads, and gives back the ones it makes |
| `test_customer_totals.py` | A test that compares each table with the one from SAS |
| `README.md` | For all programs: what is converted, what to do by hand, and what to check |

Running it again leaves drafts alone that somebody has changed. `--replace` writes over them.

## What a draft looks like

```sas
data work.bands;
  set risk.customers;
  length band $8;
  if missing(score) then band = 'Unknown';
  else if score < 600 then band = 'Low';
  else band = 'High';
run;

proc tabulate data=work.bands;
  class band;
  table band;
run;
```

```python
def bands(customers):
    """What bands.sas does. It gives back every table that the program makes, by its name in SAS."""
    customers = sas.table(customers)

    # DATA step, line 1
    t = customers.copy()
    sas.check(t, numbers=["score"])
    t["band"] = np.select(
        [
            sas.missing(t["score"]),
            ds.holds(t["score"], "<", 600),
        ],
        ["Unknown", "Low"],
        default="High",
    )
    bands = sas.table(t)

    # PROC TABULATE, line 9
    # NOT CONVERTED: PROC TABULATE isn't converted.
    #     proc tabulate data=work.bands;
    #       class band;
    #       table band;

    return {"bands": bands}
```

- **`# NOT CONVERTED`** is a step for you, with the original code. If it makes a table, the draft stops there with an error, because the steps after it need that table.
- **`# CHECK`** is converted, but something about it depends on your data.
- **`sas.check`** stops the draft where your data would make SAS do something else. For example, SAS turns the text `"5"` into a number if it must, and Python doesn't.

Small helpers such as `ds.holds` follow [SAS's rules](data-step.md) where pandas has others. They can stay in the finished program.

## What it converts

| Part | Converted | Marked |
| --- | --- | --- |
| DATA step | SET, MERGE with BY, WHERE, IF, SELECT, OUTPUT, DELETE, arrays, DO loops with fixed turns, FIRST. and LAST., LAG, sums, RETAIN with a running sum, maximum or minimum, about 50 functions | Hash objects, raw text files, PUT, CALL routines, GOTO, DO WHILE, special missing values such as `.A`, retained values that depend on themselves in other ways |
| PROC SQL | Joins, groups, totals beside single rows, subqueries, UNION, CASE, CALCULATED. It runs in DuckDB. | INTO, INSERT, UPDATE, and SQL in a database's own language |
| Other PROCs | SORT, PRINT, MEANS, SUMMARY, FREQ, FORMAT, TRANSPOSE, APPEND, REG, LOGISTIC, UNIVARIATE, CONTENTS, IMPORT and EXPORT of CSV and Excel | REPORT, TABULATE, PICTURE formats, ODS files, and all others |
| Macros | `%let`, and macros in the same file with parameters, `%if` and `%do`. Each call becomes ordinary code. | Macros from other files, `%include`, `%sysfunc`, and anything that depends on the data |

**A macro that is called ten times becomes ten copies of its steps.** That's exact, but long. During the review, make one function of them.

Options that could change a result are marked too, even if the rest of a step is familiar.

## Finish a draft

1. **Read the report,** and do the marked steps. The [conversion guide](convert-sas-programs.md) has Python for common ones.
2. **Say where the tables are.** At the end of the file, each input comes from `lib()`. Tables that were in WORK have a comment.
3. **Save the tables from SAS.** The test's first lines have SAS code that saves the inputs before the program runs, and the results after it. Put that folder beside the test.
4. **Add keys.** In the test, `KEYS` says which columns identify a row. Without them, rows are compared in order.
5. **Run the test:** `pytest drafts`. Without tables from SAS, it is skipped.

Then follow the steps in [Retire SAS programs](retire-sas-programs.md).

## How far to trust it

There is no SAS in this project, so no draft has been compared with SAS itself. Instead, tests run thousands of made-up DATA steps twice: as a draft, and with a slow second program that goes row by row as SAS does. Both have to give the same. That finds mistakes in the drafts, but not a misunderstanding that both share. **Your own comparison with SAS is the proof.**

SAS often leaves the order of rows open, for example after a join. A key in the test takes care of that.

Lines that look like they have a password are left out of the drafts. It can miss some, so look before you share them. Unlike the scanner's report, a draft contains your code.
