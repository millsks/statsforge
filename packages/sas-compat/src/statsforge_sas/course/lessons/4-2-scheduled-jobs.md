# Scheduled jobs

**About 30 minutes.** A program that runs by itself at night needs more care than one that you watch. This lesson turns a small program into a job.

```python
import os
from pathlib import Path

import pandas as pd
from statsforge_sas import jobs, lib
```

Here's the kind of thing that runs on many SAS servers, started by cron or Autosys:

```sas
/* crontab: 0 5 1 * *  sas deposits.sas -sysparm feb */
%let month = &sysparm;

data work.pay;
  set course.payments_&month;
  where type = 'D';
run;

proc sql noprint;
  select count(*) into :rows from work.pay;
quit;

%macro check;
  %if &rows = 0 %then %do;
    %put ERROR: there are no deposits for &month..;
    %abort cancel;
  %end;
%mend;
%check

proc means data=work.pay sum;
  var amount;
run;
```

Three things in it have to come along: the month from outside, the check that stops it, and the schedule.

## When should it run?

A schedule has five parts, the same as in cron:

| Part | Example | Means |
| --- | --- | --- |
| Minute | `0` | On the hour |
| Hour | `5` | At 5 in the morning |
| Day of the month | `1` | On the first |
| Month | `*` | Every month |
| Day of the week | `*` | Whatever day that is |

The days of the week are 1 for Monday to 5 for Friday, 6 for Saturday and 0 for Sunday. `1-5` means from Monday to Friday, and `1,4` means Monday and Thursday.

**Exercise 15.1** Write the schedule for half past six in the morning, from Monday to Friday. Use numbers.

```python exercise 15.1
answer = ...
```

```hint 15.1
It's text with five parts and a space between them. The minute comes first, then the hour.
```

```python solution 15.1
answer = "30 6 * * 1-5"
```

```python wrong 15.1: The minute comes before the hour.
answer = "6 30 * * 1-5"
```

```python wrong 15.1: That's every day. The fifth part is the day of the week.
answer = "30 6 * * *"
```

```python wrong 15.1: 1-5 is in the place for days of the month. The day of the week is the last part.
answer = "30 6 1-5 * *"
```

You also give a time zone, such as `"America/Chicago"`, so the job keeps to the clock on the wall when daylight saving time starts or ends.

## Which month is it for?

Programs often ask for today's date. That goes wrong as soon as a job runs late. If the server is down on January 31 and the job runs on February 1, "this month" is suddenly another one.

So ask when the run was **due**. Statsforge tells the job, and it stays the same if the run starts late or is done again:

```python
print(jobs.scheduled_time())
```

Here it's `None`, because this notebook isn't a job. Put a date after `or`, for when you try things yourself:

```python
due = jobs.scheduled_time() or pd.Timestamp("2026-03-01 05:00")
due
```

**Exercise 15.2** Write a function that takes the time that a run was due, and gives the name of the table for the month **before** it. For March 1, that is `payments_feb`. Use it for each day in the list.

```python exercise 15.2
days = [pd.Timestamp("2026-03-01"), pd.Timestamp("2026-03-31"), pd.Timestamp("2027-01-04")]


def table_for(due):
    return ...


answer = [table_for(day) for day in days]
```

```hint 15.2
Go to the first day of the month with due.replace(day=1), and then back by one day with pd.Timedelta(days=1). That is always in the month before. .strftime("%b").lower() gives its name, such as feb.
```

```python solution 15.2 ordered
import pandas as pd

days = [pd.Timestamp("2026-03-01"), pd.Timestamp("2026-03-31"), pd.Timestamp("2027-01-04")]


def table_for(due):
    last_day = due.replace(day=1) - pd.Timedelta(days=1)
    return f"payments_{last_day.strftime('%b').lower()}"


answer = [table_for(day) for day in days]
```

```python wrong 15.2: Those are the months that the runs are in. You want the month before.
answer = ["payments_mar", "payments_mar", "payments_jan"]
```

```python wrong 15.2: Going back 30 days from March 31 is still in March. Go to the first of the month before you go back.
answer = ["payments_jan", "payments_mar", "payments_dec"]
```

```python wrong 15.2: Right months, but the names of the tables are in small letters. Add .lower().
answer = ["payments_Feb", "payments_Feb", "payments_Dec"]
```

## Nobody is watching, so it has to shout

A SAS program can write `ERROR` in its log and go on. In Python, the program should **stop**. `raise` does that, and the job counts as failed, so people can hear about it:

```python raises
payments = lib("course")["payments_feb"].read()
nobody = payments[payments["ACCT_ID"] == 1]
if nobody.empty:
    raise ValueError("There are no payments. Did the file arrive?")
```

The red text is what you want to see at night, instead of an empty report in someone's inbox.

**Exercise 15.3** Write a function that says whether a table of payments is fit to use. It gives `True` only if the table has rows, and no payment number (`PAY_ID`) is there twice. Try it on the three tables.

```python exercise 15.3
february = lib("course")["payments_feb"].read()
empty = february.head(0)
twice = pd.concat([february, february])


def fit(table):
    return ...


answer = [fit(february), fit(empty), fit(twice)]
```

```hint 15.3
table.empty is True without rows, and table["PAY_ID"].is_unique is True if no number is there twice. Put them together with not and and.
```

```python solution 15.3 ordered
import pandas as pd
from statsforge_sas import lib

february = lib("course")["payments_feb"].read()
empty = february.head(0)
twice = pd.concat([february, february])


def fit(table):
    return not table.empty and table["PAY_ID"].is_unique


answer = [fit(february), fit(empty), fit(twice)]
```

```python wrong 15.3: The empty table passed. It has no number twice, because it has none at all. Check table.empty too.
answer = [True, True, False]
```

```python wrong 15.3: The table with every payment twice passed. Check table["PAY_ID"].is_unique too.
answer = [True, False, True]
```

## Put it in a file

A job is a program or a notebook. This cell writes the program, with everything from above:

```python
program = '''"""Adds up the deposits of a month, or of the one before the run was due."""

import os
from pathlib import Path

import pandas as pd
from statsforge_sas import jobs

options = jobs.parameters({"month": "", "folder": ""})
due = jobs.scheduled_time() or pd.Timestamp.now()
last_day = due.replace(day=1) - pd.Timedelta(days=1)
month = options["month"] or last_day.strftime("%b").lower()

folder = Path(".")
if options["folder"]:
    folder = Path(os.environ["STATSFORGE_TEAM_FOLDER"], options["folder"])

payments = pd.read_csv(folder / f"payments_{month}.csv")
if payments.empty or not payments["PAY_ID"].is_unique:
    raise ValueError(f"The payments of {month} are empty, or some are there twice.")

deposits = payments[payments["TYPE"] == "D"]["AMOUNT"].sum()
(folder / f"deposits_{month}.txt").write_text(f"{deposits:.2f}")
print(f"Deposits of {month}: {deposits:,.2f}")
'''
Path("deposits.py").write_text(program)
```

`jobs.parameters` is what `&sysparm` was. It holds the usual values, and a job can have others. So you can do February again in July.

The program reads a file, so it needs one. Here is the data, beside this notebook:

```python
for month in ["jan", "feb"]:
    lib("course")[f"payments_{month}"].read().to_csv(f"payments_{month}.csv", index=False)
```

**Always run a program yourself before you schedule it.** Outside a job you get the usual values, and you can give others in the same way that a job does:

```python
os.environ["STATSFORGE_JOB_PARAMETERS"] = '{"month": "feb"}'
%run deposits.py
del os.environ["STATSFORGE_JOB_PARAMETERS"]
```

## Make it a job

**These steps are for you to copy into cells.** They aren't cells already, because they use your team's real job list. Your team needs a job account, and you need to be a member and not a reader. If that isn't so, a message says it. Nothing else in the course depends on them.

A job runs as the **team**, and not as you. It has an empty home folder, so it sees neither your files nor the library `course`. What it needs has to be in the team folder or in a team library. This puts the data in a folder there, with your initials in its name:

```py
import shutil

mine = "course-abc"  # put your initials in place of abc, in lowercase letters
place = Path(os.environ["STATSFORGE_TEAM_FOLDER"], mine)
place.mkdir(exist_ok=True)
for month in ["jan", "feb"]:
    shutil.copy(f"payments_{month}.csv", place)
```

Now make the job. It has no schedule, so it runs only when you ask:

```py
jobs.create(mine, "deposits.py", parameters={"month": "feb", "folder": mine})
```

Run it, wait for it, and read its log. `wait=True` stays until the run is done:

```py
run = jobs.run(mine, wait=True)
jobs.log(run)
```

It should show the same amount as your own run did. Then see what a failure looks like, with a month that has no file:

```py
jobs.create(mine, "deposits.py", parameters={"month": "mar", "folder": mine}, replace=True)
try:
    jobs.run(mine, wait=True)
except jobs.JobError as error:
    print(error)
jobs.log(jobs.runs(mine)["run"][0])
```

The log ends with the reason: there's no file `payments_mar.csv`. That is where you look first when something fails at night.

`replace=True` is needed because **a job keeps a copy of your file**. Changing `deposits.py` changes nothing until you create the job again.

Tidy up, so that your team doesn't wonder what this is:

```py
jobs.delete(mine)
shutil.rmtree(place)
```

## A real one

A job that people rely on says more:

```py
jobs.create(
    "monthly-deposits",
    "deposits.py",
    "0 5 1 * *",
    "America/Chicago",
    retries=2,
    retry_minutes=10,
    late_after=60,
    notify=["fraud-ops@example.com"],
)
```

It tries again twice, ten minutes apart. If it still fails, or isn't done an hour after it was due, people get an email.

**Before you use `retries`, ask what happens if it runs twice.** This program writes its whole result again, so a second run does no harm. A program that **adds** rows to a table would add them twice.

## Go deeper (optional)

**One after the other.** In cron, people leave a gap between two programs and hope that the first is done. A job can wait for others instead: `jobs.create("report", "report.ipynb", after="monthly-deposits")`. If the first one fails, the report doesn't start.

**Autosys or Control-M can stay in charge.** They can start a Statsforge job and hear how it went. The [jobs guide](https://github.com/millsks/statsforge/blob/main/docs/guides/jobs.md) shows both, and everything else about jobs.

**In production, jobs should come from Git.** A [release](https://github.com/millsks/statsforge/blob/main/docs/guides/staging.md) holds a team's jobs with their code, and someone approves it. So nobody changes a job at night by hand, and you can always see what ran.

**Next:** the last practice program.
