# Live apps

A live app answers people while they look at it. They can pick another region or date range, and your Python program works out the result. Like a [published page](published-pages.md), it has an address that stays the same, and readers need no notebook and no session.

```python
# team/explore_alerts.py
import panel as pn
from statsforge_sas import lib

pn.extension()
alerts = lib("warehouse")["alerts"].read()
region = pn.widgets.Select(name="Region", options=sorted(alerts["region"].dropna().unique()))


def show(name):
    return pn.pane.DataFrame(alerts[alerts["region"] == name], index=False)


pn.Column("# Alerts", region, pn.bind(show, region)).servable()
```

```python
from statsforge_sas import apps

apps.publish("explore-alerts", "team/explore_alerts.py", title="Explore alerts")
```

```
Explore alerts: https://statsforge.example.com/hub/apps/retail-banking/fraud-analytics/explore-alerts
Opens for your team.
```

Use a page if people only look, and an app if they ask questions. A page opens at once and uses no memory. An app has to start, and keeps memory while people use it. If people choose once and want a result to keep, use a [form](forms.md).

## What you need

- **[Panel](https://panel.holoviz.org).** It's in the visualization pack. From another pack, add `pack="visualization"`.
- **`.servable()`** on whatever people should see. A notebook works too.
- **A [job account](jobs.md#set-up-a-teams-job-account)** for your team, because that's what an app runs as.

Publishing keeps a copy of the file, so later edits change nothing until you publish again. With the same name, the address stays and the new version replaces the old one. Whoever is using it gets the new version after a few seconds, from the start.

## Whose data it shows

**An app reads your team's data as the team's job account, and not as the person who looks at it.** So everyone who can open it can see the same. To show something else to another group, publish another app.

**It can only read.** It can't save tables, files or pages, even if the account can. Otherwise a click by a reader could change your team's data. To collect entries from people, use something else.

The app isn't told who is reading.

## Who can open it

| | A new app | After `apps.share("explore-alerts")` |
| --- | --- | --- |
| The team, including readers | Yes | Yes |
| Someone else with the team's `viewer` claim | No | Yes |
| Anyone else | No | No |

This works [as for pages](published-pages.md#who-can-open-it). `apps.unshare(...)` closes it again, and people who are using it lose it within a minute.

**[Data rules](data-rules.md) still count.** If the job account can see rows or columns that a rule hides from others, the app opens only for people with the same claims. `publish` says which ones.

**If the account can see more than you,** someone else has to approve the app first, as with a job. Their steps are `app = apps.look("explore-alerts")`, read the code, then `apps.approve(app)`.

## When it runs

An app starts when its first reader arrives, which takes up to a minute. It stops after 30 minutes without readers. A tab in the background doesn't count as one.

- **If it starts slowly,** read less data at the start, or ask for totals with [`lib(...).totals()`](database.md).
- **All readers share one copy of the app.** Code at the top runs again for each of them. Put what they can share in a function with [`@pn.cache`](https://panel.holoviz.org/how_to/caching/memoization.html), so that it's read once.
- **If too many of your team's apps run,** the next one waits for a place, and its page says so.

## If it doesn't work

```python
apps.log("explore-alerts")
```

This prints what the app wrote the last time it ran, and why it ended. Readers see only that it couldn't start. After a failure, Statsforge waits a minute before it tries again, and longer each time, up to half an hour. Publishing again starts it at once.

| What you see | What to do |
| --- | --- |
| The page is empty | Mark what to show with `.servable()`. Also look at the log for an error in your code. |
| `No module named 'panel'` | Name a pack that has Panel |
| The app stops, and the log just ends | It may have run out of memory. Read fewer rows or columns, or ask an administrator for a higher limit. |
| `A live app or a form can only read data` | Save from a [job](jobs.md), and let the app read the result |
| A link doesn't open | An app is [sealed off](#why-an-app-is-safe-to-open), so write the address as text |

## Take it down

`apps.take_down("explore-alerts")` stops it and closes it for everyone. Members can also use the button on its page, and administrators the one on their [own page](platform-page.md). `apps.published()` lists your team's apps.

## Publish through a release

With [releases](staging.md#part-2-a-teams-work), put the app in `statsforge-jobs.toml` beside your jobs:

```toml
[apps.explore-alerts]
file = "apps/explore_alerts.py"
title = "Explore alerts"
pack = "visualization"
share = true

[environments.sit.apps.explore-alerts]
share = false
```

| Setting of an app | Meaning |
| --- | --- |
| `file`, `pack`, `project`, `parameters`, `only_in` | As for a [job](staging.md#the-repository). A `project` needs Panel among its packages. |
| `title` | What people see |
| `share` | `true` opens it to people with the `viewer` claim |
| `always_on` | `true` keeps it running without readers, if an administrator allows that |

Going back to an earlier release brings the earlier app back too. **Anyone in the team who can write can still take it down at any time.** It then stays down, also after the next release, until someone uses `apps.put_back("explore-alerts")`.

## Why an app is safe to open

An app is a program that someone on a team wrote. Statsforge shows it in a sealed frame, as it does with pages:

- It can't use the reader's sign-in, or see anything else in Statsforge.
- In the browser, it can talk only to its own program.
- It can't lead the reader to another address, open windows or send forms.

Tests in a real browser try these. The address inside the frame holds a ticket for one reader. It stops working within five minutes after they close the page, and Statsforge checks it again every 20 seconds.

On the server, an app has the same walls around it as a job. What the browser can't send out, the program could, if your [network rules](network-rules.md) allowed it.

## For administrators

Every team with a job account can have apps. Change the limits in the settings file, without a restart:

```toml
[organizations.retail-banking.teams.fraud-analytics.jobs.apps]
max_running = 2     # apps at the same time, and 0 turns them off
idle_minutes = 30   # without readers, until an app stops
mem_limit = "2G"    # of each app, for all of its readers together
cpu_limit = 1
always_on = false   # true lets the team keep apps running without readers
```

The numbers are the defaults. Apps have places of their own, besides sessions and jobs, so **allow for them in the namespace's quota**. Each is one pod.

- **The [page for administrators](platform-page.md)** shows which apps run, when they were last used, and who can open them. If you stop one that somebody is using, it starts again for them. Take it down to end it.
- **The [audit records](audit.md)** say who published, shared, opened and took down each app.
- **Apps are in the hub's database,** with the jobs. [Back it up](backup.md).
- **Your ingress has to allow WebSockets,** as it already does for JupyterLab.
