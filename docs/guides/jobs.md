# Run jobs on a schedule

A job runs a Python program or a notebook without anyone signed in, at set times or when someone asks. It runs as the team, not as a person. When its author leaves, it keeps going. When the team's job account loses its access, it stops.

An administrator [sets up the account](#set-up-a-teams-job-account) once for each team.

## Make a job

```python
from statsforge_sas import jobs

jobs.create("daily-report", "team/report.ipynb", "0 17 * * 1-5", "America/Chicago")
```

The schedule has five parts, as in cron: minute, hour, day of the month, month and day of the week. This one runs on weekdays at 17:00, Chicago time. Leave out the schedule and the time zone for a job that runs only when someone asks. The shortest time between runs is 5 minutes.

**The job keeps a copy of the file.** Later edits change nothing until you create the job again with `replace=True`. Only that one file is copied. If it imports code from the team folder, the job uses whatever is there when it runs. For code that shouldn't change by surprise, use a [team package](team-packages.md), or a release.

To see what a table was made from, and by which run, see [how a result was made](history.md). To see which packages a run had, see [packages and vulnerabilities](sboms.md).

**In production, jobs should come from Git.** A pipeline sends a release with all of a team's jobs, their code and whatever they import, and someone approves it. See [Move work from development to production](staging.md).

| Function | What it does |
| --- | --- |
| `jobs.all_jobs()` | Lists the team's jobs, with the next run of each |
| `jobs.look("daily-report")` | Shows one job and its code |
| `jobs.run("daily-report", wait=True)` | Runs it now, and waits for it to end |
| `jobs.rerun(run)` | Does a failed run again, and goes on with the [jobs after it](#run-jobs-in-order) |
| `jobs.repeat(run)` | Does an old run again only to compare, and [changes nothing](history.md#do-a-run-again) |
| `jobs.runs("daily-report")` | Lists its runs, with how each ended |
| `jobs.log(run)` | Shows what a run printed, and why it failed |
| `jobs.output(run)` | Saves the notebook that a run produced, with its results |
| `jobs.stop(run)` | Stops a run |
| `jobs.pause("daily-report")`, `jobs.resume(...)` | Turns the schedule off and on |
| `jobs.delete("daily-report")` | Removes the job |

## Run jobs in order

Give a job `after` in place of a schedule. It starts each time the jobs before it have succeeded.

```python
jobs.create("load-sales", "team/load_sales.py", "0 5 * * *", "America/Chicago")
jobs.create("load-customers", "team/load_customers.py", "30 5 * * *", "America/Chicago")
jobs.create("report", "team/report.ipynb", after=["load-sales", "load-customers"])
jobs.create("send-report", "team/send.py", after="report")
```

- **After several jobs,** it starts once all of them have succeeded since the last time it started. It also waits while anything earlier in the chain is still going or has failed. So a report never mixes today's sales with yesterday's customers.
- **The scheduled time is passed along.** `jobs.scheduled_time()` is the time of the jobs at the start, even if a later one runs after midnight. With several, it's the latest of theirs.
- **`jobs.all_jobs()` shows what each job waits for.**
- **A job can follow only jobs of its own team.** To delete a job, first change or delete what comes after it.
- **Leave room between runs.** If a chain is due again before it's done, a job that follows several may keep waiting.

### When one of them fails

Nothing after it starts, and the alert names the jobs that didn't. Correct the cause, then go on from there:

```python
jobs.runs()  # find the run that failed
jobs.rerun("3f2a9c...")
```

This runs the job again, as it is now, for the same scheduled time. If it succeeds, the rest of the chain follows. What had succeeded isn't done again.

`jobs.run("load-sales")` runs one job by itself, so you can try something without starting the rest. Add `followers=True` to start the whole chain.

### Wait for a file or a table

Put this in the first job of a chain:

```python
due = jobs.scheduled_time()
jobs.wait_for_file(f"{team}/incoming/sales_{due:%Y%m%d}.csv", hours=3)
jobs.wait_for_table("warehouse", "customers", where=[("load_date", "=", due.date())], hours=3)
```

If it doesn't arrive in time, the job fails and people hear about it.

- **A file counts once it has stopped changing** for 30 seconds, so a copy that is still under way isn't read. Its name can hold `*`, and then the newest one counts.
- **Use a name or a filter with the date.** Yesterday's file would count too.
- **A waiting job takes one of the team's places,** so raise `max_running` if several wait at the same time.

## What the code gets

```python
from statsforge_sas import jobs, lib

options = jobs.parameters({"region": "EAST"})  # these are the usual ones, for when you try it yourself
due = jobs.scheduled_time()  # None outside a job
alerts = lib("warehouse")["alerts"].read(where=[("region", "=", options["region"])])
```

Give parameters when you create the job: `jobs.create(..., parameters={"region": "WEST"})`.

- **The team's libraries and folder,** as in any session. `STATSFORGE_TEAM_FOLDER` holds the folder's path. Save results there or in the database.
- **An empty home folder,** which is deleted afterward. It isn't anyone's own.
- **One of the organization's packs:** the one you were using, unless you name another with `pack`. People's own Pixi projects don't work in jobs yet.
- **The time it was due,** even if it started late.

A program succeeds if it ends normally. A notebook succeeds if every cell does. Don't print secrets or personal data, because the log is kept.

## Hear about problems

```python
jobs.create(
    "daily-report",
    "team/report.ipynb",
    "0 17 * * 1-5",
    "America/Chicago",
    retries=2,
    retry_minutes=10,  # try again twice, ten minutes apart
    late_after=60,  # it should be done an hour after it was due
    notify=["fraud-ops@example.com", "fraud-teams"],  # an address, and a channel that an administrator set up
)

jobs.try_alert("fraud-teams")  # sends a test
```

| The alert says | When |
| --- | --- |
| The job **failed** | A scheduled run failed, with every retry used up |
| The job **is late** | A run isn't done `late_after` minutes after it was due, for any reason. The run goes on. |
| The job **works again** | The first run that succeeds after a failure that people heard about |

- **One alert a day at most** while a job keeps failing or keeps being late.
- **No alert for runs that someone asked for,** or that someone stopped. They know already.
- **An alert never holds the log,** or anything else that the job wrote. A [data rule](data-rules.md) may hide that from the person who reads it. It says how to open the log in Statsforge.
- **An administrator can set `notify` for a whole team.** They hear about all of its jobs, along with the job's own `notify`.

**Before you use `retries`,** make sure that running the program twice does no harm. A retry runs all of it again, with the same scheduled time. Saving a whole table is safe. Adding rows to one can add them twice. A job isn't tried again if it needs approval, has lost its access or was changed, paused or stopped.

If Statsforge itself is down, no alert comes until it's back. Let your company's own monitoring watch the web address.

## When something is late

| What happens | What the job does |
| --- | --- |
| Statsforge was down when it was due | Runs as soon as Statsforge is back, once, for the latest time it missed. Then it follows the schedule again. |
| It is still running when it's due again | The next run waits for it. If another run is already waiting, the new one is skipped and listed as skipped. |
| The team already runs as many as it may | Waits for a place |
| Statsforge restarts while it runs | On Kubernetes, it goes on, and reports how it went afterward |
| Statsforge restarts while it reads or saves a table | Tries again for 5 minutes. A save that was cut off halfway isn't repeated, so that no rows are added twice, and the job fails. |
| The sign-in service or the hub isn't answering at the start | Tries again for an hour, then fails |
| The clocks change | Runs once that night, not twice and not never |

There is no limit on how late a missed run can start. A job that was due on Friday can run on Monday if Statsforge was down all weekend.

## Who may do what

| | Readers | Members and admins | Jobs |
| --- | --- | --- | --- |
| See jobs and runs | Yes | Yes | No |
| Stop a run | Yes | Yes | No |
| Create, change, run, pause or delete a job | No | Yes | No |
| Approve a job | No | Yes, but not your own | No |

**Approval** is needed only when the job account can see more than the author, because a [data rule](data-rules.md) names a claim that the account has and the author doesn't. Without it, someone could read hidden rows through a job. Another member who has those claims looks at the code and approves it:

```python
job = jobs.look("daily-report")
job  # read the code
jobs.approve(job)
```

- Any change to the job starts over with approval.
- If the account gains a claim later, its jobs need approval again. One that is running stops.
- Logs and output are shown only to people who have every claim that the run had.
- Whatever a job saves in the team's folder or tables is open to the whole team, as with anything else that is saved there.

## Set up a team's job account

Each team gets a client of its own at your identity provider. The hub signs in as that client, and reads its entitlements the same way as a person's. It does this before every run, and every five minutes while one is going.

```mermaid
sequenceDiagram
    participant H as Hub
    participant I as IdP
    participant J as The job's container
    participant G as Data gateway
    H->>I: The team's client ID and secret
    I-->>H: A signed token with entitlements
    Note over H: Check the signature. Keep only this team's entitlements.
    H->>J: Start the run
    J->>G: Read or save a table
    G->>H: Whose session is this, and what may it reach now?
    Note over H,I: Asked again every 5 minutes. If the entitlement is gone, the run stops.
```

**1. Ask your IdP team for a client,** one for each team and environment, with:

- **The client credentials grant**
- **An access token that is a signed JWT,** not an opaque one, with the same entitlements claim as for people
- **An entitlement for that one team,** as `member` if its jobs save anything. Entitlements for other teams are ignored.
- **A client ID that nothing else uses.** People's sign-in needs a different one.

The entitlements can come from the groups of a service account in Active Directory. Then the usual group process gives and removes access. With PingFederate, a client credentials token can include groups that it looks up for a service account. Ask for them to be looked up fresh for each token, or removing a group takes effect only once a saved copy expires. **Statsforge hasn't been tried with a real PingFederate yet.**

**2. Add it to the team:**

```toml
[organizations.retail-banking.teams.fraud-analytics.jobs]
client_id = "statsforge-fraud-jobs"
max_running = 2  # at the same time; others wait
max_hours = 12   # then a run is stopped
keep_runs = 50   # of each job, with their logs
notify = ["fraud-ops@example.com"]  # hears about all of the team's jobs
```

The numbers are the defaults. Jobs don't count toward `max_sessions`, so allow for them in the namespace's quota. Each uses the team's `cpu_limit` and `mem_limit`. With a job account, the team can also publish [live apps](live-apps.md#for-administrators) and [forms](forms.md#for-administrators), which have limits of their own.

**3. Save the client secret** in the Secret `statsforge-jobs`, as a key called `<organization>--<team>`, such as `retail-banking--fraud-analytics`. Only the hub can read it, so job code never sees it. A changed secret works right away.

**4. Check it.** This signs in as each team's client and says what is missing:

```
python -m statsforge_hub.check hub --connect
```

These settings go under `[oidc]`, if you need them:

| Setting | What it is |
| --- | --- |
| `job_scopes` | Scopes to ask for, such as `["statsforge-jobs"]` |
| `job_audience` | Who the token has to be for. If you leave it out, that isn't checked. |
| `jwks_url` | Where the IdP lists its signing keys. Only needed without `server_url`. |
| `issuer` | What the IdP calls itself in a token. Only needed without `server_url`. |

The hub accepts only tokens signed with a private key, such as `RS256` or `ES256`. It checks the signature, the expiry, the issuer if it knows it, and that the token belongs to this client.

### Remove access

Any of these stops the team's jobs:

- **Take the entitlement away** at the identity provider, or disable the client. Running jobs stop within five minutes.
- **Remove `jobs` from the team's settings.** Running jobs stop within a minute.

## Set up email

```toml
[email]
server = "smtp.example.com"
sender = "statsforge@example.com"
domains = ["example.com"]  # nobody anywhere else can get email
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `security` | `starttls` | `starttls` and `tls` encrypt the connection and check the server's certificate. `none` does neither, for an internal relay that offers nothing better. |
| `port` | 587, 465 for `tls`, or 25 for `none` | |
| `username` | None | If your server wants a sign-in. Its password goes in the file `email-password`, beside the hub's other [secrets](secrets.md). |
| `ca_file` | The usual authorities | Your company's own certificate authority, if it signed the server's certificate |

`python -m statsforge_hub.check hub --connect` connects and signs in, without sending anything. Emails wait in the database, so a restart loses none. If the server can't be reached, the hub tries for a day.

On your own computer, `pixi run dev` has a small mail server. It keeps every email in `.dev/mail` and sends nothing.

## Teams, Slack and other services

Give each destination a name. Jobs then use the name in `notify`.

```toml
[alert_channels.fraud-teams]
kind = "teams"
teams = ["retail-banking/fraud-analytics"]  # who may use it: teams or organizations; leave it out for everyone

[alert_channels.fraud-slack]
kind = "slack"
```

**The address is a secret,** because anyone who has it can post there. Put it in a file named after the channel, in the Secret `statsforge-alerts`. Locally, that is `.dev/secrets/alerts/fraud-teams`.

| Kind | Where the address comes from |
| --- | --- |
| `teams` | In the Workflows app in Teams, the workflow that posts to a channel when a webhook request is received. The older incoming webhook connectors aren't supported. |
| `slack` | A Slack app with incoming webhooks turned on |

A Teams workflow belongs to the person who made it. If they leave, it can stop, so use a shared account or add a second owner.

**For anything else,** such as PagerDuty, ServiceNow or a service of your own, describe the call:

```toml
[alert_channels.on-call]
kind = "api"
url = "https://events.pagerduty.com/v2/enqueue"

[alert_channels.on-call.body]
routing_key = "{secret}"
event_action = "trigger"
dedup_key = "{team}/{job}"
payload = { summary = "{title}", source = "Statsforge", severity = "error" }

[alert_channels.on-call.body_works]  # when the job works again
routing_key = "{secret}"
event_action = "resolve"
dedup_key = "{team}/{job}"
```

- It's an HTTPS `POST` with JSON. Without `body`, it sends all of the values below.
- Add `headers = { Authorization = "Bearer {secret}" }` if the service wants a token there.
- `{secret}` comes from the file named after the channel. The rest are `{event}` (`failed`, `late`, `works` or `test`), `{title}`, `{team}`, `{job}`, `{run}`, `{due}`, `{reason}` and `{text}`, which is everything as plain text.

**These also apply to every kind of channel:**

- `ca_file` names your company's own certificate authority, if it needs one.
- The hub makes the call. If it needs a proxy to get out, set `HTTPS_PROXY` on the hub's container, and `NO_PROXY` for everything inside.
- Each channel has its own copy of an alert, so one that is down doesn't hold up the others. It is tried for a day.

**None of these has been tried with a real Teams, Slack or PagerDuty yet.** Tests use a stand-in that checks what it is sent. Use `jobs.try_alert` to see yours.

## What PostgreSQL has to do

Only store things. The hub looks for due jobs every 10 seconds and does the starting, so the database needs no extension, such as `pg_cron`, and no scheduler of its own. Any PostgreSQL 17 service works.

The hub makes four tables beside its own, in the same schema: `statsforge_jobs`, `statsforge_job_runs`, `statsforge_job_alerts` and `statsforge_job_releases`. It needs no new rights for that. The tables hold each job's code, parameters and logs, and the files of releases, up to 20 MB each, so [back them up](backup.md).

## In the audit records

Every change and every run is in the [audit records](audit.md), as events that start with `job.`. What a job reads and saves is there too, under the account's name, such as `job:retail-banking:fraud-analytics`. All records of one run have the same `trace_id`.

## Start jobs from another scheduler

If your company runs everything from Autosys, Control-M or something else, let it start Statsforge jobs too. Create the job here without a schedule, and let the other scheduler decide when.

### Give the scheduler access

1. Ask your IdP team for a client for the scheduler, with the client credentials grant, as for a [team's job account](#set-up-a-teams-job-account). It needs its own client ID, and an entitlement as `member` for each team whose jobs it runs.
2. Name it in the team's settings:

```toml
[organizations.retail-banking.teams.fraud-analytics.jobs]
client_id = "statsforge-fraud-jobs"
schedulers = ["autosys-prod"]
```

It needs both, the entitlement and the setting. It can run the team's jobs, stop them and read their results, and nothing else. The job itself still runs with the team's own account.

### With a command

This suits a scheduler that runs commands on a utility server. The command starts the job, waits for it, prints its log, and ends with a code that says how it went.

```
statsforge job run retail-banking/fraud-analytics daily-report
```

It comes with the `statsforge` package, needs only Python 3.11 or later, and runs on Linux, macOS and Windows. Set these on the server, or use the options with the same names:

| Variable | Option | |
| --- | --- | --- |
| `STATSFORGE_URL` | `--url` | The address that people use |
| `STATSFORGE_CLIENT_ID` | `--client-id` | The scheduler's client |
| `STATSFORGE_CLIENT_SECRET` | `--secret-file` | Its secret. A file that only the scheduler's account can read is safer than a variable. |
| `STATSFORGE_TOKEN_URL` | `--token-url` | Optional. The command then gets a token from your IdP, and Statsforge never sees the secret. |

| Exit code | Meaning |
| --- | --- |
| 0 | The job succeeded |
| 1 | It failed, or someone stopped it |
| 2 | The command was typed wrong |
| 3 | Statsforge refused, for example because there is no such job, or it's already running |
| 4 | Statsforge didn't answer for 10 minutes |
| 5 | It wasn't done after `--hours`, so the command stopped it |

An Autosys job could look like this:

```
insert_job: fraud_daily_report
job_type: CMD
machine: utility01
owner: svc_autosys
command: statsforge job run retail-banking/fraud-analytics daily-report --secret-file /etc/statsforge/client-secret
date_conditions: 1
days_of_week: mo,tu,we,th,fr
start_times: "17:00"
alarm_if_fail: 1
```

- **Stopping it there stops the job here.** The command passes that on when it gets `SIGTERM`.
- **A restart of Statsforge doesn't fail it.** The command keeps asking, and never starts a job twice.
- **`--due 2026-12-30T17:00:00-06:00`** sets what `jobs.scheduled_time()` returns, for running a day again. Without it, that is the moment the job was asked for.
- **`--followers`** also starts the [jobs after it](#run-jobs-in-order) in Statsforge.

### With a web address

This suits a scheduler that makes web calls. Sign in with the client's ID and secret as HTTP Basic, or send a token from your IdP as `Bearer`.

```
base=https://statsforge.example.com/hub/api/statsforge/teams/retail-banking/fraud-analytics
curl -u "autosys-prod:$SECRET" -X POST -H 'Content-Type: application/json' -d '{}' $base/jobs/daily-report/run
curl -u "autosys-prod:$SECRET" $base/runs/3f2a9c.../result
```

| Call | What it does |
| --- | --- |
| `POST /jobs/<job>/run` | Starts the job, and answers with the run's `id`. The body can hold `due`, `followers` and `key`. |
| `GET /runs/<id>` | How it's going: `state`, `reason`, `log`, the times, and whether it's `done` |
| `GET /runs/<id>/result` | The same, but the status says it: 202 while it runs, 200 if it succeeded, 409 if not |
| `DELETE /runs/<id>` | Stops it |

- **`key` is any text that is different for each run you want.** If the answer to a call gets lost, call again with the same key. You get the same run, and nothing starts twice.
- **Retries are followed.** If the job tries again after a failure, the first `id` leads to the last try.
- **The log is left out** if a [data rule](data-rules.md) hides something from the scheduler's client.

**Alerts:** Statsforge sends none for these runs, because the other scheduler has its own. Everything is in the [hub's log](#in-the-hubs-log), as `scheduler:autosys-prod`.

**None of this has been tried with a real Autosys or Control-M yet.**

## Not built yet

There is no page for jobs in the browser yet, only these functions.
