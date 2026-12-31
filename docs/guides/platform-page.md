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
| Running now | Each session with its person, team, pack and last use. Each run of a job that is going or waiting. How many sessions each team has open, next to its limit. |
| Teams | Limits, libraries, package sources, Git, data rules, and how long records and copies are kept |
| Packs and packages | Which packs are turned on, with their versions. Where packages come from, and which teams may use each source. |
| Data rules | Which tables have hidden rows or columns, and who sees them anyway |

It shows no passwords, and none of a team's data.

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
