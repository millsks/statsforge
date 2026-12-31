# When sessions stop

A session holds memory from start to stop, so Statsforge stops the ones that nobody uses. Files are kept. Whatever was only in memory is lost, such as tables that were loaded but not saved.

| A session stops when | Setting | Default |
| --- | --- | --- |
| Nobody has used it for a while | `idle_hours` | 4 |
| It has run for the longest time allowed | `max_hours` | No limit |
| Its owner leaves the team, or may no longer write | `hub.recheck_access_seconds` | Checked every 5 minutes |
| Its owner stops it, under **File > Hub Control Panel** | | |

Signing out doesn't stop a session. A long calculation can carry on without a browser. For work that should run without you, or again and again, [make a job](jobs.md).

## Set the times

Both settings are in hours, and 0 means no limit. Put them under `[hub]` for everyone, under an organization, or under a team. The closest one wins.

```toml
[hub]
idle_hours = 4

[organizations.retail-banking]
idle_hours = 8

[organizations.retail-banking.teams.fraud-analytics]
max_hours = 72
```

A change [needs no restart](change-settings.md). A new `idle_hours` applies to sessions that start afterward, and a new `max_hours` to those that are already running too.

## What counts as use

- Code that is running in a notebook, however long it takes
- A program that is running in a terminal
- Typing, clicking or scrolling in JupyterLab
- Saving a file

A browser tab that was left open doesn't count. Neither does a terminal that waits for a command.

A job that was started in the background, for example with `nohup` or `subprocess.Popen`, only counts while a notebook cell or a terminal waits for it.

## The warning

JupyterLab shows a warning 10 minutes before the end and saves open files. For an unused session, **Keep it running** or any key or click starts the time again. The longest time can't be extended, so save results before it ends.

The warning needs an open tab. Without one, nothing new could have been typed, so nothing is lost beyond what was in memory.
