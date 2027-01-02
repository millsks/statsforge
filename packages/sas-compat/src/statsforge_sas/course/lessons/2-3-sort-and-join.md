# Sort, join, and FIRST. and LAST.

**About 25 minutes.** You'll put tables in order, bring two together, and pick the first or last row of each group. This is where conversions most often go wrong, so you'll count rows a lot.

```python
import numpy as np
import pandas as pd
from statsforge_sas import datastep as ds
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
payments = lib("course")["payments"].read().replace("", np.nan)
```

## PROC SORT

```sas
proc sort data=accounts out=ordered;
  by segment descending balance;
run;
```

```python
ordered = ds.sort(accounts, ["SEGMENT", "BALANCE"], descending=["BALANCE"])
ordered.head()
```

`ds.sort` follows SAS: missing values come first, and rows that tie keep their order. pandas has `sort_values`, which puts missing values last.

## Join instead of MERGE

A match-merge in SAS needs both tables sorted:

```sas
proc sort data=payments; by acct_id; run;
proc sort data=accounts; by acct_id; run;

data joined;
  merge payments(in=p) accounts(in=a keep=acct_id region);
  by acct_id;
  if p;
run;
```

Python needs no sorting:

```python
regions = accounts[["ACCT_ID", "REGION"]]
joined = payments.merge(regions, on="ACCT_ID", how="left")
print(f"{len(payments)} payments before, {len(joined)} after")
```

`how` says which rows stay:

| In the DATA step | `how=` | Keeps |
| --- | --- | --- |
| `if p;` | `"left"` | Every row of the first table |
| `if p and a;` | `"inner"` | Only rows that are in both. This is what you get if you leave it out. |
| No IF | `"outer"` | Every row of both |

**Always compare the number of rows before and after.** If there are more, the second table has a key twice. If there are fewer, some rows found no match.

You can make Python check it. This stops with an error if an account is in `regions` twice:

```python
joined = payments.merge(regions, on="ACCT_ID", how="left", validate="many_to_one")
```

## FIRST. and LAST.

```sas
data largest;
  set ordered;
  by segment;
  if first.segment;
run;
```

```python
marks = ds.first_last(ordered, by="SEGMENT")
largest = ordered[marks["first.SEGMENT"]]
largest
```

`ds.first_last` gives a table with two columns of True and False for each `by` column. Put one in square brackets to keep those rows. As in SAS, the table has to be in order first.

## Your turn

**Exercise 7.1** Sort the accounts as SAS would with `by region descending score;`. Keep the columns `ACCT_ID`, `REGION` and `SCORE`. This time, the order counts.

```python exercise 7.1
answer = ...
```

```hint 7.1
ds.sort takes the table, the list of columns to sort by, and descending= with a list of those that go from high to low.
```

```python solution 7.1 ordered
import numpy as np
from statsforge_sas import datastep as ds
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
answer = ds.sort(accounts, ["REGION", "SCORE"], descending=["SCORE"])[["ACCT_ID", "REGION", "SCORE"]]
```

```python wrong 7.1: Your scores go from low to high. Add descending=["SCORE"].
import numpy as np
from statsforge_sas import datastep as ds
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
answer = ds.sort(accounts, ["REGION", "SCORE"])[["ACCT_ID", "REGION", "SCORE"]]
```

```python wrong 7.1: The accounts without a region are last in your table. SAS puts missing values first, and so does ds.sort.
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
ordered = accounts.sort_values(["REGION", "SCORE"], ascending=[True, False], kind="stable")
answer = ordered[["ACCT_ID", "REGION", "SCORE"]]
```

**Exercise 7.2** Add the `SEGMENT` of its account to each payment. Keep every payment, even those without an account. The columns are `PAY_ID`, `SEGMENT` and `AMOUNT`.

```python exercise 7.2
answer = ...
```

```hint 7.2
Merge payments with accounts on ACCT_ID. Which value of how= keeps every payment?
```

```python solution 7.2
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
payments = lib("course")["payments"].read()
joined = payments.merge(accounts, on="ACCT_ID", how="left")
answer = joined[["PAY_ID", "SEGMENT", "AMOUNT"]]
```

```python wrong 7.2: Two payments are gone, because their account isn't in the other table. Use how="left" to keep them.
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
payments = lib("course")["payments"].read()
answer = payments.merge(accounts, on="ACCT_ID")[["PAY_ID", "SEGMENT", "AMOUNT"]]
```

```python wrong 7.2: Your table also has accounts without any payment. Use how="left", so that only payments count.
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
payments = lib("course")["payments"].read()
answer = payments.merge(accounts, on="ACCT_ID", how="outer")[["PAY_ID", "SEGMENT", "AMOUNT"]]
```

**Exercise 7.3** Find the latest payment of each account. Some accounts have two on the same day, so sort by `ACCT_ID`, `PAID` and `PAY_ID`. Keep the columns `ACCT_ID`, `PAY_ID` and `PAID`.

```python exercise 7.3
answer = ...
```

```hint 7.3
Sort with ds.sort, then use ds.first_last with by="ACCT_ID" and the column "last.ACCT_ID".
```

```python solution 7.3
from statsforge_sas import datastep as ds
from statsforge_sas import lib

payments = lib("course")["payments"].read()
ordered = ds.sort(payments, ["ACCT_ID", "PAID", "PAY_ID"])
last = ds.first_last(ordered, by="ACCT_ID")["last.ACCT_ID"]
answer = ordered[last][["ACCT_ID", "PAY_ID", "PAID"]]
```

```python wrong 7.3: Those are the first payments. Use last.ACCT_ID.
from statsforge_sas import datastep as ds
from statsforge_sas import lib

payments = lib("course")["payments"].read()
ordered = ds.sort(payments, ["ACCT_ID", "PAID", "PAY_ID"])
first = ds.first_last(ordered, by="ACCT_ID")["first.ACCT_ID"]
answer = ordered[first][["ACCT_ID", "PAY_ID", "PAID"]]
```

**Exercise 7.4** Which accounts have no payment at all? In SAS, you'd write `if a and not p;`. Make a list of their `ACCT_ID`.

```python exercise 7.4
answer = ...
```

```hint 7.4
isin says whether an account number is among the payments, and ~ turns that around. Then take the column ACCT_ID.
```

```python solution 7.4
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
payments = lib("course")["payments"].read()
answer = accounts[~accounts["ACCT_ID"].isin(payments["ACCT_ID"])]["ACCT_ID"]
```

```python wrong 7.4: It's the other way around. Those are account numbers in payments that aren't in accounts.
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
payments = lib("course")["payments"].read()
answer = payments[~payments["ACCT_ID"].isin(accounts["ACCT_ID"])]["ACCT_ID"]
```

## Go deeper (optional)

**When both tables repeat a key,** the two languages do different things, and neither stops. SAS puts the rows side by side in order, and writes a note about repeats of BY values. Python pairs every row with every other. Three rows and two rows give three in SAS, and six in Python:

```python
left = pd.DataFrame({"ID": [1, 1, 1], "A": ["a", "b", "c"]})
right = pd.DataFrame({"ID": [1, 1], "B": ["x", "y"]})
print(len(left.merge(right, on="ID")), "rows from merge")
print(len(ds.merge(left, right, by="ID")), "rows from ds.merge, which follows SAS")
```

It's usually a mistake in the program, so find out what was meant. `ds.merge` warns you about it.

**Columns with the same name.** In SAS, the last table wins. Python keeps both and calls them `AMOUNT_x` and `AMOUNT_y`. Choose the columns you need before you join, and it can't happen.

**Running totals.** `total + amount;` with FIRST. becomes `ds.running`:

```python
ordered = ds.sort(payments, ["ACCT_ID", "PAID", "PAY_ID"])
first = ds.first_last(ordered, by="ACCT_ID")["first.ACCT_ID"]
ordered.assign(TOTAL=ds.running(ordered["AMOUNT"], "sum", reset=first)).head()
```

**Many PROC SORT steps can go.** SAS needs them for BY. Python doesn't need order for groups or joins. Keep only those that decide which row is first or last.

**Next:** PROC SQL, almost unchanged.
