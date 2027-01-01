# Audit records

Statsforge writes down who did what: sign-ins, sessions, data that was read or saved, packages, Git, jobs, releases, and what was refused. This page is for the people who collect, search and check those records.

## How they get to your logging system

Statsforge doesn't connect to Splunk or any other logging system. Each record is one line of JSON in the normal output of the `hub`, `gateway` and `packages` containers. The collector that already reads your containers' logs takes it from there.

| | |
| --- | --- |
| Kubernetes or OpenShift | Nothing to set up in Statsforge. Your collector reads the containers' output. |
| One computer without containers | Set a folder, as below, and point your forwarder at its files |
| Development | They appear among the other lines of `pixi run dev`, as [plain text](logs.md) |

The same output also holds [ordinary log lines](logs.md), in the same format. To pick out the audit records, look for `scope.name` with the value `statsforge.audit`. Many companies send them to an index of their own, which fewer people can read and which keeps them longer.

```toml
[audit]
folder = "/var/log/statsforge"  # also writes hub.jsonl, data-gateway.jsonl and package-gateway.jsonl there
```

These files grow until something moves them, such as `logrotate`. Statsforge notices and starts a new one.

## What a record looks like

The fields follow [OpenTelemetry's log data model](https://opentelemetry.io/docs/specs/otel/logs/data-model/), which most logging systems understand. A record is a single line, and is spread out here:

```json
{
  "timestamp": "2026-12-31T14:11:02.481Z",
  "severity_text": "INFO",
  "severity_number": 9,
  "event_name": "statsforge.data.read",
  "body": "ana: data.read warehouse.alerts",
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "span_id": "00f067aa0ba902b7",
  "trace_flags": "01",
  "scope": { "name": "statsforge.audit", "version": "1" },
  "resource": {
    "service.namespace": "statsforge",
    "service.name": "data-gateway",
    "service.version": "0.1.0",
    "service.instance.id": "statsforge-7d9f-1-1798726262",
    "deployment.environment.name": "prod",
    "host.name": "statsforge-7d9f"
  },
  "attributes": {
    "user.name": "ana",
    "client.address": "10.20.4.17",
    "statsforge.actor.type": "person",
    "statsforge.result": "success",
    "statsforge.team": "retail-banking/fraud-analytics",
    "statsforge.target.type": "table",
    "statsforge.target.name": "warehouse.alerts",
    "statsforge.rows": 1204,
    "statsforge.record.id": "0193f2c4-8a51-4c3e-b0a7-5f1f6f0f9d21",
    "statsforge.record.sequence": 1042
  }
}
```

| Field | Meaning |
| --- | --- |
| `severity_text` | `INFO` for what worked, `WARN` for what was refused, and `ERROR` for what failed |
| `event_name` | One of the [events](#every-event), after `statsforge.` |
| `body` | The same in a few words, for people |
| `scope.version` | Goes up if a field ever changes its name or meaning. New ones can appear without that. |
| `deployment.environment.name` | `environment` under `[hub]`, such as `prod` |
| `user.name` | Who did it. `statsforge` is the platform itself. |
| `statsforge.actor.type` | `person`, `job`, `pipeline`, `scheduler`, `system`, or `unknown` if nobody signed in |
| `client.address` | Where the request came from. For a notebook or job, that is its pod. |
| `statsforge.result` | `success`, `refused` or `failed` |
| `statsforge.reason` | Why it was refused, failed or stopped |
| `statsforge.team`, `statsforge.session` | Which team it was for, and which session asked |
| `statsforge.target.type`, `statsforge.target.name` | What it was done to |
| `statsforge.record.id` | Different for each record, to notice one that arrived twice |
| `statsforge.record.sequence` | Counts up in each process. A gap means that [records were lost](#when-records-can-get-lost). |

A field without a value is left out.

## Traces

`trace_id` and `span_id` have the format of [W3C Trace Context](https://www.w3.org/TR/trace-context/), so your tools can join these records with other logs.

- **A job's run has one trace,** from its start to its end, with everything that it read and saved. Its code can't change that.
- **Other requests** go on with the trace in their `traceparent` header, for example from your ingress. Without one, each request gets its own.
- **A trace isn't proof.** Whoever sends a request can choose its trace. `user.name` is what the hub has checked.

Statsforge sends no timings to a tracing system.

## Every event

| Event | When | More attributes, after `statsforge.` |
| --- | --- | --- |
| `service.start` | A part of Statsforge started, with these settings | `settings` |
| `settings.change` | New settings came into use without a restart | `settings`, `changes`, `changed` |
| `settings.refuse` | A changed settings file wasn't used, and why | Nothing more |
| `sign-in` | Someone signed in, or was turned away | Nothing more |
| `sign-out` | Someone signed out | Nothing more |
| `session.start` | Someone started a session, or was turned away | `access` |
| `session.stop` | A session ended, and why if Statsforge stopped it | Nothing more |
| `request.refused` | Someone asked for something that they may not do | `status`, `claimed` |
| `data.read` | Rows of a table were read | `rows`, `rules`, `status` |
| `data.totals` | Totals of a table were read | `rows`, `rules`, `status` |
| `data.look` | Someone tried to look at a library or the columns of a table | `status` |
| `data.write` | A table was saved | `rows`, `mode`, `status` |
| `data.compare` | A repeated run compared a table, and saved nothing | `rows`, `mode`, `status` |
| `data.copy-delete` | An old copy of what a job read was deleted | Nothing more |
| `package.download` | A package was fetched | `source`, `kept_copy` |
| `package.publish` | A team published a package | `source` |
| `package.keep` | A copy of a package was kept for old runs | `source` |
| `package.copy-delete` | A kept copy of a package was deleted | `source` |
| `git.connect` | Someone connected their Git account | `account` |
| `git.disconnect` | Someone disconnected their Git account | Nothing more |
| `git.fetch` | Commits were fetched | `server`, `bytes` |
| `git.push` | Commits were pushed | `server`, `bytes` |
| `job.save` | A job was made or changed | `code` |
| `job.approve` | Someone approved a job that sees more than its author | Nothing more |
| `job.pause` | A job was paused | Nothing more |
| `job.resume` | A job was resumed | Nothing more |
| `job.delete` | A job was deleted | Nothing more |
| `job.ask` | Someone asked for a run now | `run` |
| `job.repeat` | Someone asked for an old run to be done again | `run`, `repeats` |
| `job.start` | A run started | `run`, `pack` |
| `job.end` | A run ended | `run`, `state` |
| `job.alert` | An alert was sent, or given up | `run`, `kind`, `channel` |
| `job.alert-test` | Someone sent a test alert | Nothing more |
| `catalog.describe` | Someone described tables or columns | `changed` |
| `program.add` | SAS programs were added to a team's list, or scanned again | `added`, `changed` |
| `program.change` | A SAS program got another owner, state or replacement | `state` |
| `program.check` | Results were compared with SAS | `check`, `cycle`, `matches`, `run`, `state` |
| `program.ask` | Someone asked to switch a program to its Python version | `state` |
| `program.approve` | Someone approved that switch | `state` |
| `program.refuse` | Someone didn't approve it | `state` |
| `program.back` | A program went back to its SAS version | `state` |
| `program.drop` | A SAS program isn't needed any more | `state` |
| `program.retire` | A SAS program was retired | `state` |
| `page.publish` | A page was published, or replaced | `version`, `fingerprint`, `run` |
| `page.share` | A page was opened to people outside the team, or closed again | `shared` |
| `page.view` | Someone opened a page | `version` |
| `page.take-down` | A page was taken down | Nothing more |
| `app.publish` | A live app was published, or a new version of it | `code` |
| `app.share` | An app was opened to people outside the team, or closed again | `shared` |
| `app.approve` | Someone allowed an app to see more than its author | Nothing more |
| `app.open` | Someone opened an app | Nothing more |
| `app.start` | An app started, for a reader or to stay on | `run`, `pack` |
| `app.end` | An app stopped. The reason says why | `run`, `state` |
| `app.take-down` | An app was taken down | Nothing more |
| `app.put-back` | An app from a release was put back, after someone took it down | Nothing more |
| `form.publish` | A form was published, or a new version of it | `code` |
| `form.share` | A form was opened to people outside the team, or closed again | `shared` |
| `form.approve` | Someone allowed a form to see more than its author | Nothing more |
| `form.open` | Someone opened a form | Nothing more |
| `form.ask` | Someone asked for its report, with these choices | `run`, `choices` |
| `form.start` | The report started | `run`, `pack` |
| `form.end` | The report ended | `run`, `state` |
| `form.view` | Someone opened their result | `run` |
| `form.download` | Someone downloaded a file from their result | `run`, `file` |
| `form.take-down` | A form was taken down | Nothing more |
| `form.put-back` | A form from a release was put back, after someone took it down | Nothing more |
| `release.send` | A pipeline sent a release | `commit` |
| `release.use` | A release came into use | `commit` |
| `release.approve` | Someone approved a release | `commit` |
| `release.reject` | Someone rejected a release | `commit` |
| `release.rollback` | An earlier release came back into use | `commit` |
| `sbom.make` | Someone made a list of packages | Nothing more |

- **`service.start`** has the SHA-256 of the settings file. If it differs from the last record, an administrator has changed the settings.
- **`settings.change`** comes from the hub and from each gateway. `changes` names up to 30 settings, and `changed` counts all of them. Your Git history has the values, and who changed them.
- **`request.refused`** is about the hub. The gateways use their own events, with the result `refused`. `claimed` is the client that a pipeline or scheduler said it is, before anyone checked.
- **`data.look`** is written only when it was refused or failed.
- **`data.read`** covers PostgreSQL and object storage. SAS files are read straight from the shared drive, so the drive's own audit has those.

## Search for something

With Splunk, for example:

| Question | Search |
| --- | --- |
| Who read this table? | `scope.name="statsforge.audit" event_name="statsforge.data.read" attributes.statsforge.target.name="warehouse.customers"` |
| What did one person do? | `scope.name="statsforge.audit" attributes.user.name="ana"` |
| What was refused? | `scope.name="statsforge.audit" severity_text="WARN"` |
| What did one run do? | Find its `trace_id` with `attributes.statsforge.run="527bc437a1044b8e"`, then search for that |

How your system writes nested names can differ. These searches haven't been tried in a real Splunk.

## What is never in a record

Rows and values of data, code, passwords, tokens and secrets. Each event has a fixed list of attributes, and anything else is left out. Long texts are cut after 500 characters.

They do hold names of people, tables, jobs and repositories, and network addresses. Treat them as personal data.

## When records can get lost

**If your logging system is down,** Statsforge keeps working. Your collector has to keep the lines and send them later.

**If a record can't be written,** for example because a disk is full, the work also goes on. The ordinary log says so once, and the sequence has a gap.

**If a server dies** before the collector has read its last lines, those are gone. The records of [how results were made](history.md) are kept in the database, so they aren't affected.

So check the sequence: for each `service.instance.id`, the numbers start at 1 and have no gaps. A new instance begins whenever a process starts.
