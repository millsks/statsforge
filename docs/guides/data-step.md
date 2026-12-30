# Convert DATA steps

Some DATA step habits have no direct match in pandas, and the obvious replacement gives wrong numbers without an error. These helpers keep SAS's rules. They work on whole tables, so they're fast. For everyday steps, PROC SQL and other PROCs, start with [Convert SAS programs](convert-sas-programs.md).

```python
from statsforge_sas import datastep as ds
```

**These haven't been checked against SAS itself yet.** They follow the SAS documentation, and tests compare them with a DATA step written out row by row. If you have SAS, [you can help check them](../../packages/sas-compat/sas-checks/README.md). Until then, [compare your own results with SAS](compare-with-sas.md) before you rely on them.

## Which one to use

| SAS | Statsforge | What goes wrong in plain pandas |
| --- | --- | --- |
| `proc sort; by region descending id;` | `ds.sort(t, ["region", "id"], descending=["id"])` | Missing values go last, and ties can change order |
| `nodupkey` | `ds.sort(t, "region", nodupkey=True)` | |
| `merge a(in=x) b(in=y); by id;` | `ds.merge(a, b, by="id", flags=["x", "y"])` | `a.merge(b)` pairs every repeat with every other, and renames shared columns |
| `first.id`, `last.id` | `ds.first_last(t, by="id")` | Every missing value looks like a new group |
| `total + amount;` | `ds.running(t["amount"], "sum", reset=first)` | `cumsum` leaves a gap at each missing value |
| `retain` with `min`, `max` or the latest value | `ds.running(t["amount"], "max", reset=first)` | Gaps, as above |
| `lag(amount)` | `ds.lag(t["amount"])` | |
| `if type = 'D' then x = lag(amount);` | `ds.lag(t["amount"], when=t["type"] == "D")` | `shift` gives the row before, not the last row where LAG ran |
| `array q{4} q1-q4;` | `ds.columns(t, "q1-q4")` | |
| `sum(of q1-q4)`, and `mean`, `min`, `max`, `n`, `nmiss` | `ds.row_sum(t[ds.columns(t, "q1-q4")])`, and so on | `sum` gives 0 when everything is missing |
| `round(amount, 0.01)` | `ds.round_to(t["amount"], 0.01)` | `round` sends halves to the even number, so 2.5 becomes 2 |
| `if score < 600` | `ds.holds(t["score"], "<", 600)` | A missing score is less than 600 in SAS, but not in pandas |
| `intnx('month', d, 1, 'same')` | `ds.intnx("month", t["d"], 1, "same")` | |
| `intck('month', a, b)` | `ds.intck("month", t["a"], t["b"])` | Dividing days by 30 counts something else |
| A date kept as a number | `ds.from_sas_date(t["n"])`, `ds.to_sas_date(t["d"])` | Dates are 3,653 days off, because Python counts from 1970 |

`ds.running` also has `count`, `first` and `last`. `ds.dif` is DIF. There are datetime and time versions of the date conversions.

## An example

This SAS step follows each customer's balance:

```sas
data balances;
  merge customers(in=a) payments(in=b);
  by customer_id;
  if a and b;
  previous = lag(amount);
  if first.customer_id then do;
    balance = 0;
    previous = .;
  end;
  balance + amount;
run;
```

In Python:

```python
t = ds.merge(customers, payments, by="customer_id", flags=["a", "b"])
t = t[t["a"] & t["b"]]
first = ds.first_last(t, by="customer_id")["first.customer_id"]
t["previous"] = ds.lag(t["amount"]).mask(first)
t["balance"] = ds.running(t["amount"], "sum", reset=first)
```

## Merges

`ds.merge` sorts the tables itself. Two things in a match-merge surprise people, so you get a warning when they happen:

- **Both tables have the same column.** Each row gets the value that was read last. When one table has a single row for a customer, that row is read once, so its value counts only on the customer's first row.
- **Both tables repeat a customer.** SAS puts the rows side by side in order. It doesn't make every combination. That's usually a mistake in the program, so check what was meant.

## Missing values

Python has one missing value for numbers, and SAS has 28. When a dataset uses the special ones, such as `.A`, reading it shows a warning. To keep them:

```python
t = lib("risk")["scores"].read(special_missing=True)
refused = t["score_missing"] == "A"
```

This adds a column with the letter next to each column that has any. The helpers treat all of them as the same missing value. So `ds.holds(t["score"], "=", None)` is True for `.A` as well, while `score = .` isn't in SAS.

[Transport files](read-sas-files.md#what-can-be-read) can hold special missing values too, but reading them loses the difference without a warning.

## Other differences from SAS

- **Long text is kept.** In a SAS merge, the first table decides how long a text column can be, and longer values are cut.
- **Order of accented letters.** Text sorts by Unicode, like SAS in a UTF-8 session. Other SAS encodings can order accented letters differently.
- **Intervals.** `intck` and `intnx` know day, week, month, qtr, semiyear and year. Others, such as `weekday` or `month3`, are refused.
- **Logic that depends on its own result.** If a retained value is used to work out the next one in a way that `ds.running` doesn't cover, write a loop. It's slower, and it's right.
