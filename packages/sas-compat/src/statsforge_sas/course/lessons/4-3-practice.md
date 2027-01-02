# Practice: from a SAS batch job to a scheduled one

**About 30 minutes.** The last program of the course. It runs on the first of each month, compares the deposits of each region with their target, and has to stop if there's nothing to report.

```sas
/* crontab: 0 5 1 * *  sas targets.sas */
%let first = %sysfunc(intnx(month, %sysfunc(today()), -1, b));
%let last  = %sysfunc(intnx(month, %sysfunc(today()), -1, e));

proc sql;
  create table course.result as
  select a.region, sum(p.amount) as deposits, r.target,
         calculated deposits - r.target as gap
  from course.payments as p
       inner join course.accounts as a on p.acct_id = a.acct_id
       inner join course.regions as r on a.region = r.region
  where p.type = 'D' and p.paid between &first and &last
  group by a.region, r.target;
quit;

%macro check;
  %if &sqlobs = 0 %then %do;
    %put ERROR: no deposits between &first and &last..;
    %abort cancel;
  %end;
%mend;
%check
```

Read it and decide: what does the function need from outside? What should happen if the job runs a day late?

```python
import pandas as pd
from statsforge_sas import lib
```

**Exercise P4.1** Write a function that takes the time that the run was due, and returns the table for the month before it. The columns are `REGION`, `DEPOSITS`, `TARGET` and `GAP`. Use it for a run that was due on March 1, 2026.

```python exercise P4.1
def targets(due):
    return ...


answer = targets(pd.Timestamp("2026-03-01 05:00"))
```

```hint P4.1
Work out two days: this_month = pd.Timestamp(due.year, due.month, 1), and the month before it, this_month - pd.DateOffset(months=1). Keep payments from the earlier one up to, but not including, the later one. Turn PAID into dates with pd.to_datetime first. Then merge, group by REGION and TARGET, and add GAP.
```

```python solution P4.1
import pandas as pd
from statsforge_sas import lib


def targets(due):
    course = lib("course")
    this_month = pd.Timestamp(due.year, due.month, 1)
    before = this_month - pd.DateOffset(months=1)
    payments = course["payments"].read()
    paid = pd.to_datetime(payments["PAID"])
    wanted = payments[(payments["TYPE"] == "D") & (paid >= before) & (paid < this_month)]
    joined = wanted.merge(course["accounts"].read(), on="ACCT_ID").merge(course["regions"].read(), on="REGION")
    table = joined.groupby(["REGION", "TARGET"])["AMOUNT"].agg(DEPOSITS="sum").reset_index()
    return table.assign(GAP=table["DEPOSITS"] - table["TARGET"])


answer = targets(pd.Timestamp("2026-03-01 05:00"))
```

```python wrong P4.1: That is every month together. Keep only the payments of the month before the run.
import pandas as pd
from statsforge_sas import lib

course = lib("course")
payments = course["payments"].read()
joined = payments[payments["TYPE"] == "D"].merge(course["accounts"].read(), on="ACCT_ID")
joined = joined.merge(course["regions"].read(), on="REGION")
table = joined.groupby(["REGION", "TARGET"])["AMOUNT"].agg(DEPOSITS="sum").reset_index()
answer = table.assign(GAP=table["DEPOSITS"] - table["TARGET"])
```

```python wrong P4.1: Withdrawals are in there too. Keep only the type D.
import pandas as pd
from statsforge_sas import lib

course = lib("course")
payments = course["payments"].read()
paid = pd.to_datetime(payments["PAID"])
joined = payments[(paid >= "2026-02-01") & (paid < "2026-03-01")].merge(course["accounts"].read(), on="ACCT_ID")
joined = joined.merge(course["regions"].read(), on="REGION")
table = joined.groupby(["REGION", "TARGET"])["AMOUNT"].agg(DEPOSITS="sum").reset_index()
answer = table.assign(GAP=table["DEPOSITS"] - table["TARGET"])
```

```python wrong P4.1: That is March, the month of the run. The program reports on the month before.
import pandas as pd
from statsforge_sas import lib

course = lib("course")
payments = course["payments"].read()
paid = pd.to_datetime(payments["PAID"])
joined = payments[(payments["TYPE"] == "D") & (paid >= "2026-03-01")].merge(course["accounts"].read(), on="ACCT_ID")
joined = joined.merge(course["regions"].read(), on="REGION")
table = joined.groupby(["REGION", "TARGET"])["AMOUNT"].agg(DEPOSITS="sum").reset_index()
answer = table.assign(GAP=table["DEPOSITS"] - table["TARGET"])
```

**Exercise P4.2** Now the check. Make `targets` stop with a `ValueError` if its table is empty. Change your function from P4.1 and run that cell again. The code below then tries it with a run that was due in June, when there's nothing to report.

```python exercise P4.2
def stops(due):
    try:
        targets(due)
    except ValueError as error:
        print("It stopped:", error)
        return True
    return False


answer = ...  # stops(pd.Timestamp("2026-06-01 05:00"))
```

```hint P4.2
Before return in targets: if table.empty: raise ValueError("..."). Say in the message which month it was, because whoever reads it at night will want to know. Run that cell again, then take out the three dots and the # here.
```

```python solution P4.2
# This goes into targets, before its last line:
#
#     if table.empty:
#         raise ValueError(f"There are no deposits for {before:%B %Y}.")
#
# and then:
#
#     answer = stops(pd.Timestamp("2026-06-01 05:00"))
answer = True
```

```python wrong P4.2: It went on with an empty table. Add the check to targets, run that cell again, and then this one.
answer = False
```

**Exercise P4.3** Choose the settings of the job: the first of every month at 5 in the morning, Chicago time. If it fails, it tries again twice, 15 minutes apart. The names are the ones that `jobs.create` takes.

```python exercise P4.3
settings = {"schedule": ..., "time_zone": ..., "retries": ..., "retry_minutes": ...}
answer = ...  # settings
```

```hint P4.3
The schedule is in the first line of the SAS program. The time zone is "America/Chicago". Then take out the three dots and the # in the last line.
```

```python solution P4.3
settings = {"schedule": "0 5 1 * *", "time_zone": "America/Chicago", "retries": 2, "retry_minutes": 15}
answer = settings
```

```python wrong P4.3: Two more tries means retries=2. The first run doesn't count.
answer = {"schedule": "0 5 1 * *", "time_zone": "America/Chicago", "retries": 3, "retry_minutes": 15}
```

```python wrong P4.3: 0 5 * * 1 is every Monday. The first of the month goes in the third part.
answer = {"schedule": "0 5 * * 1", "time_zone": "America/Chicago", "retries": 2, "retry_minutes": 15}
```

To make a real job of it, the two stars hand over all the settings at once: `jobs.create("targets", "targets.py", **settings)`. The data would have to come from a team library, because a job doesn't see `course`.

## You've finished the course

You can read a SAS program, write it in Python, prove that it gives the same results, share it, and let it run by itself.

**Now take one of your own.** Choose something small that runs often and whose result you know well. Then:

1. Let [`statsforge scan`](https://github.com/millsks/statsforge/blob/main/docs/guides/scan-sas-programs.md) show what's in it, and what is hard.
2. Convert it, with the [conversion guide](https://github.com/millsks/statsforge/blob/main/docs/guides/convert-sas-programs.md) beside you.
3. [Compare it with SAS](https://github.com/millsks/statsforge/blob/main/docs/guides/compare-with-sas.md) for several months.
4. When enough of them match, [turn the SAS program off](https://github.com/millsks/statsforge/blob/main/docs/guides/retire-sas-programs.md).

Was something in this course wrong, or hard to follow? Please [say so](https://github.com/millsks/statsforge/issues/72). That's how it gets better.
