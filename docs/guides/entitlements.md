# Entitlements

Each user's claim lists their role in each team. By default an entry looks like `statsforge:retail-banking:fraud-analytics:reader`. Every entry starts with a common prefix, and entries without it are ignored. Change the prefix and pattern to match your IdP:

```toml
[oidc]
entitlements_claim = "entitlements"
entitlements_pattern = "APP_SF_{organization}_{team}_{role}"
```

If your names don't contain the team and role, list them instead:

```toml
[oidc.entitlement_names]
"CN=APP-FRAUD-RO,OU=Groups" = "retail-banking/fraud-analytics:reader"
"CN=APP-FRAUD-RW,OU=Groups" = "retail-banking/fraud-analytics:member"
```

Organization, team and role names must be lowercase for the pattern to match. List uppercase names individually.

Someone with both roles in a team gets the higher one. Anything that doesn't match gives no access.

| Role | In its team |
| --- | --- |
| `viewer` | Opens the [pages](published-pages.md) and [live apps](live-apps.md) that the team shares, runs its shared [forms](forms.md), and nothing else. This is for people outside the team. |
| `reader` | Reads data, and opens all of the team's pages |
| `member` | Reads and saves data, and creates jobs |
| `admin` | The same, and sees and stops the team's sessions on the [page for administrators](platform-page.md) |

Another entry, `statsforge:platform:admin`, is for the people who run Statsforge. It shows them [every team's setup and sessions](platform-page.md#who-sees-what), but no data.

To limit what someone sees within a team, such as one region's rows, add claims to [data rules](data-rules.md).

[Scheduled jobs](jobs.md) use the same entitlements, through an account for each team.

## What to ask your IdP team

- Send the claim in the userinfo response. Statsforge reads it there, not from the ID token.
- Return only the entitlements with the Statsforge prefix, to keep responses small.
- Look groups up fresh for each userinfo request. If the IdP returns a copy saved at sign-in, removing someone from a team won't take effect until they sign in again.
- Allow refresh tokens for the Statsforge client. The hub uses them to keep checking access after a sign-in's first token expires. Without them, it can't tell an expired sign-in from a disabled account.

## When access is checked again

The hub asks the IdP again before each launch, and every five minutes for everyone with a running session, even if the session is idle.

| The IdP's answer | What happens |
| --- | --- |
| Still on the team | Nothing |
| No longer on the team | That team's sessions stop |
| Now a reader, not a member | Sessions that can write to the team folder stop. The next one is read-only. |
| No answer, or an error | Sessions keep running and stay usable. New ones can't start. The hub tries again every 30 seconds. |
| The saved sign-in is refused | Sessions keep running for 24 hours, then stop. Signing in again starts the time over. |

Someone who goes from reader to member can save to the team's database at the next check. To write to the team folder, they need to start a new session.

Change the times in the settings file:

```toml
[hub]
recheck_access_seconds = 300
expired_sign_in_hours = 24
```

The 24 hours start again if the hub restarts.
