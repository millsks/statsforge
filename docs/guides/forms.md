# Forms: reports with choices

A form lets someone pick a region or a date and run a report, without seeing any code. It does what a stored process with prompts does in SAS. You write a program and say what it asks. Statsforge shows the questions, checks the answers and runs the program.

```python
# team/alerts_by_region.py
from datetime import date

from statsforge_sas import forms, lib
from statsforge_sas.report import Report

chosen = forms.chosen({"region": "WEST", "since": date(2026, 12, 1)})

alerts = lib("warehouse")["alerts"].read(where=[("region", "=", chosen["region"]), ("opened", ">=", chosen["since"])])
report = Report(f"Alerts in {chosen['region']}").table(alerts)
forms.show(report, "alerts.xlsx", "alerts.pdf")
```

```python
from statsforge_sas import forms

forms.publish(
    "alerts-by-region",
    "team/alerts_by_region.py",
    title="Alerts by region",
    ask={
        "region": forms.choice(["EAST", "WEST"]),
        "since": forms.date("today-30", max="today", label="Opened since"),
    },
)
```

```
Alerts by region: https://statsforge.example.com/hub/forms/retail-banking/fraud-analytics/alerts-by-region
Opens for your team.
```

| Use | If people |
| --- | --- |
| A [page](published-pages.md) | All look at the same finished result |
| A form | Need a result of their own, often with a file to download |
| A [live app](live-apps.md) | Keep changing things, and expect an answer within a second |

A form takes longer than an app, because each run starts a program. Expect about half a minute, and more if the report itself is slow. It uses memory only while it runs.

## What you need

A [job account](jobs.md#set-up-a-teams-job-account) for your team, because that's what a form runs as. Any pack works.

Publishing keeps a copy of the file, so later edits change nothing until you publish again. With the same name, the address stays.

## Ask for something

| Question | What people see | What the program gets |
| --- | --- | --- |
| `forms.choice(["EAST", "WEST"])` | A list | One of the values, as you wrote it |
| `forms.choice({"E": "East", "W": "West"})` | East, West | `"E"` or `"W"` |
| `forms.choice([...], many=True)` | Boxes to tick | A list of values |
| `forms.date("today-30", min="2026-01-01", max="today")` | A calendar | A `date` |
| `forms.number(100, min=0, whole=True)` | A box | A number |
| `forms.text(max_length=50)` | A box | Text on one line |
| `forms.yes_no()` | A box to tick | `True` or `False` |

- **The first value is where the form starts.** Without one, people have to answer.
- **Every question can have** a `label`, a `help` text below it, and `optional=True`. Then it gives `None`, or an empty list, if people leave it out.
- **Days can move with the calendar:** `"today"`, `"today-30"` or `"today+7"`. Say where a day begins with `time_zone="America/Chicago"` when you publish. Otherwise it's UTC.
- **Up to 20 questions,** and 500 values to choose from in each.

The values of a choice are those at the time you publish. To offer new ones, publish again.

**A link can fill in the form.** For example, `.../alerts-by-region?region=WEST&since=2026-12-01` opens it with those answers. It doesn't run anything until someone presses the button.

## Write the program

- **`forms.chosen(usual)`** gives the reader's answers. In your own session it gives back `usual`, so you can run the file while you work on it. `parameters={...}` in `publish` adds values that readers can't change.
- **`forms.show(what, *files)`** gives them the result: a [`Report`](reports.md), a table, a chart from Plotly or Altair, a Panel layout or an `.html` file. Name files that they can download. A `Report` saves itself under a name that isn't there yet, such as `alerts.xlsx`. Save anything else first.
- **`forms.reader()`** says who is running it, by the name that they sign in with.
- **If there is nothing to report,** show that: `forms.show(Report("Alerts").text("No alerts since that day."))`.

A result can have 10 files, with 50 MB together.

**Use answers as values, and never as code.** Statsforge checks each one before your program starts. A choice can only be one of yours, and a date or number is always that. Text can be anything that fits on one line, so pass it to `where=`, and don't put it into SQL, a file name or `eval`.

## Whose data it uses

**A form reads your team's data as the team's job account, and not as the person who runs it.** So someone can get the report without access to the tables behind it, and your program decides what they see. Anyone who can open the form can enter any answer that it allows. If people may only see some of them, check `forms.reader()` in the program.

**It can only read.** It can't save tables, files or pages, even if the account can. Otherwise an answer by a reader could change your team's data.

## Who can run it

| | A new form | After `forms.share("alerts-by-region")` |
| --- | --- | --- |
| The team, including readers | Yes | Yes |
| Someone else with the team's `viewer` claim | No | Yes |
| Anyone else | No | No |

This works [as for pages](published-pages.md#who-can-open-it). If the job account can see what a [data rule](data-rules.md) hides from others, the form opens only for people with the same claims.

**If the account can see more than you,** someone else has to approve the form first, as with a job: `form = forms.look("alerts-by-region")`, read the code, then `forms.approve(form)`.

## Who sees the result

**Only the person who ran it.** Your team, administrators and the form's author can't open it. That person can open it again for seven days, from the form's own page. They need to be allowed to open the form at that time too.

Your team does see who ran it and when, and **what the program printed**. So don't print what only the reader should see. The [audit records](audit.md) also hold the answers that people gave.

## When it runs

Two reports of a team can run at the same time, and others wait in turn. Each person can have one going for each team. A report is stopped after 15 minutes. An administrator can change all of that.

If you publish a new version, reports that are still waiting stop, because their answers may not fit any more.

## If it doesn't work

```python
forms.runs("alerts-by-region")  # who ran it, and how that went
forms.log("alerts-by-region")  # what the program wrote the last time
```

`forms.log(name, run="...")` shows an earlier run, by its `id` in that table. Readers see only that the report couldn't be made.

| What you see | What to do |
| --- | --- |
| `It gave nothing to show` | End the program with `forms.show(...)`. Look for an early exit. |
| `A live app or a form can only read data` | Save from a [job](jobs.md), and let the form read the result |
| `The result loads https://...` | Put charts into the page itself, [as for pages](published-pages.md) |
| It was stopped after 15 minutes | Ask for totals in the database, or prepare a table with a job |

## Take it down

`forms.take_down("alerts-by-region")` closes it for everyone, stops its reports, and nobody can open its results any more. Members can also use the button on its page, and administrators the one on their [own page](platform-page.md). `forms.published()` lists your team's forms.

## Publish through a release

With [releases](staging.md#part-2-a-teams-work), put the form in `statsforge-jobs.toml` beside your jobs:

```toml
[forms.alerts-by-region]
file = "forms/alerts_by_region.py"
title = "Alerts by region"
pack = "data-science"
time_zone = "America/Chicago"
share = true

[forms.alerts-by-region.ask.region]
type = "choice"
options = ["EAST", "WEST"]

[forms.alerts-by-region.ask.since]
type = "date"
label = "Opened since"
default = "today-30"
max = "today"

[environments.sit.forms.alerts-by-region]
share = false
```

| Setting | Meaning |
| --- | --- |
| `file`, `pack`, `project`, `parameters`, `only_in` | As for a [job](staging.md#the-repository) |
| `title`, `share`, `time_zone` | As in `forms.publish` |
| `ask.<name>` | `type` is `choice`, `date`, `number`, `text` or `yes_no`. The rest has the names from above, with `options` for the values of a choice. |

A form that someone took down stays down, also after the next release, until someone uses `forms.put_back("alerts-by-region")`.

## For administrators

Every team with a job account can have forms. Change the limits in the settings file, without a restart:

```toml
[organizations.retail-banking.teams.fraud-analytics.jobs.forms]
max_running = 2    # reports at the same time, and 0 turns forms off
max_minutes = 15   # of one report
keep_days = 7      # how long people can open a result again
mem_limit = "2G"   # of each report
cpu_limit = 1
```

The numbers are the defaults. Reports have places of their own, besides sessions, jobs and apps, so **allow for them in the namespace's quota**. Each is one pod.

- **Results are in the hub's database,** in `statsforge_form_results` and `statsforge_form_files`. Statsforge keeps the last 20 of each form for each person, and deletes older ones once an hour. Your [backups](backup.md) hold them too.
- **The [page for administrators](platform-page.md)** shows which reports run, and can stop them. It can take forms down, but not show results.
- **The [audit records](audit.md)** say who asked for what, and who opened or downloaded a result.
- **A result is sealed off** in the browser like a [published page](published-pages.md), and a download is always saved and never opened in Statsforge.
