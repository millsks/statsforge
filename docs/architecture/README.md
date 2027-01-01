# Architecture

Statsforge is a self-hosted, multi-tenant Python analytics platform that gives SAS users a place to move their work. It is built on JupyterHub and JupyterLab, installed entirely through Pixi, and designed to run in one Kubernetes namespace or on a Linux host.

This page describes the target design. Kubernetes and bare metal haven't been deployed yet; the [main README](../../README.md#known-limits) lists what works today. The [decision log](../decisions/README.md) tracks what is settled.

- [System overview](#system-overview)
- [Scope](#scope)
- [Tenancy and access](#tenancy-and-access)
- [Data](#data)
- [Packaging and software packs](#packaging-and-software-packs)
- [Deployment](#deployment)
- [Risks](#risks)
- [Milestones](#milestones)

## System overview

The hub is the control point. It reads the user's claims, checks the chosen team and starts a session with only that team's access.

```mermaid
flowchart TB
    browser["Browser"]
    idp["IdP<br/>PingFederate or another, over OIDC"]

    subgraph namespace["One Kubernetes namespace"]
        proxy["Proxy<br/>Routes each user to their own session"]
        hub["Hub<br/>Reads claims, checks the team, launches sessions"]
        subgraph sessions["Team sessions, isolated from each other"]
            a["Team A session<br/>JupyterLab and allowed packs"]
            b["Team B session<br/>JupyterLab and allowed packs"]
        end
        gateway["Data gateway<br/>Checks claims, holds the database roles"]
        packages["Package gateway<br/>Checks claims, holds the shared package account"]
    end

    files["SAS drives and team storage"]
    repositories["Package repositories"]
    db[("PostgreSQL 17<br/>App schema and team schemas")]

    browser --> proxy
    proxy --> hub
    proxy --> sessions
    hub -->|sign-in and rechecks| idp
    hub -->|starts and stops| sessions
    hub -->|app schema| db
    sessions -->|only their team's folders| files
    sessions -->|tables, never SQL| gateway
    gateway -->|who is asking?| hub
    sessions -->|conda and Python packages| packages
    packages -->|who is asking?| hub
    packages -->|fetches packages| repositories
    gateway -->|team schemas| db
```

| Part | Code | Job |
| --- | --- | --- |
| Hub | [`packages/hub`](../../packages/hub) | Sign-in, team membership, launch rules, scheduled jobs |
| Spawners | [`packages/spawners`](../../packages/spawners) | Start sessions locally or on Kubernetes |
| Data gateway | [`packages/gateway`](../../packages/gateway) | The only part that can sign in to the database for team data |
| Package gateway | [`packages/gateway`](../../packages/gateway) | Fetches packages for people's projects. The only part that can sign in to private sources with the shared account. |
| Libraries | [`packages/sas-compat`](../../packages/sas-compat) | `lib()`, SAS files and database tables in a session |
| Command line | [`packages/cli`](../../packages/cli) | Development hub, foundry and pack management |

## Scope

**First release**

- OIDC sign-in, with team selection at launch
- JupyterLab sessions with isolated team storage
- Reading SAS datasets, format catalogs and transport files
- A PostgreSQL connector and S3-compatible object storage
- Packs for data science, data engineering and visualization
- [SAS-style procedures](../guides/procedures.md), reports, a data viewer, and [forms that write Python](../guides/analyze.md)
- [Scheduled jobs](../guides/jobs.md)
- [Moving work to production](../guides/staging.md)
- [Git](../guides/git.md)

**Not planned**

- Running SAS programs or macros. Existing SAS code is converted to Python.
- Writing native `.sas7bdat` files

## Tenancy and access

The IdP decides who belongs to what. Statsforge stores only what each team gets. An organization is a line of business and contains one or more teams.

| Level | Controls |
| --- | --- |
| Platform | Pack catalog, IdP connection, total capacity |
| Organization | Allowed packs, overall limits, organization-wide storage |
| Team | Storage, libraries, session and resource limits |
| User | A private home folder and their own sessions |

### From claim to session

1. The user signs in, and the IdP returns entitlements such as `statsforge:retail-banking:fraud-analytics:member`. They share a common prefix, and anything without it is ignored.
2. The hub reads an organization, team and role from each one.
3. The user picks one of their teams. Each session belongs to exactly one team.
4. The hub starts a session with only that team's storage, libraries, packs and limits.

| Role | Team data |
| --- | --- |
| `viewer` | None. Only the [pages](../guides/published-pages.md) that the team shares. |
| `reader` | Read |
| `member`, `admin` | Read and change. An `admin` also sees and stops the team's sessions. |

Someone with several roles in a team gets the highest. No valid entitlement means no access. A separate one for the platform shows [every team's setup and sessions](../guides/platform-page.md), and gives no data. A team that appears in a claim but not in the settings waits for an administrator to add it. See [Entitlements](../guides/entitlements.md).

### Isolation inside one namespace

The hub enforces the boundary between sessions, and the data gateway enforces it for databases. Those two hold the most security-sensitive code in the project.

- **Network:** session pods carry a team label, and NetworkPolicies block traffic between sessions. Every connection is [encrypted](../guides/encryption.md). [Processes and ports](../guides/processes-and-ports.md) lists every connection.
- **Storage:** the hub mounts only volumes the selected team may see.
- **Credentials:** session pods get no Kubernetes API token and no database password.
- **Limits:** the hub enforces per-team session limits, because a namespace quota covers everyone together.
- **Per-user namespaces stay off.** KubeSpawner's option for this [needs ClusterRoles](https://jupyterhub-kubespawner.readthedocs.io/en/stable/spawner.html), which breaks the one-namespace rule.

Lines of business separated by a regulatory information barrier should each get their own installation.

### Removing access

The hub rechecks claims before every launch, and every five minutes by default for everyone with a running session, even an idle one. When a team is gone from the claims, its running sessions stop. So do sessions that can write when their user becomes a reader. If the IdP can't be reached, they keep running and the hub keeps trying, but nothing new starts. This depends on the IdP returning current groups from its userinfo endpoint, not a copy saved at sign-in.

### Scheduled jobs

Nobody is signed in when a [job](../guides/jobs.md) runs, so each team has an account of its own at the IdP. The hub signs in as that account, keeps only the entitlements for that team, and starts the run as one of the account's sessions. From there everything is as for a person: the same launch rules, the same checks in the data gateway, and the same recheck that stops it when access is gone.

- The account's client secret stays with the hub.
- Nobody can sign in with an account's name, and only the scheduler can start its sessions.
- A job can't create or change jobs.

### Releases

Each environment is an installation of its own, and Git is the only thing between them. A company's pipeline [sends a release](../guides/staging.md): every file of one commit, with a manifest of its jobs. It signs in as a client of the IdP that the team has named, as a company's scheduler does.

- The hub never fetches code from Git. In DEV, it only keeps people's own connections, for [Git in a session](#git-in-a-session).
- The hub checks a release completely before it changes a job, and then changes all of them in one transaction.
- Files are stored in the hub's schema. Each run gets those of its release, and sessions keep a copy that is only for reading.
- A job can bring a Pixi project with a lock file. The hub checks its sources when the release arrives. The run installs it through the package gateway, which also stands in for the public addresses in a lock file.
- Its author can't approve it. Neither can someone who sees less than the job account does.

### How results were made

The data gateway tells the hub about each [read and save](../guides/history.md), in order, with a fingerprint of the rows. The hub adds which run, release, lock file or pack was behind it, from its own records. A save waits for its record, for up to 15 seconds.

- A job's run is one maker, so its inputs are exact. By hand, each notebook or program is one.
- Sessions report SAS files and reports themselves, because the gateway doesn't see those. Such records are marked.
- A run can be repeated to compare it. The gateway keeps what it saves apart, so no table changes, and refuses everything while it can't tell whether a run is a repeated one.
- Copies of what jobs read are optional. They are reached only through a repeated run, under the data rules of today.
- Fingerprints are never shown, because someone could use one to guess a hidden value.

### Git in a session

Sessions reach [Git](../guides/git.md) through the package gateway, as they do packages. People connect an account once in the browser, usually through a GitHub App. The hub keeps the token encrypted, and renews it. For each request, the gateway checks the session, the team and the repository, and gets the person's token from the hub.

- Git's own settings in the session send the usual addresses to the gateway, so a copy of a repository works anywhere else too.
- Only the gateway can ask the hub for a token, and it keeps one for half a minute.
- A team's settings list the organizations and repositories that it may use, because a push can carry data out.

## Data

Every source appears as a named library, the idea SAS users know as LIBNAME:

```python
from statsforge_sas import lib

lib("fraud")["alerts"].head()  # SAS files on a shared drive
lib("warehouse")["alerts"].head()  # a PostgreSQL schema
```

| Source | Connection | Access |
| --- | --- | --- |
| SAS files | [pyreadstat](https://github.com/Roche/pyreadstat), for datasets, catalogs and transport files | Per team, read-only |
| PostgreSQL | The data gateway | Claims decide; readers read, members also save. [Data rules](../guides/data-rules.md) can hide rows and columns. |
| [Object storage](../guides/object-storage.md) | The data gateway, for Parquet in S3-compatible storage | Claims decide; readers read, members also save |

### SAS files

- **Source files are read-only.** SAS can't open `.sas7bdat` files written by pyreadstat. New work is saved to team storage or PostgreSQL.
- **Large files can be converted once** to Parquet in team storage. [Later reads use the copy](../guides/read-sas-files.md#make-large-files-fast), which is made again when the SAS file changes.
- **Encrypted files are unproven.** Encryption, unusual encodings and custom formats need testing on real files.

### One database, several schemas

| Schema | Holds |
| --- | --- |
| App | The hub's users, sessions and sign-in state. No team can be pointed at it. |
| Team | One team's tables. Each team has one or more. |
| Line of business (optional) | Tables shared between its teams, usually written by one of them |

Two database roles serve every team: one reads, one reads and writes. There are no per-team roles to manage.

```mermaid
sequenceDiagram
    participant S as Session
    participant G as Data gateway
    participant H as Hub
    participant D as PostgreSQL
    S->>G: Read or save a table, with the session's token
    G->>H: Whose session is this, and what are their claims now?
    H-->>G: User, team and role
    Note over G: Find the team's schema and check the role
    alt Read
        G->>D: Read role
    else Approved save
        G->>D: Read/write role
    end
    D-->>G: Rows
    G-->>S: Rows or a clear refusal
```

Sessions never hold a database password, because anyone who can run code in a session could read it and reach every team's data. For the same reason the gateway accepts columns, filters and rows, but not SQL.

DuckDB is an optional tool for SQL inside a session, on data the team was allowed to read. Redis isn't needed: the hub keeps its state in PostgreSQL and gives the proxy its routes. See [Database](../guides/database.md).

### File storage

- **New volumes** for homes and team folders come from a configurable StorageClass that supports ReadWriteMany. NetApp through Trident is one example, not a requirement.
- **Existing SAS drives** attach as static, read-only NFS volumes that a cluster administrator creates once per share.
- **Scratch space** uses local disk, because network storage can be slow for DuckDB.
- **Windows shares** need an NFS export of the same data or direct SMB access from the application.

> [!WARNING]
> If a storage team prefers a Trident import, use `--no-manage`. A default import [renames the volume](https://docs.netapp.com/us-en/trident/trident-use/vol-import.html), and deleting the claim can delete the data if the StorageClass policy is `delete`.

## Packaging and software packs

One repository and one Pixi lockfile define every environment. A software pack is a Pixi environment plus a small manifest, and administrators allow packs per organization. The **foundry** creates and builds packs. See [Packs](../guides/packs.md).

- **Adding packages:** people make their own Pixi [projects](../guides/projects.md) and run notebooks in them with `pixi-kernel`. Packs stay fixed. This works locally. A package gateway fetches from private [sources](../guides/package-sources.md), so sessions never hold the shared account's password. Blocking other sources needs network rules, which aren't built yet. [Issue 33](https://github.com/millsks/statsforge/issues/33) tracks it.
- **Python 3.15:** the application and each pack have separate environments, so each can upgrade on its own. CI tests 3.15 alongside 3.14, in real sessions too. [Which packs are ready](../guides/packs.md#move-a-pack-to-python-315).
- **Pixi preview features:** local packages install as editable path dependencies, which avoids the `pixi-build` preview feature. The repository pins its Pixi version.

## Deployment

Only the spawner and the service definitions differ between targets.

| Concern | Kubernetes or OpenShift | Bare metal (not built yet) |
| --- | --- | --- |
| Sessions | KubeSpawner | SystemdSpawner |
| Delivery | UBI 9 images built from the lockfile | `pixi install` from the same lockfile |
| Services | Plain manifests with Kustomize | systemd units |
| Isolation | Labels, NetworkPolicies, volumes | Linux users and cgroups (weaker) |
| Database | Managed PostgreSQL 17 | PostgreSQL 17 |

- **Permissions:** the installer needs rights in its own namespace only. Volumes for existing shared drives are the exception, because PersistentVolumes belong to the cluster.
- **OpenShift user IDs:** images must run under the arbitrary IDs OpenShift assigns, so file access depends on group permissions.
- **No Helm chart of our own:** companies often generate one in their pipeline. The manifests here are a working example of what it has to provide.

### One image, one Deployment

The application is one image and one Kubernetes Deployment. Its pod runs four containers from that image:

| Container | Holds |
| --- | --- |
| Proxy | The route token |
| Hub | IdP and app schema credentials, the secrets of teams' job accounts, and the Kubernetes token |
| Data gateway | The two database roles for team data |
| Package gateway | The passwords for shared package sources |

Separate containers let each part hold only its own secrets, and a gateway problem restarts that gateway without taking sign-in down. The Deployment has one replica, because JupyterHub supports a single hub. Upgrading it briefly interrupts access, while sessions keep running.

**Sessions are always separate pods.** The hub starts one for each session, so teams stay isolated and each session has its own limits. By default they start from the same image as the application, which holds an environment for each pack, so there is one image to build. Sessions get none of the application's settings or secrets. A pack can have its own image instead, if it is large or changes often.

Images use UBI 9 for the operating system only. Python and every package come from `pixi.lock`. CI starts each image with an unknown user ID and a read-only filesystem, as OpenShift would.

## Risks

| Risk | Effect | Response |
| --- | --- | --- |
| A flaw in the launch rules or data gateway | One team could reach another team's data. The shared database roles won't stop it. | Keep that code small, test it against hostile cases, get an outside review |
| Stale claims | Access outlives a role change | Recheck on a timer and at launch, and stop running sessions |
| SAS files that won't read | Teams can't migrate | Test real files before building features on top |
| Packages lag on Python 3.15 | One pack blocks the upgrade | Upgrade each environment separately |

## Milestones

1. **Runs locally.** One command sets up a Linux or Mac computer, and one starts everything, including PostgreSQL and a test IdP. *Done.*
2. **Team sessions are secure.** Two teams sign in through OIDC, and tests prove neither can reach the other's sessions or tables. *Done locally; not yet on Kubernetes.*
3. **SAS files open.** A session reads real datasets and catalogs from a read-only NFS share. *Reading works; NFS isn't tested.*
4. **Packs install.** A pack can be created, built and allowed per organization. *Done locally.*
5. **Both targets deploy.** A company's pipeline installs a release on OpenShift, and the command line helps with checks and upgrades. It also runs on one Linux host.
