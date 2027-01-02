# Practice: a macro, a report and a proof

**About 30 minutes.** This one is like what you'll find in a real folder of SAS programs: a macro that runs once for each month, a table, and a result that someone relies on.

```sas
%macro deposits(month);
  proc sql;
    create table deposits_&month as
    select "%upcase(&month)" as month, a.segment, round(sum(p.amount), 1) as deposits
    from course.payments_&month as p
         inner join course.accounts as a
         on p.acct_id = a.acct_id
    where p.type = 'D'
    group by a.segment;
  quit;
%mend;

%deposits(jan)
%deposits(feb)

data course.sas_deposits;
  set deposits_feb deposits_jan;
run;

proc tabulate data=course.sas_deposits;
  class segment month;
  var deposits;
  table segment all, month*deposits*sum all*deposits*sum;
run;
```

As in the last lesson, `sas_deposits` was worked out separately, and stands in for what SAS would have saved.

Before you start, decide what the function takes and what it gives back. Which parts of the macro disappear?

```python
import pandas as pd
from statsforge_sas import compare, lib
from statsforge_sas.report import Report
```

**Exercise P3.1** Make one table with both months, without rounding. The columns are `MONTH`, with `JAN` and `FEB`, `SEGMENT` and `DEPOSITS`.

```python exercise P3.1
def deposits(month): ...


answer = ...
```

```hint P3.1
The function takes "jan" and returns a table. f"payments_{month}" gives the name to read, and month.upper() gives JAN. Call it in a loop or twice, and stack the results with pd.concat.
```

```python solution P3.1
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "SEGMENT"])


def deposits(month):
    payments = lib("course")[f"payments_{month}"].read()
    joined = payments[payments["TYPE"] == "D"].merge(accounts, on="ACCT_ID")
    totals = joined.groupby("SEGMENT")["AMOUNT"].agg(DEPOSITS="sum").reset_index()
    return totals.assign(MONTH=month.upper())[["MONTH", "SEGMENT", "DEPOSITS"]]


answer = pd.concat([deposits("jan"), deposits("feb")], ignore_index=True)
```

```python wrong P3.1: Your totals have withdrawals in them. Keep only the type D.
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "SEGMENT"])


def deposits(month):
    joined = lib("course")[f"payments_{month}"].read().merge(accounts, on="ACCT_ID")
    totals = joined.groupby("SEGMENT")["AMOUNT"].agg(DEPOSITS="sum").reset_index()
    return totals.assign(MONTH=month.upper())[["MONTH", "SEGMENT", "DEPOSITS"]]


answer = pd.concat([deposits("jan"), deposits("feb")], ignore_index=True)
```

```python wrong P3.1: The months should be JAN and FEB, in capital letters. month.upper() does that.
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "SEGMENT"])


def deposits(month):
    payments = lib("course")[f"payments_{month}"].read()
    joined = payments[payments["TYPE"] == "D"].merge(accounts, on="ACCT_ID")
    totals = joined.groupby("SEGMENT")["AMOUNT"].agg(DEPOSITS="sum").reset_index()
    return totals.assign(MONTH=month)[["MONTH", "SEGMENT", "DEPOSITS"]]


answer = pd.concat([deposits("jan"), deposits("feb")], ignore_index=True)
```

**Exercise P3.2** Compare your table with `sas_deposits`, and give `.matches`. The SAS program rounds to whole dollars, and your table doesn't. So this is one of the few times when a tolerance is right. Which one can you justify?

```python exercise P3.2
answer = ...
```

```hint P3.2
Two columns together identify a row, so key is a list. Rounding to a whole dollar moves a number by half a dollar at most.
```

```python solution P3.2
import pandas as pd
from statsforge_sas import compare, lib

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "SEGMENT"])
pieces = []
for month in ["jan", "feb"]:
    payments = lib("course")[f"payments_{month}"].read()
    joined = payments[payments["TYPE"] == "D"].merge(accounts, on="ACCT_ID")
    pieces.append(joined.groupby("SEGMENT")["AMOUNT"].agg(DEPOSITS="sum").reset_index().assign(MONTH=month.upper()))
table = pd.concat(pieces)
answer = compare(table, lib("course")["sas_deposits"].read(), key=["MONTH", "SEGMENT"], tolerance=0.5).matches
```

```python wrong P3.2: False means that the tables differ. Without a tolerance they do, because SAS rounded. Add tolerance=0.5.
answer = False
```

**Exercise P3.3** Make the report: segments down the side, months across the top, the sum of your `DEPOSITS`, and totals for both.

```python exercise P3.3
answer = Report("Deposits by segment and month")
...
```

```hint P3.3
It's one call of answer.summary with rows, columns and values. The totals come by themselves.
```

```python solution P3.3
import pandas as pd
from statsforge_sas import lib
from statsforge_sas.report import Report

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "SEGMENT"])
pieces = []
for month in ["jan", "feb"]:
    payments = lib("course")[f"payments_{month}"].read()
    joined = payments[payments["TYPE"] == "D"].merge(accounts, on="ACCT_ID")
    pieces.append(joined.groupby("SEGMENT")["AMOUNT"].agg(DEPOSITS="sum").reset_index().assign(MONTH=month.upper()))
answer = Report("Deposits by segment and month")
answer.summary(pd.concat(pieces), rows="SEGMENT", columns="MONTH", values={"DEPOSITS": "sum"})
```

```python wrong P3.3: Months and segments have changed places. rows go down the side, and columns go across the top.
import pandas as pd
from statsforge_sas import lib
from statsforge_sas.report import Report

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "SEGMENT"])
pieces = []
for month in ["jan", "feb"]:
    payments = lib("course")[f"payments_{month}"].read()
    joined = payments[payments["TYPE"] == "D"].merge(accounts, on="ACCT_ID")
    pieces.append(joined.groupby("SEGMENT")["AMOUNT"].agg(DEPOSITS="sum").reset_index().assign(MONTH=month.upper()))
answer = Report("Deposits by segment and month")
answer.summary(pd.concat(pieces), rows="MONTH", columns="SEGMENT", values={"DEPOSITS": "sum"})
```

## You've finished the Advanced level

You can convert a SAS program with macros and reports, and show that it's right. That last part is what lets a team turn the old one off.

What's left is how to work with others: projects with their own packages, versions in Git, and programs that run by themselves.
