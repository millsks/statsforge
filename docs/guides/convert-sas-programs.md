# Convert SAS programs to Python

Statsforge doesn't run SAS programs, so each one has to be rewritten. This guide shows common SAS code beside Python that does the same, and the differences that change results without an error.

The Python here is run by a test, and prints what you see, without the row numbers. **It hasn't been checked against SAS yet**, so [compare your own results](compare-with-sas.md) before you rely on them. If you have SAS, [you can help check it](../../packages/sas-compat/sas-checks/README.md).

New to Python? Start with the [hands-on course](learn.md), which runs inside JupyterLab.

## Work in this order

1. **[Scan your programs](scan-sas-programs.md)** to see what they use and how hard each looks.
2. **Pick an easy one that people still use.** Many old programs can be retired instead.
3. **Save its results from SAS** as datasets, with the same input that you'll give Python.
4. **[Let Statsforge write a draft](draft-python.md).** It converts common steps, and marks the rest for you.
5. **Work one step at a time,** and check each step before the next. A wrong number is much easier to find that way.
6. **[Compare the results](compare-with-sas.md),** and keep the report as evidence.

## The tables in this guide

```python
import duckdb
import numpy as np
import pandas as pd
from statsforge_sas import datastep as ds
from statsforge_sas import formats as fm

customers = pd.DataFrame(
    {
        "customer_id": [1001, 1002, 1003, 1004],
        "region": ["EAST", "WEST", "EAST", None],
        "score": [640, 580, None, 720],
    }
)
payments = pd.DataFrame(
    {
        "customer_id": [1001, 1001, 1002, 1002, 1003, 1005],
        "paid": pd.to_datetime(["2026-01-05", "2026-01-20", "2026-01-09", "2026-02-11", "2026-02-01", "2026-02-03"]),
        "type": ["D", "D", "P", "D", "D", "P"],
        "amount": [120, 150.5, 980, None, 43.25, 15],
    }
)
```

One score, one region and one amount are missing on purpose. Your own tables come from a library, such as `lib("fraud")["payments"].read()`.

**Blank text needs one extra step.** In SAS, blank text is missing. When Statsforge reads a SAS file, blank text arrives as empty text, which Python doesn't count as missing. Change that right after reading:

```python
customers = customers.replace("", np.nan)
```

## DATA steps

### Filter rows and calculate columns

```sas
data deposits;
  set payments;
  where type = 'D';
  fee = amount * 0.01;
  drop type;
run;
```

```python
deposits = payments[payments["type"] == "D"].drop(columns="type")
deposits["fee"] = deposits["amount"] * 0.01
deposits
```

```text
 customer_id       paid  amount    fee
        1001 2026-01-05  120.00 1.2000
        1001 2026-01-20  150.50 1.5050
        1002 2026-02-11     NaN    NaN
        1003 2026-02-01   43.25 0.4325
```

### IF, THEN and ELSE

```sas
data bands;
  set customers;
  length band $8;
  if missing(score) then band = 'Unknown';
  else if score < 600 then band = 'Low';
  else if score < 700 then band = 'Medium';
  else band = 'High';
  keep customer_id score band;
run;
```

```python
bands = customers[["customer_id", "score"]].copy()
score = bands["score"]
bands["band"] = np.select(
    [score.isna(), score < 600, score < 700],
    ["Unknown", "Low", "Medium"],
    default="High",
)
bands
```

```text
 customer_id  score    band
        1001  640.0  Medium
        1002  580.0     Low
        1003    NaN Unknown
        1004  720.0    High
```

The first test that is true decides, as in SAS. **Always test for missing values first.** Without that line, SAS calls a missing score `Low`, and Python calls it `High`.

A [format](formats.md#put-words-in-place-of-values) does the same job, and the whole team can share it.

### Write to several tables

```sas
data large small;
  set payments;
  if amount >= 100 then output large;
  else output small;
run;
```

```python
is_large = payments["amount"] >= 100
large, small = payments[is_large], payments[~is_large]
small
```

```text
 customer_id       paid type  amount
        1002 2026-02-11    D     NaN
        1003 2026-02-01    D   43.25
        1005 2026-02-03    P   15.00
```

Use `~is_large` for the ELSE. The opposite test, `amount < 100`, would lose the row with a missing amount.

### Put tables on top of each other

```sas
data everything;
  set large small;
run;
```

```python
everything = pd.concat([large, small], ignore_index=True)
```

### Keep the last row for each customer

```sas
proc sort data=payments out=ordered;
  by customer_id paid;
run;

data latest;
  set ordered;
  by customer_id;
  if last.customer_id;
run;
```

```python
ordered = ds.sort(payments, ["customer_id", "paid"])
latest = ordered[ds.first_last(ordered, by="customer_id")["last.customer_id"]]
latest
```

```text
 customer_id       paid type  amount
        1001 2026-01-20    D  150.50
        1002 2026-02-11    D     NaN
        1003 2026-02-01    D   43.25
        1005 2026-02-03    P   15.00
```

For MERGE, RETAIN, LAG, arrays and running totals, see [Convert DATA steps](data-step.md).

## PROC SQL

Much of a PROC SQL step can stay SQL. DuckDB runs it in your session, on tables you've already read, and finds them by their Python names. It comes with the data science [pack](packs.md).

```sas
proc sql;
  create table totals as
  select c.region,
         count(p.amount) as n,
         sum(p.amount) as total,
         calculated total / calculated n as average
  from customers as c
       inner join payments as p
       on c.customer_id = p.customer_id
  group by c.region
  order by total desc;
quit;
```

```python
totals = duckdb.sql("""
    select c.region,
           count(p.amount) as n,
           sum(p.amount) as total,
           total / n as average
    from customers as c
         inner join payments as p
         on c.customer_id = p.customer_id
    group by c.region
    order by total desc
""").df()
totals
```

```text
region  n  total    average
  WEST  1 980.00 980.000000
  EAST  3 313.75 104.583333
```

The same in pandas:

```python
joined = customers.merge(payments, on="customer_id")
totals = joined.groupby("region", dropna=False)["amount"].agg(n="count", total="sum").reset_index()
totals["average"] = totals["total"] / totals["n"]
totals = totals.sort_values("total", ascending=False)
```

### What to change in the SQL

| PROC SQL | DuckDB | Why |
| --- | --- | --- |
| `calculated total` | `total` | A new column can be used by its name |
| `where score < 600` | `where score < 600 or score is null` | SAS includes missing scores, and DuckDB doesn't |
| `where score = .` | `where score is null` | |
| `on a.code = b.code` | `on a.code is not distinct from b.code` | SAS joins missing to missing. DuckDB doesn't. Use this only if you want that. |
| `order by score` | `order by score nulls first` | SAS puts missing values first |
| `'01JAN2026'd` | `date '2026-01-01'` | |
| `select region, amount, sum(amount) as total ... group by region` | `sum(amount) over (partition by region) as total`, without `group by` | SAS adds the total to every row, and says so in the log. DuckDB refuses. |
| `name contains 'ann'` | `contains(name, 'ann')` | |
| `name =* 'smith'` | No match | Sounds-like is a SAS feature |
| `outer union corr` | `union all by name` | |
| `format=dollar12.2` | Leave it out | Use [formats](formats.md) when you show the table |

**Large tables:** `lib("warehouse")["alerts"].totals(...)` adds up in the database, so the rows never travel. See [Database libraries](database.md).

## PROC MEANS and SUMMARY

For printed output like SAS's, use [`proc.means`](procedures.md#proc-means). To make a table for the next step, pandas is enough:

```sas
proc means data=payments nway noprint;
  class type;
  var amount;
  output out=stats(drop=_type_ _freq_)
    n=n nmiss=nmiss mean=mean std=std median=median sum=sum;
run;
```

```python
amounts = payments.groupby("type")["amount"]
stats = amounts.agg(n="count", mean="mean", std="std", median="median", sum="sum").reset_index()
stats.insert(2, "nmiss", (amounts.size() - amounts.count()).to_numpy())
stats
```

```text
type  n  nmiss       mean        std  median    sum
   D  3      1 104.583333  55.262065   120.0 313.75
   P  2      0 497.500000 682.358044   497.5 995.00
```

- **Rows with a missing CLASS value are left out** by both. To keep them, use `missing` in SAS and `dropna=False` in `groupby`.
- **A group with only missing amounts** has a missing sum in SAS and 0 in pandas. Use `amounts.sum(min_count=1)` to match SAS.
- **Percentiles differ.** For P25 or P90, use `np.quantile(x.dropna(), 0.9, method="averaged_inverted_cdf")`. The median is the same either way.
- **Without NWAY,** SAS also writes a row for the grand total and for each CLASS column by itself. If a later step uses `_TYPE_`, work out those totals separately.
- **For a printed table,** [`report.summary`](reports.md) adds totals, subtotals and formats.

### Group by month

In SAS, a format decides the groups. In Python, make the group yourself:

```sas
proc means data=payments nway noprint;
  class paid;
  format paid monyy7.;
  var amount;
  output out=monthly(drop=_type_ _freq_) sum=total;
run;
```

```python
month = payments["paid"].dt.to_period("M").rename("month")
monthly = payments.groupby(month)["amount"].sum().reset_index(name="total")
monthly
```

```text
  month   total
2026-01 1250.50
2026-02   58.25
```

## PROC FREQ

[`proc.freq`](procedures.md#proc-freq) gives the same tables and tests as SAS. In plain pandas:

```sas
proc freq data=customers;
  where not missing(region);
  tables region / out=regions;
run;
```

```python
regions = customers["region"].value_counts().sort_index().rename_axis("region").reset_index(name="count")
regions["percent"] = regions["count"] / regions["count"].sum() * 100
regions
```

```text
region  count   percent
  EAST      2 66.666667
  WEST      1 33.333333
```

- **`value_counts` puts the largest first,** like `order=freq`. `sort_index` gives the usual SAS order.
- **Missing values are left out** by both. `value_counts(dropna=False)` counts them, like the `missing` option. SAS prints how many it left out, so check with `customers["region"].isna().sum()`.

### Two columns, and a chi-square test

```sas
proc freq data=joined;
  tables region * type / chisq;
run;
```

```python
from scipy.stats import chi2_contingency

table = pd.crosstab(joined["region"], joined["type"], margins=True, margins_name="Total")
table
```

```text
type    D  P  Total
region
EAST    3  0      3
WEST    1  1      2
Total   4  1      5
```

For the test, leave out the totals:

```python
result = chi2_contingency(pd.crosstab(joined["region"], joined["type"]), correction=False)
print(f"Chi-square {result.statistic:.4f}, p {result.pvalue:.4f}")
```

```text
Chi-square 1.8750, p 0.1709
```

Without `correction=False`, a table of two rows and two columns gets the *continuity adjusted* chi-square, which SAS lists on a line of its own. SAS also warns when groups are this small, and SciPy doesn't. Look at `result.expected_freq`: if many values are below 5, use `scipy.stats.fisher_exact` for a two-by-two table.

## Other PROCs

| SAS | Python |
| --- | --- |
| PROC SORT, with or without NODUPKEY | `ds.sort`, in [Convert DATA steps](data-step.md) |
| PROC PRINT with `obs=10` | `table.head(10)` |
| PROC CONTENTS | `lib("fraud")["alerts"].labels` and `.formats`, or `table.dtypes` |
| PROC TRANSPOSE, long to wide | `table.pivot(index="customer_id", columns="month", values="amount")` |
| PROC TRANSPOSE, wide to long | `table.melt(id_vars="customer_id")` |
| PROC RANK | `table["amount"].rank()` |
| PROC IMPORT and EXPORT | `pd.read_csv`, `pd.read_excel`, `table.to_csv` |
| PROC FORMAT | [Use SAS formats](formats.md) |
| PROC REPORT, TABULATE and ODS | [Make reports](reports.md) |
| PROC SGPLOT | [Charts in reports](reports.md), or the visualization [pack](packs.md) |
| PROC COMPARE | [`compare`](compare-with-sas.md) |
| PROC UNIVARIATE, REG and LOGISTIC | [SAS-style procedures](procedures.md) |
| PROC GLM | statsmodels, in the data science [pack](packs.md) |
| Macros | [Functions in a team package](team-packages.md#replace-a-sas-macro) |

## Functions

These use a table with one row:

```python
t = pd.DataFrame(
    {
        "name": ["  Ann Lee "],
        "first": ["Ann"],
        "last": ["Lee"],
        "code": ["A-101"],
        "typed": ["1,234.5"],
        "day": ["01/31/2026"],
        "amount": [1234.565],
        "loss": [-7],
        "date": pd.to_datetime(["2026-01-31"]),
        "month": [1],
        "year": [2026],
        "q1": [10.0],
        "q2": [np.nan],
    }
)
```

| SAS | Python | Result |
| --- | --- | --- |
| `strip(name)` | `t["name"].str.strip()` | `Ann Lee` |
| `upcase(first)` | `t["first"].str.upper()` | `ANN` |
| `substr(code, 3, 2)` | `t["code"].str[2:4]` | `10` |
| `scan(code, 2, '-')` | `t["code"].str.split("-").str[1]` | `101` |
| `index(code, '-')` | `t["code"].str.find("-") + 1` | `2` |
| `compress(code, '-')` | `t["code"].str.replace("-", "", regex=False)` | `A101` |
| `tranwrd(code, 'A', 'B')` | `t["code"].str.replace("A", "B", regex=False)` | `B-101` |
| `catx(' ', first, last)` | `t["first"].str.cat(t["last"], sep=" ")` | `Ann Lee` |
| `length(first)` | `t["first"].str.len()` | `3` |
| `input(typed, comma10.)` | `pd.to_numeric(t["typed"].str.replace(",", ""))` | `1234.5` |
| `put(amount, dollar12.2)` | `fm.put(t["amount"], "dollar12.2")` | `$1,234.57` |
| `input(day, mmddyy10.)` | `pd.to_datetime(t["day"], format="%m/%d/%Y")` | `2026-01-31` |
| `put(date, date9.)` | `fm.put(t["date"], "date9.")` | `31JAN2026` |
| `year(date)` | `t["date"].dt.year` | `2026` |
| `weekday(date)` | `(t["date"].dt.day_of_week + 1) % 7 + 1` | `7` |
| `mdy(month, 1, year)` | `pd.to_datetime(t[["year", "month"]].assign(day=1))` | `2026-01-01` |
| `intnx('month', date, 1, 'same')` | `ds.intnx("month", t["date"], 1, "same")` | `2026-02-28` |
| `round(amount, 0.01)` | `ds.round_to(t["amount"], 0.01)` | `1234.57` |
| `mod(loss, 3)` | `np.fmod(t["loss"], 3)` | `-1` |
| `int(loss / 2)` | `np.trunc(t["loss"] / 2)` | `-3` |
| `coalesce(q2, q1)` | `t["q2"].fillna(t["q1"])` | `10` |
| `sum(q1, q2)` | `ds.row_sum(t["q1"], t["q2"])` | `10` |
| `q1 + q2` | `t["q1"] + t["q2"]` | `missing` |

- **Positions** start at 1 in SAS and 0 in Python. The end of a Python slice isn't included.
- **`scan` skips repeated separators,** and `split` doesn't. For `A--101`, `scan` gives `101`, and `split` gives empty text.
- **`catx` leaves out missing parts.** `str.cat` makes the whole result missing. Fill them first if you have any.

## Differences that change results

None of these gives an error. They're the first places to look when numbers disagree.

### Missing values

| | SAS | Python |
| --- | --- | --- |
| `score < 600` when the score is missing | True | False |
| `score ne 600` when the score is missing | True | True in pandas, not in SQL |
| Sorting | First | Last |
| Joining missing to missing | They match | They match in `merge`, but not in SQL |
| Adding up only missing values | Missing | 0 |
| Kinds of missing number | 28, such as `.A` | One. See [special missing values](data-step.md#missing-values). |

`ds.holds(score, "<", 600)` compares the way SAS does. It's safest while you convert. Once the results match, you can say what you mean instead, such as `score.isna() | (score < 600)`.

### Dates

- **SAS dates are numbers of days since 1960.** Statsforge turns columns with a date format into real dates. A date without a format stays a number, so use `ds.from_sas_date`.
- **You can't subtract a number from a date.** `paid - 30` becomes `t["paid"] - pd.Timedelta(days=30)`. For the days between two dates, use `(a - b).dt.days`.
- **Datetimes are seconds in SAS.** `datepart(x)` becomes `x.dt.normalize()`.

### Sorting

- **Missing values come first in SAS.** `ds.sort` does that, and `sort_values` needs `na_position="first"`.
- **Ties can change order.** `sort_values` may shuffle rows that tie, unless you add `kind="stable"`. Any step that takes the first row can then pick a different one.
- **Python doesn't need sorted tables** for groups or merges, so many PROC SORT steps can go. Keep the ones that decide which row is first or last.

### Text

- **Spaces at the end count in Python.** `'EAST '` and `'EAST'` are equal in SAS. Statsforge removes them when it reads a SAS file, but text from other places may need `.str.rstrip()`.
- **Column names are exact.** `Region` and `region` are the same column in SAS and different ones in pandas.
- **Text isn't cut.** A SAS column holds a fixed number of characters and drops the rest. Python keeps everything, so a value can be longer than it was.

### Rounding

SAS rounds halves away from zero. Python rounds them to the even number:

```python
halves = pd.DataFrame({"x": [0.5, 1.5, 2.5, -2.5]})
halves["sas"] = ds.round_to(halves["x"])
halves["python"] = halves["x"].round()
halves
```

```text
   x  sas  python
 0.5  1.0     0.0
 1.5  2.0     2.0
 2.5  3.0     2.0
-2.5 -3.0    -2.0
```

## A whole program

[`03_customer_totals.sas`](../../examples/sas-programs/03_customer_totals.sas) joins customers to their transactions and ranks the regions. Its two queries, in Python:

```python
def customer_totals(customers, transactions):
    totals = duckdb.sql("""
        select c.customer_id,
               c.region,
               c.segment,
               count(t.amount) as transactions,
               sum(case when t.type = 'D' then t.amount else 0 end) as deposits,
               sum(case when t.type = 'P' then t.amount else 0 end) as payments,
               deposits - payments as net
        from customers as c
             left join transactions as t
             on c.customer_id = t.customer_id
        group by c.customer_id, c.region, c.segment
        having count(t.amount) > 0
        order by net desc, c.customer_id
    """).df()
    regions = duckdb.sql("""
        select region, count(*) as customers, sum(net) as net
        from totals
        group by region
        order by net desc
    """).df()
    return totals, regions
```

Three things changed: `calculated` is gone, the formats moved to the end, and the result is a function that a [team package](team-packages.md) can share. To show the second table the way SAS did:

```python
def show(regions):
    return fm.format_table(regions, {"net": "dollar14.2"}, labels={"net": "Net amount"})
```

A [longer example](../../examples/reports/customer_report.py) rebuilds a program with PROC FORMAT, REPORT and TABULATE.
