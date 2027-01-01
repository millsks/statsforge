# Back up, and recover

Statsforge doesn't make backups. Your company's own tools do that, for the database and for storage. This page says what they have to cover, how to put it back, and what happens during an outage.

## What to back up

| What | Where | If it's lost |
| --- | --- | --- |
| Team tables | The team schemas in PostgreSQL | Gone |
| People's files | The claims called `home-<person>` | Gone |
| Team files, formats, report styles and [saved tasks](analyze.md#save-a-task-and-run-it-again) | The claims called `team-<organization>--<team>` | Gone |
| Team packages | The claim `statsforge-team-packages` | Gone. Projects that use them can't be installed again. |
| [Scheduled jobs](jobs.md) | The tables that start with `statsforge_job`, in the `statsforge` schema in PostgreSQL | Gone, with their code, schedules, approvals and logs. So are [releases](staging.md), but your pipeline can send them again. |
| [Descriptions of tables](catalog.md) | The table `statsforge_catalog`, in the same schema | Gone, unless you have saved them as a file |
| [SAS programs and their approvals](retire-sas-programs.md) | The tables that start with `statsforge_program`, in the same schema | Gone, with the evidence for each switch |
| [Published pages](published-pages.md) | The table `statsforge_pages`, in the same schema | Gone, until someone publishes them again |
| Results of [forms](forms.md) | The tables `statsforge_form_results` and `statsforge_form_files`, in the same schema | Gone. People run the report again. |
| [What each team used](platform-page.md#usage) | The tables that start with `statsforge_usage`, in the same schema | Gone. Counting starts again. |
| [How results were made](history.md) | The tables that start with `statsforge_history`, in the same schema | Gone. Nothing can bring them back. |
| [Copies of what jobs read](history.md#keep-copies-of-the-data) | The place in `data.copies`, if you set one | Gone. Old runs can only be repeated with the data of today. |
| [Packages of old runs](history.md#keep-the-packages) | The folder in `package_gateway.copies`, if you set one | They are fetched again, except those that their source has deleted. |
| The hub's other records | The same schema | People sign in again and connect their [Git accounts](git.md) again, and running sessions have to be stopped. Nothing else. |
| Settings, `pixi.toml`, `pixi.lock` and packs | Your platform folder, in Git | You'd have to write them again |
| The image | Your registry | Build it again from the platform folder |
| Secrets | Your vault | Make new ones. With new `crypt-keys` or a new `cookie-secret`, people sign in again. |

Files on SAS drives and in object storage aren't kept by Statsforge, so they need their own backups.

To list the claims:

```
kubectl get pvc -n <namespace>
```

The hub makes a new claim for each new person and team, so a backup has to include new claims by itself. Choose them by namespace, not by name.

### How often

You lose whatever changed after the last backup. So the time between backups is the most work that people can lose.

| What | Suggestion |
| --- | --- |
| Database | Continuous archiving, which most managed PostgreSQL services offer. It can go back to any minute. |
| Claims | Storage snapshots at least once a day, copied to another system |

**Nothing has to stop for a backup.** The parts don't depend on each other, so they don't have to be from the same moment. A file that is being saved at that second may be incomplete in the copy.

A snapshot on the same storage helps with a deleted file, but not if the storage is lost.

**The hub's copy from before an upgrade isn't a backup.** It's in the same database.

## Recover everything

This starts with an empty namespace, such as after losing a cluster.

1. **Put the Secrets back,** from your vault.
2. **Restore the database,** with the roles from the [database guide](database.md). With your own `pg_dump` file, use `pg_restore --clean --if-exists`.
3. **Restore the claims.** Each needs the name that it had before, because that is how Statsforge finds it. Keep the labels too.
4. **Deploy the application,** with the same image and settings. If your chart makes `statsforge-team-packages`, fill it before anyone uses it.
5. **Check it:** `python -m statsforge_hub.check hub --connect` finds wrong secrets and addresses. Then sign in, start a session, and open a file and a table.

**The application must not run while you restore the database.** If your chart starts it earlier, stop it with `kubectl scale deployment/statsforge --replicas=0`.

The hub notices that the sessions in its records are gone. People start new ones, and find their files.

If you restore an older database beside a running cluster, some sessions may be missing from it. Stop all of them:

```
kubectl delete pod -n <namespace> -l statsforge.dev/component=session
```

### On OpenShift

OpenShift gives each new project its own range of user and group IDs. Restored files can belong to the old group, and then sessions can't write to them. Before you restore, ask your cluster administrators to give the new project the old values of these annotations:

- `openshift.io/sa.scc.uid-range`
- `openshift.io/sa.scc.supplemental-groups`

Nobody has tried this with Statsforge yet. [Issue 7](https://github.com/millsks/statsforge/issues/7) covers file permissions on OpenShift.

### How long it takes

A test in a small cluster took under two minutes, with almost no data. In real use, copying the files and tables takes nearly all of the time. Ask your storage and database teams how fast they can restore, and time a rehearsal.

## Restore one thing

| Lost | What to do |
| --- | --- |
| One person's or team's files | Restore them from a snapshot into the same claim. Nothing has to stop. |
| A table | Restore it into the team's schema. Nothing has to stop. |
| Only the hub's records | Stop the application and all sessions. Make the empty `statsforge` schema again, as in the [database guide](database.md), restore the [job tables](jobs.md#what-postgresql-has-to-do) if you have jobs and the [history tables](history.md#for-administrators), and start. |

## Outages

There is one hub, because JupyterHub supports only one. While its pod is down, nobody can sign in or open a session. **Work that is already running goes on,** because each session has a pod of its own.

| What happens | What people notice | What to do |
| --- | --- | --- |
| You deploy or restart the application | JupyterLab can't be reached for less than a minute, then reconnects. Calculations go on, but reading team data or adding packages fails until then. | Choose a quiet time, and tell people. |
| Its pod crashes | The same | Nothing. Kubernetes starts a new one. |
| Its node fails | The same, for longer. Kubernetes waits five minutes before it gives up on a node, and some storage takes longer to let go of `statsforge-team-packages`. | If you're sure that the node is off, delete the pod with `--force`. Never do that while it may still run, because two hubs damage each other's records. |
| Anything stops jobs from starting on time | Jobs start late, [once for all the times they missed](jobs.md#when-something-is-late) | Nothing. If you restored an old backup, check each job first, because one that was due since then starts right away. |
| A node with sessions fails | Those sessions end, with whatever was only in memory | People start new ones. |
| PostgreSQL is down | No sign-in, new sessions or team tables. Open sessions keep working with files. | Nothing. It recovers by itself. The hub's own health check stays green, so watch the database separately. |
| The identity provider is down | No sign-in and no new sessions. Running ones go on. | Nothing |
| Shared storage is down | Sessions stop responding | Restart sessions that don't recover. |

**For maintenance on a node,** drain it as usual. If the application is on it, it moves in about a minute. Sessions on it end, so give people time to save.

## Rehearse it

A backup that nobody has restored may not work. Once or twice a year, restore into an empty namespace on a test cluster:

- Use a copy of the settings with another `public_url`.
- Time each step, and write the times down.
- Open one person's file, one team table and one project that uses a team package.
- Delete it all afterward. It holds real data.

## What is tested

CI saves files, a table, a format and a package in a small Kubernetes. It copies them, deletes the namespace, restores into a new one, and checks that they're all there. It also starts with the hub's records lost, removes the application's pod without warning, and cuts off the database for a while. Real storage snapshots, a managed database, a failed node and OpenShift haven't been tried.
