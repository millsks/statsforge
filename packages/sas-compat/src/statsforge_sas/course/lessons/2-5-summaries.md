# Summaries: MEANS and FREQ

**About 20 minutes.** You'll get printed tables like SAS's, and make summary tables for the next step.

```python
import numpy as np
import pandas as pd
from statsforge_sas import lib
from statsforge_sas import procedures as proc

accounts = lib("course")["accounts"].read().replace("", np.nan)
payments = lib("course")["payments"].read().replace("", np.nan)
```

There are two ways, and you'll use both. To **read** a result, use the SAS-style procedures. To **go on working** with it, use `groupby`.

## PROC MEANS, to read

```sas
proc means data=accounts n mean std min max maxdec=2;
  class segment;
  var balance;
run;
```

```python
proc.means(accounts, var="BALANCE", class_="SEGMENT", maxdec=2)
```

`class_` ends with a line, because Python keeps the word `class` for itself. For other statistics, add for example `statistics=["n", "median", "p90"]`.

## PROC FREQ, to read

```sas
proc freq data=accounts;
  tables region * segment;
run;
```

```python
proc.freq(accounts, "REGION * SEGMENT")
```

As in SAS, rows without a region are left out, and a line below the table says how many. Add `missing=True` to count them as a group.

## A summary table for the next step

```sas
proc means data=accounts nway noprint;
  class segment;
  var balance;
  output out=stats(drop=_type_ _freq_) n=n mean=average max=largest;
run;
```

```python
stats = accounts.groupby("SEGMENT")["BALANCE"].agg(N="count", AVERAGE="mean", LARGEST="max").reset_index()
stats
```

Read it from left to right: make groups by `SEGMENT`, take `BALANCE`, and work out three things. Each new column has its name first and then what to work out. `reset_index()` turns the groups back into an ordinary column.

For two columns of groups, give a list: `accounts.groupby(["REGION", "SEGMENT"])`.

## Your turn

**Exercise 9.1** For each segment, work out the number of accounts with a score, and their average score. Call the columns `SEGMENT`, `N` and `AVERAGE`.

```python exercise 9.1
answer = ...
```

```hint 9.1
It's the example above with SCORE in place of BALANCE, and two statistics.
```

```python solution 9.1
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = accounts.groupby("SEGMENT")["SCORE"].agg(N="count", AVERAGE="mean").reset_index()
```

```python wrong 9.1: N counts every account. "size" includes missing scores, and "count" leaves them out.
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = accounts.groupby("SEGMENT")["SCORE"].agg(N="size", AVERAGE="mean").reset_index()
```

**Exercise 9.2** Add up the balances for each region, and keep the accounts without a region as a group of their own. In SAS, that's the option `missing`. Call the columns `REGION` and `TOTAL`.

```python exercise 9.2
answer = ...
```

```hint 9.2
groupby leaves out missing groups unless you add dropna=False.
```

```python solution 9.2
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
answer = accounts.groupby("REGION", dropna=False)["BALANCE"].agg(TOTAL="sum").reset_index()
```

```python wrong 9.2: The accounts without a region are gone, so the total is too small. Add dropna=False to groupby.
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
answer = accounts.groupby("REGION")["BALANCE"].agg(TOTAL="sum").reset_index()
```

**Exercise 9.3** What percentage of all accounts is `PERSONAL`? PROC FREQ would print it. Give one number, such as 25 for 25%.

```python exercise 9.3
answer = ...
```

```hint 9.3
A column of True and False has a mean: the share that is True. Multiply it by 100.
```

```python solution 9.3
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = (accounts["SEGMENT"] == "PERSONAL").mean() * 100
```

```python wrong 9.3: That's the share, between 0 and 1. Multiply it by 100 for a percentage.
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = (accounts["SEGMENT"] == "PERSONAL").mean()
```

**Exercise 9.4** Add up the payments for each month. Call the columns `MONTH`, with 1, 2 and 3, and `TOTAL`.

```python exercise 9.4
answer = ...
```

```hint 9.4
First add a column MONTH with pd.to_datetime(payments["PAID"]).dt.month. Then group by it.
```

```python solution 9.4
import pandas as pd
from statsforge_sas import lib

payments = lib("course")["payments"].read()
monthly = payments.assign(MONTH=pd.to_datetime(payments["PAID"]).dt.month)
answer = monthly.groupby("MONTH")["AMOUNT"].agg(TOTAL="sum").reset_index()
```

## Go deeper (optional)

**Get numbers out of a procedure.** Every result holds its tables, under the names that ODS OUTPUT uses:

```python
result = proc.means(accounts, var="BALANCE", class_="SEGMENT")
result.tables["Summary"]
```

**A group with only missing values** has a missing total in SAS and 0 in Python. To match SAS, use `.sum(min_count=1)`.

**Percentiles can differ.** There are several ways to work out a percentile of a few values. The procedures use SAS's, and pandas uses another. The median is the same either way.

**No `_TYPE_`.** Without NWAY, PROC MEANS also writes a row for the grand total, and one for each CLASS column by itself. `groupby` gives only the groups you ask for. If a later step of your program uses `_TYPE_`, work out those totals separately.

**Next:** a practice program with everything from this level.
