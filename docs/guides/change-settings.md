# Change settings while people work

Most changes to `statsforge.toml` come into use within seconds and without a restart. Sessions and jobs go on running.

## What happens

The hub and both gateways look at the file, and at the packs' `pack.toml` files, every five seconds. When something has changed, each of them:

1. **Waits until the file stays the same** for one more look, in case someone is still saving it.
2. **Checks the whole file,** like at the start.
3. **Uses all of it, or none of it.** With a mistake anywhere, the earlier settings stay in use.

A `settings.change` or `settings.refuse` in the [audit records](audit.md) says what changed, or what was wrong. It names the settings, and Git has their values.

If a change isn't in use, the [page for administrators](platform-page.md) says why at the top. Correct a mistake soon: nothing breaks while Statsforge runs, but it can't start with a wrong file.

## What comes into use when

| Change | In use |
| --- | --- |
| New team or organization | At once. People need the claim too. |
| Session limit, `max_hours`, `matching_cycles`, packs of an organization | At once |
| Memory, CPUs, `idle_hours`, a new library | For sessions that start afterward |
| Data rules, and database or object storage libraries that are removed or no longer allow saving | At the next read or save, in running sessions too |
| SAS drives that are removed | When the session ends, because they are attached at its start |
| Package sources, Git servers and what teams may use of them | At once. For a source or server that is new to a team, people start a new session. |
| Job accounts and their limits, alert channels, email | At once |
| Words for how sensitive data is | At once |
| Names of entitlements, administrators of the platform | At once. Everyone's claims are looked at again soon. |
| A team that is removed | Its sessions and runs stop within a minute, and unsaved work is lost. Its files stay. |

> [!WARNING]
> Check a change before it reaches the file, because removing a team by mistake stops people's work. `statsforge check` finds mistakes, and a review in Git finds what only people can see.

## What needs a restart

Addresses and ports, the databases' addresses, sign-in, certificates, logs, folders for copies, and anything else that isn't in the table above.

**A file that changes one of these waits as a whole.** So a new limit in the same file isn't in use either until you restart. If the limit can't wait, make it a change of its own first.

## On Kubernetes

Change the ConfigMap in place. Kubernetes can take a minute or two to bring it into the running containers.

For that, your chart must not restart the pod by itself:

- **Keep the ConfigMap's name the same.** Kustomize adds a new ending for each change, unless `disableNameSuffixHash` is on.
- **Leave out the checksum** of the ConfigMap in the pod's annotations.
- **Mount the whole ConfigMap** as a folder. Files mounted with `subPath` never change.

With a checksum or a new name, each change restarts the pod instead. That works too, and also covers settings that need it. Sessions go on, and Statsforge can't be reached for less than a minute.
