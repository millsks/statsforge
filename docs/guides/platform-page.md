# The page for administrators

**Platform**, at the top of every page, shows who is using Statsforge right now and how it is set up. Only administrators see the link.

## Who sees what

| Claim | Sees |
| --- | --- |
| `statsforge:platform:admin` | Everything |
| `statsforge:retail-banking:fraud-analytics:admin` | Only that team. The link is there too, and the page is called **Your teams**. |

The first one gives no access to any team's data, and no sessions. Someone who also works in a team needs that team's claim as well. In a team, `admin` has the same access to data as `member`.

To use your own names for the platform's claim, list them exactly as your identity provider sends them:

```toml
[oidc]
platform_admins = ["APP_SF_PLATFORM_ADMIN"]
```

This replaces `statsforge:platform:admin`. Statsforge doesn't start if one of these names also stands for a role in a team, because then a team could see all the others.

The hub asks your identity provider again [every five minutes](entitlements.md#when-access-is-checked-again) while someone uses it, so losing the claim takes effect that soon.

## What it shows

| Tab | Shows |
| --- | --- |
| Running now | Each session with its person, team, pack and last use. Each run of a job or a [form](forms.md) that is going or waiting. Each [live app](live-apps.md) that runs, and when somebody last used it. How many sessions each team has open, next to its limit. |
| Usage | What each organization and team [has used](#usage), over a day or up to 12 months |
| Pages | What teams have [published](published-pages.md), with their [live apps](live-apps.md) and [forms](forms.md), who can open it, and a button to take it down |
| Teams | Limits, libraries, package sources, Git, data rules, and how long records and copies are kept |
| Packs and packages | Which packs are turned on, with their versions. Where packages come from, and which teams may use each source. |
| Data rules | Which tables have hidden rows or columns, and who sees them anyway |

It shows no passwords, and none of a team's data.

## Usage

| Column | Meaning |
| --- | --- |
| People | How many different people had a session. Someone who works in two teams of an organization counts once in **Together**. |
| Session hours, Job hours, App and form hours | How long sessions, runs of jobs, [live apps](live-apps.md) and [forms](forms.md) took, added up |
| Most sessions | The most at the same time, next to the team's limit |
| Most memory | The most that one session or run used, next to the limit for each |
| Reserved | The memory set aside for sessions and runs (`mem_request`), times the hours they ran. Your cluster keeps it free for them whether they use it or not. |
| Runs | Runs of jobs that ended, and how many failed |
| Team folder, Database | Their size when last measured, about once a day. The database's includes indexes. |

**Download by day** has the same numbers for each team and day, as a CSV file for a spreadsheet or a report on costs.

- **Days are in UTC.**
- **The hub counts sessions once a minute,** so one that is open for less can be missing.
- **Memory and the folder's size come from sessions.** Someone who knows how could make theirs report something else, so don't use these two for billing. The rest comes from the hub and the database.
- **Object storage and SAS drives aren't measured,** and neither are people's home folders.
- **Names are kept to count people,** and the page and the file only show how many there were.

Numbers are kept for 400 days. To change that:

```toml
[hub]
usage_days = 90  # or 0 to keep them forever
```

## Stop a session or a run

Choose **Stop** next to it. It ends at once, and unsaved work is lost.

The [audit records](audit.md) have a `session.stop` or `job.end` with the administrator's name. The page never stops a session that began after you opened it, so an old page does no harm.

## Change the settings

The page changes nothing. Teams, limits, packs and sources stay in `statsforge.toml`, so each change can be reviewed in Git and carried from one environment to the next. Most changes there [need no restart](change-settings.md).

If the file has changed but isn't in use, the top of the page says why, such as a mistake in it.

The page also has the first characters of the SHA-256 of the settings that are in use. Compare them with your file to see whether your change has arrived:

```
sha256sum statsforge.toml
```
