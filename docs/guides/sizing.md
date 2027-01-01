# How large an installation has to be

**Sessions need nearly all of the memory and processors.** The parts that everyone shares stay small, even with hundreds of people.

## Three sizes

Count the sessions that run at the same time, not everyone who has access. The [page for administrators](platform-page.md) shows the most at once for each team, so start small and look there after a few weeks.

| | Small | Medium | Large |
| --- | --- | --- | --- |
| Sessions at the same time | 25 | 100 | 500 |
| Processors for sessions | 12 | 48 | 225 |
| Memory for sessions | 40 GB | 140 GB | 700 GB |
| The `hub` and `gateway` containers | As in [Kubernetes and OpenShift](deployment.md#size-the-namespace) | The same | 1 CPU requested for each |
| PostgreSQL, besides the teams' own data | 1 processor, 2 GB | 2 processors, 4 GB | 4 processors, 8 GB |

**The session rows are a calculation, not a measurement.** Each session reserves 0.25 processors and 1 GB, and one in ten is calculating with its full 2 processors and 4 GB. Do the same with your own teams' limits. For teams that calculate all day, count more than one in ten.

Add what scheduled [jobs](jobs.md) need in their busiest hour. Each can use the team's full limits. Also add 2 GB for each [live app](live-apps.md) and each report of a [form](forms.md) that runs at the same time.

**Over 1,000 sessions** work in our test, but everyone starts to notice it. We haven't tried more. [Issue 155](https://github.com/millsks/statsforge/issues/155) is about that.

## What one session needs

| | Memory |
| --- | --- |
| JupyterLab, with nothing open | 0.2 GB |
| With one notebook that has loaded pandas and the procedures | 0.35 GB |
| With a table of 10 million rows and 7 columns | 2 to 4.5 GB, depending on the work |

On its own node, a session needs a little more, because it has nobody to share program files with.

## How long common work takes

On 2 processors, with tables that have 7 columns:

| Work | In SAS | 1 million rows | 10 million rows | Memory for 10 million |
| --- | --- | --- | --- | --- |
| Sort by three columns | PROC SORT | 0.7 s | 10 s | 2.4 GB |
| Join with customers | MERGE, BY | 0.4 s | 6 s | 3.0 GB |
| Summarize by region | PROC MEANS | 0.1 s | 1.7 s | 1.9 GB |
| Count by region | PROC FREQ | 0.1 s | 0.6 s | 1.9 GB |
| Regression on four columns | PROC REG | 0.9 s | 6 s | 4.5 GB |
| Sort, with DuckDB | | 0.7 s | 6 s | 3.4 GB |
| Join, with DuckDB | | 0.3 s | 2.3 s | 3.1 GB |
| Summarize, with DuckDB | | 0.1 s | 0.8 s | 1.8 GB |

DuckDB's times include reading the file. The others begin with a table in memory.

**Memory runs out before time does.** The regression on 10 million rows doesn't fit in a session with the usual 4 GB. Raise the team's `mem_limit`, or [work from disk](large-tables.md), which needs a few hundred MB.

## What everyone shares

Measured with 300 and 1,000 sessions, where each person read a table about every 30 seconds:

| | 300 sessions | 1,000 sessions |
| --- | --- | --- |
| Open the hub's page | 0.03 s | 0.4 s |
| Look at a table | 0.06 s | 0.6 s |
| Totals of a table with 50,000 rows | 0.07 s | 0.5 s |
| Start a session, apart from JupyterLab itself | 1.8 s | 2.1 s |
| The hub: processors, memory | 0.15, 160 MB | 0.4, 210 MB |
| The gateway: processors, memory | 0.1, 160 MB | 0.2, 220 MB |

95 in 100 were at least this fast. JupyterLab took another 4 to 8 seconds to start.

- **The hub uses one processor,** so more than 1 CPU does nothing for it. The gateway can use several, when people read large tables at the same time.
- **A million rows with five columns took 0.8 seconds,** and four such reads at once took 2. The gateway then used 630 MB, and a little less than half of the time was the database's.
- **Nobody can use up the gateway alone.** Each person has four reads or saves at a time, and the others wait for their turn. So does each run of a job.

Two settings change what the gateway does at once. Both need a restart:

```toml
[data]
max_connections = 10  # to the database, for small reads. Large reads and saving have as many of their own.
reads_per_person = 4
```

Raise `max_connections` if people see "The data gateway is busy" and the database still has room. PostgreSQL has to allow about 70 connections for Statsforge with these settings, and three more for each one that you add.

## Measure it yourself

With a [copy of the repository](development.md) on Linux or macOS:

```bash
pixi run load-test --people 100 --real 3
pixi run time-work --rows 1000000 10000000
```

**The load test** makes its own copy of Statsforge, with its own ports and made-up people. They all sign in, start sessions and read data through the gateway. It deletes nothing of yours. Most sessions are stand-ins that only talk like JupyterLab does, so hundreds fit on a laptop. `--real` adds real ones, with about 0.4 GB each. `--sign-in-delay` is how long the sign-in service takes, and 0.2 seconds is the usual.

It ends with an error if anything was refused or failed. Every number is in `.dev/performance`.

**To compare with SAS,** run [same-work.sas](../../tests/performance/same-work.sas). It makes a table like ours and does the same work.

> [!IMPORTANT]
> Some SAS licenses limit who may see times like these. Check yours before you share them.

## What these numbers can't say

They come from one Linux computer with 2 processors and 8 GB. The hub, the gateway, the database and the test itself shared those, so a real server should do better. These things weren't part of it:

- **Kubernetes or OpenShift.** Starting a pod takes longer, above all when a node gets the image for the first time.
- **Network storage,** which decides how fast SAS files open.
- **Your database and its tables.** A slow query stays slow.
- **Your sign-in service,** when a whole company arrives at 9 o'clock.
