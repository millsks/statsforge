# See how a result was made

Every table that someone saves through Statsforge remembers what it was made from: the data, the code, the packages, who or what did it, and when. Nobody has to do anything for that, and nobody can change it afterward.

```python
from statsforge_sas import history

history("warehouse.large_alerts")
```

```
warehouse.large_alerts
Saved 2026-12-30 05:14, 42 rows (replaced)
By the job daily-report, run 527bc437a1044b8e, due 2026-12-30 05:10
Code: jobs/daily_report.py, from fraud-reports 12 (a1b2c3d)
Packages: a lock file, 9f3c2a71b0de, on Statsforge 0.1.0
Made from:
  warehouse.alerts_today, 1,204 rows (saved again since)
Used for: warehouse.monthly_summary
```

## What you can ask about

| Give it | To see |
| --- | --- |
| `"library.table"` | How the table was made, and what was made from it |
| A report file, such as `"team/alerts.xlsx"` | How the report was made. It still works if someone renamed or copied the file. |
| A number, such as `"527bc437a1044b8e"` | Everything that one run or notebook saved. Reports keep it in their properties, under comments or keywords. |

If someone changed a report after it was saved, ask with its number instead of the file.

| Then | Shows |
| --- | --- |
| `history(...)` | The newest version, in words |
| `history(...).tree()` | Where it came from, all the way back |
| `history(...).sources()` | What each version was made from, as a table |
| `history(...).uses()` | What was made from it, as a table |

**"Saved again since"** means that a source has changed after it was read. So the result may be out of date.

## How exact it is

| Made by | What is known |
| --- | --- |
| A job from a [release](staging.md) | Everything: the commit, the lock file or pack, and exactly what that run read |
| A job that someone made by hand | The same, but without a commit |
| A notebook or a program that someone ran | Who, when, in which file, and everything that it had read until then. The cells may have run in any order, and may have changed since. |

For anything that has to stand up to a review, use a job from a release.

- **Data is recorded, not kept.** Each record has a fingerprint of the rows. It shows whether they changed, but can't bring them back.
- **Values never appear.** Filters are listed as `region =`, without what they were compared with.
- **You see your own team's records.** Everyone in the team does, readers too.

## What it can't see

- **SAS files are "reported by the session".** Sessions open those directly, so the gateway doesn't see it. Statsforge's own library tells the hub, and someone could make it say something else. Everything else comes from the gateway or the hub.
- **Files that you read or write in another way,** such as with `pd.read_csv` or `to_csv`, aren't recorded.
- **Tables changed outside Statsforge,** such as by a database tool or another system, look unchanged here.
- **Nothing from before this was built.**

## For administrators

Records are kept forever, unless you choose otherwise. Set a number of days for everyone, and another one where the rules are stricter. The closest setting wins:

```toml
[hub]
history_days = 730

[organizations.retail-banking]
history_days = 2555  # seven years

[organizations.retail-banking.teams.fraud-analytics]
history_days = 0  # forever
```

| Question | Answer |
| --- | --- |
| Where are they? | In the hub's schema in PostgreSQL, in the tables that start with `statsforge_history` |
| Who can change them? | Only someone with the hub's database password. Sessions can add what they report about themselves, and nothing else. |
| Do they need backups? | Yes. [Back them up](backup.md) with the rest of the hub's schema. |
| How much space do they need? | A few hundred bytes for each table that a run reads or saves. A notebook that reads the same thing again adds nothing. |
| What if the hub is away? | The data gateway keeps up to 100,000 records in memory and sends them later. If the gateway stops too, they are lost, and its log says how many. |

**Reading and saving takes a little longer,** because the gateway works out a fingerprint of the rows. It adds about 2 seconds for each million rows of a database table. Object storage needs almost nothing for reading, because the files' sizes and dates are used instead.

**Not built yet:** repeating an old run with the same code and packages, and keeping copies of what a job read. [Issue 55](https://github.com/millsks/statsforge/issues/55) tracks both.
