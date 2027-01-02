# Macros become functions and loops

**About 25 minutes.** Most older SAS programs lean on macros. Python has no macro language, because it doesn't need one: what `%macro`, `%do` and `%let` do is part of the language itself.

```python
import numpy as np
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
payments = lib("course")["payments"].read().replace("", np.nan)
```

## %LET becomes a name

```sas
%let limit = 500;

data large;
  set payments;
  where amount > &limit;
run;

title "Payments above &limit dollars";
```

```python
limit = 500
large = payments[payments["AMOUNT"] > limit]
print(f"{len(large)} payments above {limit} dollars")
```

There's no `&`. Inside text, put an `f` before the quotes and the name in curly brackets.

The difference goes deeper than the spelling. A macro variable holds **text** that SAS pastes into your program before it runs. A Python name holds a **value**: a number, a date, a list or a whole table.

## %MACRO becomes a function

```sas
%macro summarize(data=, by=, var=, out=);
  proc means data=&data nway noprint;
    class &by;
    var &var;
    output out=&out(drop=_type_ _freq_) n=n sum=total;
  run;
%mend;

%summarize(data=accounts, by=region, var=balance, out=by_region)
```

```python
def summarize(table, by, column):
    """Count the values in a column and add them up, for each group."""
    return table.groupby(by)[column].agg(N="count", TOTAL="sum").reset_index()


by_region = summarize(accounts, "REGION", "BALANCE")
by_region
```

- **`def`** starts a function, and the lines that belong to it are indented. There's no `%mend`.
- **`data=` and `out=` are gone.** A table goes in, and `return` hands the result back. You choose its name when you call the function.
- **Names of columns are text,** so they have quotes.
- **The text under `def`** says what it's for. `help(summarize)` shows it.

An argument can have a value that's used unless you say otherwise:

```python
def large_ones(table, column, limit=1000):
    return table[table[column] > limit]


print(len(large_ones(accounts, "BALANCE")), "above 1,000")
print(len(large_ones(accounts, "BALANCE", limit=5000)), "above 5,000")
```

## %DO becomes a loop

```sas
%macro months;
  %do i = 1 %to 3;
    proc print data=payments(obs=1); where month(paid) = &i; run;
  %end;
%mend;
%months
```

```python
paid = pd.to_datetime(payments["PAID"])
for month in [1, 2, 3]:
    print(month, len(payments[paid.dt.month == month]))
```

You don't need a function around a loop. And it can go through anything, not only numbers:

```python
for region in accounts["REGION"].dropna().unique():
    print(region, accounts[accounts["REGION"] == region]["BALANCE"].max())
```

## Put the pieces together

A macro that makes a table for each month usually ends with a SET that stacks them. In Python, collect them in a list, and stack the list:

```python
pieces = []
for name in ["payments_jan", "payments_feb"]:
    table = lib("course")[name].read()
    print(name, len(table), "rows")
    pieces.append(table)

both = pd.concat(pieces, ignore_index=True)
len(both)
```

## Before you write a loop

Many macros loop over groups only because that was the easiest way in SAS. `groupby` does all groups at once. If your loop chooses one region, one month or one customer at a time and then adds something up, you probably don't need it.

## Your turn

**Exercise 10.1** Write a function `share` that takes a table, a column and a value, and returns the percentage of rows that have this value. Use it for the `BUSINESS` accounts.

```python exercise 10.1
def share(table, column, value):
    return ...


answer = share(accounts, "SEGMENT", "BUSINESS")
```

```hint 10.1
(table[column] == value) is a column of True and False. Its mean is the share that is True, between 0 and 1.
```

```python solution 10.1
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()


def share(table, column, value):
    return (table[column] == value).mean() * 100


answer = share(accounts, "SEGMENT", "BUSINESS")
```

```python wrong 10.1: That's between 0 and 1. Multiply it by 100 for a percentage.
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = (accounts["SEGMENT"] == "BUSINESS").mean()
```

```python wrong 10.1: That's the number of rows, and not their percentage. Use mean() and not sum().
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = (accounts["SEGMENT"] == "BUSINESS").sum()
```

**Exercise 10.2** Stack `payments_jan` and `payments_feb`, and add a column `SOURCE` with the name of the table that each row came from. Keep the columns `PAY_ID` and `SOURCE`. In SAS, you'd use `indsname=`.

```python exercise 10.2
answer = ...
```

```hint 10.2
Start from the loop above. Before you append a table, add the column with table.assign(SOURCE=name).
```

```python solution 10.2
import pandas as pd
from statsforge_sas import lib

pieces = []
for name in ["payments_jan", "payments_feb"]:
    pieces.append(lib("course")[name].read().assign(SOURCE=name))
answer = pd.concat(pieces, ignore_index=True)[["PAY_ID", "SOURCE"]]
```

```python wrong 10.2: Every row has the same SOURCE. Add the column inside the loop, before you append the table.
import pandas as pd
from statsforge_sas import lib

pieces = [lib("course")[name].read() for name in ["payments_jan", "payments_feb"]]
answer = pd.concat(pieces).assign(SOURCE="payments_feb")[["PAY_ID", "SOURCE"]]
```

**Exercise 10.3** A macro loops over the regions, keeps each one's account with the largest balance, and stacks the results. Do the same, with the columns `REGION`, `ACCT_ID` and `BALANCE`. Leave out accounts without a region. Can you do it without a loop?

```python exercise 10.3
answer = ...
```

```hint 10.3
Lesson 7 had the largest of each group: sort by region and descending balance, and keep first.REGION. Leave out the missing regions first.
```

```python solution 10.3
import numpy as np
from statsforge_sas import datastep as ds
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan).dropna(subset=["REGION"])
ordered = ds.sort(accounts, ["REGION", "BALANCE"], descending=["BALANCE"])
answer = ordered[ds.first_last(ordered, by="REGION")["first.REGION"]][["REGION", "ACCT_ID", "BALANCE"]]
```

```python wrong 10.3: There's a row without a region. Leave those accounts out first, for example with dropna(subset=["REGION"]).
import numpy as np
from statsforge_sas import datastep as ds
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
ordered = ds.sort(accounts, ["REGION", "BALANCE"], descending=["BALANCE"])
answer = ordered[ds.first_last(ordered, by="REGION")["first.REGION"]][["REGION", "ACCT_ID", "BALANCE"]]
```

## Go deeper (optional)

**What happens in a function stays there.** A name that you make inside a function is gone afterward, like `%local`. So two functions can both use `table` without harm. If a function needs something, pass it in. A function that reads names from outside is as hard to follow as a macro full of `%global`.

**%IF is a plain `if`.** It decides what your program does, and not what each row gets. For rows, use `np.where` or `np.select` from lesson 5:

```python
def describe(table, column):
    if column not in table:
        return f"There is no column {column}."
    return f"{table[column].isna().sum()} of {len(table)} are missing."


print(describe(accounts, "SCORE"))
print(describe(accounts, "Score"))
```

**Don't build code as text.** In SAS, macros and `call execute` write programs. Python can run text too, but you lose the help with errors, and someone else's data could end up running as code. A function, a loop or a dictionary does the job.

**Share functions as a package.** A macro library becomes a [team package](https://github.com/millsks/statsforge/blob/main/docs/guides/team-packages.md), with versions, so nobody's program changes because someone edited a function.

**Next:** reports.
