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

- **Data is recorded, not kept,** unless your team [keeps copies](#keep-copies-of-the-data). Each record has a fingerprint of the rows. It shows whether they changed, but can't bring them back.
- **Values never appear.** Filters are listed as `region =`, without what they were compared with.
- **You see your own team's records.** Everyone in the team does, readers too.

## Do a run again

This shows whether an old result can still be made, for example for a review. You need to be a member of the team, and the number of a job's run:

```python
from statsforge_sas import jobs

jobs.repeat("527bc437a1044b8e")
```

```
The job daily-report, for 2026-12-30 05:10, done again: succeeded
Code: the same
Packages: the same, from the lock file
Read:
  warehouse.alerts_today: different, 1,204 rows then and 1,310 rows now
Would have saved:
  warehouse.large_alerts: different, 42 rows then and 45 rows now
No table or file was changed.
```

**It changes nothing.** What it would save is only compared, and then thrown away. The team folder is only for reading, and a report goes away with the run. Nobody gets an alert, and no other job follows.

| | What the run gets |
| --- | --- |
| Code | Exactly what ran then, even if the job has changed or is gone |
| Packages | The same lock file. Without one, the same image, if your registry still has it. |
| Parameters and scheduled time | The same |
| Data | As it is now. With `inputs="then"`, the copies of what the first run read, if your team [keeps them](#keep-copies-of-the-data). |

So `inputs="now"` answers "has the data changed?", and `inputs="then"` answers "does this code really give this result?".

- **"Different" with the same data** means that the code itself isn't exact, such as when it uses random numbers without a seed, or today's date. Use `jobs.scheduled_time()` for the date.
- **Tables are compared by their rows,** in any order. In object storage, the order counts too. Reports aren't compared.
- **"Can't be compared"** means that the first run was before an upgrade of Statsforge that compares tables in a new way. It says nothing about the data.
- **SAS files are read as they are now,** also with `inputs="then"`.
- **What doesn't work:** a run that writes files to the team folder by itself, that reads a table after it added rows to it, or that asks for `totals` of a table that it saved itself. It then fails and says why.
- **It is refused** if the team's job account can see more now than it could then.
- **`jobs.look_at_repeat(...)`** shows the comparison again, with the number of the repeated run.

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

### Keep copies of the data

By default, only fingerprints are kept. A team with stricter rules can keep a copy of everything that its jobs read from databases and object storage:

```toml
[data]
copies = "/var/lib/statsforge/copies"  # or s3://bucket/folder, with your object_storage

[organizations.retail-banking.teams.fraud-analytics]
keep_inputs_days = 2555  # seven years
```

`keep_inputs_days` works for the whole platform under `[hub]`, for an organization, or for a team. The closest one wins, and 0 keeps none.

| Question | Answer |
| --- | --- |
| What is copied? | The rows and columns that a job reads, compressed. Reads by hand and SAS files aren't. |
| How much space do they need? | As much as the jobs read, once. A table that hasn't changed isn't copied again. |
| Who can read them? | Only the data gateway. People can use one only by repeating its run. |
| What if someone loses access? | [Data rules](data-rules.md) are checked again. If they have changed for that table, or for the job account, its copy can't be used. |
| What if a copy can't be saved? | The job fails, and says so. Otherwise nobody would notice that it is missing. |
| When are they deleted? | Once an hour, when they are older than the setting. If you set it to 0, no new ones are made and the old ones stay. |
| Can someone change one? | A changed copy is noticed and refused. |

- **Copies hold real data.** Encrypt the place, limit who can reach it, and [back it up](backup.md) like the tables themselves.
- **On Kubernetes, a folder needs a claim** that is mounted in the `gateway` container. The place in object storage can't be inside a library's.
- **`history_days` has to be at least as long,** because a copy without its record is of no use.

**Reading and saving takes a little longer,** because the gateway works out a fingerprint of the rows. It adds about 2 seconds for each million rows of a database table. Object storage needs almost nothing for reading, because the files' sizes and dates are used instead.

The code of each run is kept as long as its record. The same code is stored only once.

### Keep the packages

To see which packages a run had, and what is known about them today, see [packages and vulnerabilities](sboms.md).

By default, a run can be repeated as long as its packages are still at their [source](package-sources.md). Artifactory usually keeps them. If yours doesn't, Statsforge can keep its own copies for as long as you say:

```toml
[package_gateway]
copies = "/var/lib/statsforge/kept-packages"

[organizations.retail-banking]
keep_packages_days = 2555  # seven years
```

`keep_packages_days` works for the whole platform, an organization or a team, in the same way. `history_days` has to be at least as long.

**A kept copy is no way around a security decision.** A package can disappear because it isn't safe any more:

| Who asks for a package that | Is gone from the source | Is blocked by the source, with error 403 |
| --- | --- | --- |
| A person, or a scheduled job | Gets an error | Gets an error |
| A [repeated run](#do-a-run-again), which changes nothing | Gets the copy | Gets an error |

If the source doesn't answer at all, only a repeated run gets the copy.

- **What is kept:** the conda and Python packages in the lock file of each job that [has its own](staging.md#lock-the-packages). Each file is stored once, and checked against the lock file.
- **When:** shortly after the run starts. If a package can't be kept, the package gateway's log says why.
- **When they go:** once no run within that time needs them. If you set it to 0, no new ones are kept and the old ones stay.
- **On Kubernetes,** the folder needs a claim that is mounted in the `packages` container.

**Jobs without a lock file use the packages in the image,** so the old image has to stay in your registry. This lists which ones, for teams with `keep_packages_days`:

```
kubectl exec deploy/statsforge -c hub -- python -m statsforge_hub.needed
```
