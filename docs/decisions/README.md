# Decision log

Statuses: **decided**, **proposed** (recommended, not confirmed) and **open** (needs an answer). The reasoning is in the [architecture](../architecture/README.md).

## Decided

| Area | Decision |
| --- | --- |
| Name | Statsforge, with the pack builder called the foundry |
| License | Apache 2.0. It is compatible with the components and has a clear patent grant. |
| Foundation | Its own project on JupyterHub and JupyterLab, without Nebari or Helm |
| Packaging | Everything installed through Pixi, in one monorepo |
| Adding packages | Anyone can add packages in their own Pixi projects, using `pixi-kernel`, from channels and mirrors an administrator approves. Packs stay fixed. Built for local use; [issue 33](https://github.com/millsks/statsforge/issues/33) tracks the rest. |
| Private packages | A package gateway signs in with a shared read-only account. Sources can be limited to teams by IdP claims, or use each person's own token. |
| Team packages | Teams publish versions of their own code as conda packages, through the package gateway. They are kept in a folder by default, so it works without any other service or account. Object storage comes next, then an outside server such as Artifactory or prefix.dev. A published version never changes. |
| Secrets | Read from files instead of environment variables, with one folder for each process. Database addresses stay in the settings file, without passwords. The proxy's token is the exception. See [Secrets](../guides/secrets.md). |
| Python | 3.14, with a path to 3.15 |
| Footprint | One namespace for the whole application |
| Images | UBI 9, with Python and packages from the Pixi lockfile. The hub, proxy, both gateways and sessions share one image by default. A pack can have its own. The project doesn't publish images. |
| Delivery | Packages on conda-forge, installed with Pixi. Companies build their own image and generate their own Helm chart, so neither comes from this project. |
| Upgrades | Companies' own pipelines install and upgrade. Statsforge supplies commands that work with any chart: update a platform folder, check settings and secrets, and put the hub's database back. The hub copies its tables before JupyterHub upgrades them, because JupyterHub makes no backup on PostgreSQL and an earlier version can't use the new tables. An installer of our own could come later. See [Upgrade, and go back](../guides/upgrade.md). |
| Backups | Companies' own tools back up the database and storage. Statsforge says what they have to cover, and CI tests a restore into an empty namespace. The hub's own records aren't precious, apart from scheduled jobs: without them, people sign in again. See [Back up, and recover](../guides/backup.md). |
| Outgoing connections | On Kubernetes, sessions reach only the application and DNS. Administrators allow more with their own network rules, for one team or for all. The application isn't limited by default, because its addresses differ in every company and it runs only our code. There is an optional rule for it. See [Network rules](../guides/network-rules.md). |
| Encryption | Statsforge makes its own certificates, from two authorities that a company makes once. JupyterHub's own encryption covers the proxy, hub and sessions, and the gateways use the same certificates. It needs only files, so it works on Kubernetes, OpenShift and bare metal. OpenShift's service certificates can't tell sessions apart, and a service mesh depends on the cluster. A company can use its own certificate on the web port. See [Encrypt connections](../guides/encryption.md). |
| Access | OIDC through PingFederate or another IdP. Organization, team and role come from claims that share a common prefix. |
| Sessions | Each session belongs to exactly one team |
| Scheduled jobs | The hub has a scheduler of its own, and PostgreSQL only stores the schedules and the runs, so it needs no extension. Each run gets a container of its own, like a session. A company's scheduler, such as Autosys, can come later through the same path. See [Run jobs on a schedule](../guides/jobs.md). |
| How jobs prove access | Each team has a client of its own at the IdP, using the client credentials grant, linked to a service account whose groups become claims. So jobs get access the way people do, and the usual group process gives it and takes it away. The hub checks the token's signature and rechecks the claims while a job runs. Saved sign-ins of people were ruled out, because a job would stop when its author leaves and could reach more than the team. Access from the settings file alone was ruled out, because removing it wouldn't go through the IdP. |
| Job chains | A job names the jobs it follows. It starts when all of them have succeeded since its last start and nothing earlier is going or has failed, so it never mixes results of different days. A person who tries one job doesn't start the rest. Waiting for a file or table happens inside a job, because the hub can't read team folders or data, and shouldn't. |
| Company schedulers | They sign in as a client of the IdP, like jobs do, and a team has to name that client too. So a token made for another application doesn't work, and there are no keys of our own to hand out and forget. A web API does the work. The `statsforge job run` command uses it, waits, and gives an exit code. |
| Alerts about jobs | From the hub, by email, in Teams or Slack, or through a call to any service. Administrators name the channels, because their addresses are secrets and decide where information can go. Alerts wait in the database until they are delivered, each way of delivering has its own copy, and a job that keeps failing sends one a day. They go only to approved domains and never hold what a job wrote, because that could carry hidden data out. |
| Who controls jobs | Members and admins create jobs, readers don't. Anyone in the team can stop a run. A job that can see more than its author needs approval from someone else who can see as much. Jobs belong to the team, so nothing changes when the author leaves or changes teams. |
| Environments | DEV, SIT, UAT and PROD are separate installations, each with its own database, clients and settings. They run the same image. See [Move work from development to production](../guides/staging.md). |
| Releases | The company's pipeline pushes a commit to Statsforge. Having Statsforge fetch from Git was ruled out, because it would need access to every team's code and a way through to the Git server. A release is applied whole or not at all, can wait for approval, and can be rolled back. |
| Packages in a release | A job runs with its pack, or with a lock file from its release. Each run installs that anew. Keeping installed packages in the team's folder was ruled out, because people there could change what production runs. |
| Released files | People see them in a folder that is only for reading, and each release replaces it completely. Adding to it was ruled out, because a file that was deleted in Git would stay and could still be used. |
| Git in sessions | People connect an account through a GitHub App, and the package gateway adds their token to each request, so no session holds one. Personal tokens, kept in the same place, are for other servers. Opening the network to the Git server was ruled out, because any code in a session could then read a person's token. A separate process was ruled out too, because the package gateway already does the same for packages, and a company's chart doesn't have to change. See [Use Git in JupyterLab](../guides/git.md). |
| Logs | Plain text on a developer's computer, and one line of JSON for each message everywhere else, with OpenTelemetry's fields. It is a setting. See [logs](../guides/logs.md). |
| Changing settings | The hub and both gateways notice a changed file by themselves. They use all of it or none of it, so they never work with a mix of two files. A mistake changes nothing. What only a start can use still needs one, and new settings count as that until someone decides otherwise. A button for reloading was ruled out, because it would have to reach three processes, and forgetting it would go unseen. See [change settings](../guides/change-settings.md). |
| Usage | The hub counts it by team and day, in its own database, so it works without a metrics system and in every environment. Memory is measured inside sessions, because the hub may not ask the cluster for metrics. It shows teams, and only how many people, not who. |
| Administrators | A page shows them who is running what and how teams are set up, and they can stop sessions and runs there. Settings stay in a file, because a company can review each change in Git and carry it from one environment to the next. Changing them on the page was ruled out, because the file and the page could then disagree. A claim of its own says who runs the platform. It isn't JupyterHub's own admin right, which would let them open other people's sessions. |
| Audit records | One line of JSON for each event in the normal output, with OpenTelemetry's fields. The company's own collector sends them on. Statsforge connects to no logging system, so it needs no address or password for one, and keeps working while it is down. Refusing work when records can't be delivered was ruled out. Numbers show what was lost. See [audit records](../guides/audit.md). |
| Vulnerable packages | The company's package repository blocks them, because it covers every install. Statsforge says which packages each run had, and looks up what is known today. A release with a known exploited vulnerability gives a warning, and each environment can refuse it instead. pixi-sbom does the work, in the hub, so packs don't need it. See [packages and vulnerabilities](../guides/sboms.md). |
| How results were made | The gateway and the hub record it, because people could change what a session says about itself. Sessions add only what nobody else can see, and that is marked. By default the data is only fingerprinted. Teams with stricter rules can keep copies of what their jobs read, as a setting. Old runs can be repeated, but only to compare. Writing to separate tables was ruled out, because data rules go by a table's name and wouldn't cover them. Packages are kept only if asked, and only a repeated run gets one that is gone, because it may have been withdrawn for being unsafe. Images stay in the company's registry. Our own tables hold the records, and OpenLineage could be a way to export them. See [how a result was made](../guides/history.md). |
| Data sources | SAS files on shared drives, databases, warehouses and object storage |
| Object storage | S3-compatible, with NetApp StorageGRID first. The data gateway holds one key and gives each library its own folder, so sessions never hold one. |
| Limits inside a team | The data gateway hides rows and columns of database tables, based on claims, without extra database roles. SAS files that need such limits are loaded into PostgreSQL first, because sessions read files directly and nothing can filter them on the way. See [Limit rows and columns](../guides/data-rules.md). |
| Reports | Described once, then saved as Excel, HTML, PDF, Word or PowerPoint. Excel comes first, because people use it most. |
| PowerPoint | One table on each slide. A long table continues on the next slides, and a table that would need too many slides stops with a message. Teams can save their own PowerPoint template with their report style. Charts are supported too. |
| Charts in reports | Described once, like tables. In Excel and PowerPoint they are the program's own charts, so people can edit them. HTML, PDF and Word get a picture with a text description. |
| Procedures | MEANS, FREQ, UNIVARIATE, REG and LOGISTIC come first, because the example programs use them. SAS users haven't confirmed that choice yet. They follow SAS's rules and names, and tests compare them with published results from SAS and NIST. They need only SciPy, so they work in every pack. See [SAS-style procedures](../guides/procedures.md). |
| Shared drives | Access is granted per team. SAS drives are mounted read-only, and results are saved to team storage or PostgreSQL. This protects the original data, and Python can't write `.sas7bdat` files that SAS can open. |
| SAS programs | Python equivalents only. Existing SAS code is converted, not executed. |
| Database | One PostgreSQL 17 database, with an app schema and one or more schemas per team. DuckDB is an optional tool in packs. No Redis. |
| Database access | One read role and one read/write role, held by a data gateway. Claims decide what each team reaches. |

## Proposed

| Area | Proposal | Why |
| --- | --- | --- |
| Windows developers | WSL 2 for the whole app, and a native environment for everything except the hub | JupyterHub doesn't run on Windows, and WSL matches production |

## Open

- Are the SAS drives on storage that can be exported over NFS?
- How will file permissions map to OpenShift's arbitrary user IDs?
