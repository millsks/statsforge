# Run jobs on a schedule

A job runs a Python program or a notebook without anyone signed in, at set times or when someone asks. It runs as the team, not as a person. When its author leaves, it keeps going. When the team's job account loses its access, it stops.

An administrator [sets up the account](#set-up-a-teams-job-account) once for each team.

## Make a job

```python
from statsforge_sas import jobs

jobs.create("daily-report", "team/report.ipynb", "0 17 * * 1-5", "America/Chicago")
```

The schedule has five parts, as in cron: minute, hour, day of the month, month and day of the week. This one runs on weekdays at 17:00, Chicago time. Leave out the schedule and the time zone for a job that runs only when someone asks. The shortest time between runs is 5 minutes.

**The job keeps a copy of the file.** Later edits change nothing until you create the job again with `replace=True`. Only that one file is copied. If it imports code from the team folder, the job uses whatever is there when it runs. For code that shouldn't change by surprise, use a [team package](team-packages.md).

| Function | What it does |
| --- | --- |
| `jobs.all_jobs()` | Lists the team's jobs, with the next run of each |
| `jobs.look("daily-report")` | Shows one job and its code |
| `jobs.run("daily-report", wait=True)` | Runs it now, and waits for it to end |
| `jobs.runs("daily-report")` | Lists its runs, with how each ended |
| `jobs.log(run)` | Shows what a run printed, and why it failed |
| `jobs.output(run)` | Saves the notebook that a run produced, with its results |
| `jobs.stop(run)` | Stops a run |
| `jobs.pause("daily-report")`, `jobs.resume(...)` | Turns the schedule off and on |
| `jobs.delete("daily-report")` | Removes the job |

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

The entitlements can come from the groups of a service account in Active Directory. Then the usual group process gives and removes access. With PingFederate, ask whether a client credentials token can include groups that it looks up for a service account. **This hasn't been tried with a real PingFederate yet.**

**2. Add it to the team:**

```toml
[organizations.retail-banking.teams.fraud-analytics.jobs]
client_id = "statsforge-fraud-jobs"
max_running = 2  # at the same time; others wait
max_hours = 12   # then a run is stopped
keep_runs = 50   # of each job, with their logs
```

Those are the defaults for the last three. Jobs don't count toward `max_sessions`, so allow for them in the namespace's quota. Each uses the team's `cpu_limit` and `mem_limit`.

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
- **Remove `jobs` from the team's settings,** and restart.

## What PostgreSQL has to do

Only store things. The hub looks for due jobs every 10 seconds and does the starting, so the database needs no extension, such as `pg_cron`, and no scheduler of its own. Any PostgreSQL 17 service works.

The hub makes two tables beside its own, in the same schema: `statsforge_jobs` and `statsforge_job_runs`. It needs no new rights for that. The tables hold each job's code, parameters and logs, so [back them up](backup.md).

## In the hub's log

Every change and every run is written as a line that starts with `audit`: `job-save`, `job-approve`, `job-pause`, `job-resume`, `job-delete`, `job-ask`, `job-start` and `job-end`. Each names the team, the job and who asked. The data gateway logs what a job reads and saves under the account's name, such as `job:retail-banking:fraud-analytics`.

## Not built yet

Jobs that follow each other, retries, alerts, and starting a job from a company scheduler such as Autosys are in [issue 52](https://github.com/millsks/statsforge/issues/52). There is no page for jobs in the browser yet, only these functions.
