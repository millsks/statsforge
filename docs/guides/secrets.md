# Secrets

Statsforge reads its passwords, tokens and keys from files. Each process has its own folder, with one file for each secret, and sees no others. Settings that aren't secret, such as database addresses, go in `statsforge.toml`.

Files are safer than environment variables here. A file can change while the process runs, and it doesn't show up in crash reports, debugging tools or the programs that a process starts.

## The files

| File | Read by | What it is |
| --- | --- | --- |
| `hub-database-password` | Hub | The password for the user in `hub.database_url` |
| `oidc-client-secret` | Hub | The client secret from your identity provider |
| `crypt-keys` | Hub | Keys that encrypt saved sign-in details. One on each line, newest first. |
| `cookie-secret` | Hub | Signs the cookies that keep people signed in |
| `proxy-token` | Hub | Lets the hub control the web proxy |
| `email-password` | Hub | The password for `email.username`, if your [mail server](jobs.md#set-up-email) wants one |
| `git-<name>-secret` | Hub | The client secret of the app for a [Git server](git.md), if you use one |
| `gateway-token` | Hub, Data gateway, Package gateway | Lets the gateways ask the hub who is calling |
| `database-read-password` | Data gateway | The password for the user in `data.database_read_url` |
| `database-write-password` | Data gateway | The password for the user in `data.database_write_url` |
| `object-storage-access-key` | Data gateway | The access key for `object_storage`, if you use it |
| `object-storage-secret-key` | Data gateway | The secret key that belongs to it |

Make the keys and tokens with `openssl rand -hex 32`. A line break at the end of a file is ignored.

These are separate:

- Shared passwords for package sources. See [Package sources](package-sources.md).
- The client secrets of teams' job accounts, which only the hub reads. See [Run jobs on a schedule](jobs.md#set-up-a-teams-job-account).
- The addresses and keys of alert channels, which only the hub reads. See [Teams, Slack and other services](jobs.md#teams-slack-and-other-services).
- The two authorities that sign certificates. See [Encrypt connections](encryption.md).

## Where to put them

| Where | Folder |
| --- | --- |
| Local development | `.dev/secrets/hub`, `gateway`, `packages`, `jobs` and `alerts`. `pixi run dev` makes them. |
| Kubernetes | Mounted from Secrets at `/etc/statsforge-secrets` in each container |
| Anywhere else | Set `STATSFORGE_SECRETS` to a folder that only that process's account can read |

On Kubernetes, the manifests expect these Secrets, with the file names above as their keys:

| Secret | Keys |
| --- | --- |
| `statsforge-hub` | `hub-database-password`, `oidc-client-secret`, `crypt-keys`, `cookie-secret`, and `email-password` and `git-<name>-secret` if you use them |
| `statsforge-data` | `database-read-password`, `database-write-password`, and the two `object-storage` keys if you use them |
| `statsforge-internal` | `proxy-token`, `gateway-token` |
| `statsforge-jobs`, if teams schedule jobs | `<organization>--<team>` for each of them |
| `statsforge-alerts`, if you use alert channels | The name of each channel |
| `statsforge-certificates` | Four files that [one command makes](encryption.md#set-it-up) |

```
openssl rand -hex 32 > proxy-token
openssl rand -hex 32 > gateway-token
kubectl create secret generic statsforge-internal --from-file=proxy-token --from-file=gateway-token
rm proxy-token gateway-token
```

If your company keeps secrets in a vault, let its operator create these Secrets. Nothing in Statsforge has to change.

## Change a secret

Kubernetes can take a minute or two to update the files after a Secret changes.

| Secret | Restart? | What to do |
| --- | --- | --- |
| Database passwords | No | Change it in the database and the file at about the same time. Open connections keep working. New ones fail until both match, so alternating between two database users avoids any gap. If the database also closes the hub's open connection, one request can fail before the hub reconnects. |
| Object storage keys | No | Make a second key, change both files, then delete the old one. |
| `oidc-client-secret` | No | Add the new one at your identity provider, change the file, then remove the old one. The hub reads it for every sign-in. |
| `email-password` | No | Change it at the mail server and in the file. Emails wait until both match. |
| `git-<name>-secret` | No | Generate a second one at GitHub, change the file, then delete the old one. |
| An alert channel's secret | No | Alerts wait, for a day at most, until the new one works. |
| A team's job secret | No | The same. The hub reads it before every run. |
| `crypt-keys` | Yes | Put the new key on the first line and keep the old one below it, then restart. Remove the old key after a week or so. Anyone whose details still use it signs in again, and connects their [Git account](git.md) again. |
| `cookie-secret` | Yes | Change the file and restart. Everyone signs in again. |
| `proxy-token`, `gateway-token` | Yes | Change the Secret, then restart right away. |

On Kubernetes, all of these containers are in one pod. Restart them together, so they agree on the shared tokens:

```
kubectl rollout restart deployment/statsforge
```

Running sessions keep going, but people can't sign in or reach team data until the pod is back.

## Still in the environment

| Secret | Why |
| --- | --- |
| The proxy's copy of `proxy-token`, in `CONFIGPROXY_AUTH_TOKEN` | The proxy is a separate program that can't read it from a file |
| Each session's own token, in `JUPYTERHUB_API_TOKEN` | JupyterHub starts sessions this way. It works only for that person's session, and ends with it. |
| Each session's certificate and key, in `STATSFORGE_SESSION_CERTIFICATE` on its pod | The hub passes it like the token, so it needs no right to create Secrets. The session moves it to files before JupyterLab starts. |
| A team's optional `team-<organization>--<team>` Secret | The team's own code reads these by name. Everyone who can start a session for the team can see them. |

A test checks that no other process has a secret in its environment.

## If something goes wrong

The process stops and names the file it expected, without showing the secret. If you still set one of the old variables, such as `STATSFORGE_DB_URL`, the message says what replaced it.
