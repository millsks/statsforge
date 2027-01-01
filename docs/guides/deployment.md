# What a deployment has to provide

For people who write or generate their own Helm chart or manifests. It lists everything that Statsforge expects from Kubernetes or OpenShift. [`deploy/k8s`](../../deploy/k8s) is a complete example, and a test keeps this page in step with it.

CI installs that example into a small Kubernetes and checks it. It hasn't run on OpenShift yet, so expect to adjust something there. To see it work first, [try it on a test cluster](test-cluster.md).

## At a glance

| Object | How many | Made by |
| --- | --- | --- |
| Deployment, with four containers from [one image](install.md#build-an-image) | 1, with 1 replica | You |
| Service | 2. One gives sessions their names. | You |
| Route or Ingress, with TLS | 1 | You |
| ConfigMap with `statsforge.toml` | 1 | You |
| Secrets | 4, plus 1 each for shared package sources, teams' job accounts, alert channels and your own web certificate, if you use them | You, or your vault |
| ServiceAccount, Role and RoleBinding | 1 of each | You |
| NetworkPolicy | 2 | You |
| Claim for each SAS drive | 1 each | You |
| Session pods, and a claim for each person's home and each team's folder | As needed | The hub, while it runs |

PostgreSQL 17 and your identity provider are outside the chart.

**Keep one replica, and turn the autoscaler off.** JupyterHub supports only one running hub. Use the `Recreate` strategy, so an upgrade never runs two. Sessions keep running during an upgrade, but people can't reach them until the new pod is ready. [Upgrade, and go back](upgrade.md) has two Jobs that your pipeline can run around it. The number of sessions grows by the hub starting more pods, not by adding replicas.

## Containers

All four use the same image. They are separate so that each one holds only its own [secrets](secrets.md).

| Container | Command | Port | Health check |
| --- | --- | --- | --- |
| `proxy` | See below | 8000 | Ready when the port accepts connections |
| `hub` | `python -m statsforge_hub` | 8081 | Ready when the port accepts connections |
| `gateway` | `python -m statsforge_gateway.server` | 8082 | Live while `/health` answers |
| `packages` | `python -m statsforge_gateway.packages` | 8083 | Live while `/health` answers |

The gateways have no readiness check, so a problem in one of them doesn't stop people from signing in.

The proxy's command:

```
python -m statsforge_hub.logs proxy configurable-http-proxy --ip=0.0.0.0 --port=8000 --api-ip=127.0.0.1 --api-port=8001 --default-target=https://127.0.0.1:8081 --error-target=https://127.0.0.1:8081/hub/error --ssl-key=/etc/statsforge-certificates/web.key --ssl-cert=/etc/statsforge-certificates/web.crt --api-ssl-key=/etc/statsforge-certificates/tls.key --api-ssl-cert=/etc/statsforge-certificates/tls.crt --api-ssl-ca=/etc/statsforge-certificates/application-ca.crt --api-ssl-request-cert --api-ssl-reject-unauthorized --client-ssl-key=/etc/statsforge-certificates/tls.key --client-ssl-cert=/etc/statsforge-certificates/tls.crt --client-ssl-ca=/etc/statsforge-certificates/all-ca.crt --client-ssl-request-cert --client-ssl-reject-unauthorized
```

The first four words turn the proxy's text into the [same format](logs.md) as all other logs. Without them it works too, and writes plain text.

**One more container runs first,** and stops when it's done. It gives each of the others its own [certificate](encryption.md):

```
python -m statsforge_hub.certificates issue /etc/authorities /certificates --web=/etc/web
```

It mounts the Secret `statsforge-certificates` at `/etc/authorities`, the optional Secret `statsforge-web` at `/etc/web`, the settings, and an empty folder in memory at `/certificates`. It needs `STATSFORGE_SETTINGS`, and `STATSFORGE_NAMESPACE` with the namespace's name. The folder it fills has one subfolder for each of the others: `proxy`, `hub`, `gateway` and `packages`. Mount only its own in each, with `subPath`.

Health checks for the gateways use HTTPS. The hub answers only callers with a certificate, so its check just connects.

Keep the name of the `hub` container. The hub uses it to find the image that sessions should run from. With another name, set `kubernetes.image` in the settings.

### Environment variables

| Variable | Containers | Value |
| --- | --- | --- |
| `STATSFORGE_SETTINGS` | proxy, hub, gateway, packages | `/etc/statsforge/statsforge.toml` |
| `STATSFORGE_RUN_DIR` | hub | A folder it can write to, `/run/statsforge` |
| `STATSFORGE_CERTIFICATES` | hub, gateway, packages | `/etc/statsforge-certificates` |
| `STATSFORGE_HUB_API_URL` | gateway, packages | `https://127.0.0.1:8081/hub/api` |
| `STATSFORGE_JOB_SECRETS` | hub | `/etc/statsforge-jobs` |
| `STATSFORGE_ALERT_SECRETS` | hub | `/etc/statsforge-alerts` |
| `STATSFORGE_SOURCE_SECRETS` | packages | `/etc/statsforge-sources` |
| `CONFIGPROXY_AUTH_TOKEN` | proxy | From the Secret `statsforge-internal`, key `proxy-token` |

### Volumes

| Mounted at | Containers | Holds |
| --- | --- | --- |
| `/etc/statsforge` | proxy, hub, gateway, packages | The ConfigMap with `statsforge.toml` |
| `/etc/statsforge-secrets` | hub, gateway, packages | Only that container's [secret files](secrets.md) |
| `/etc/statsforge-certificates` | proxy, hub, gateway, packages | Only that container's [certificate and key](encryption.md) |
| `/etc/statsforge-jobs` | hub | The client secrets of teams' [job accounts](jobs.md#set-up-a-teams-job-account), if you have any |
| `/etc/statsforge-alerts` | hub | A secret for each [alert channel](jobs.md#teams-slack-and-other-services), if you have any |
| `/etc/statsforge-sources` | packages | Passwords for [shared package sources](package-sources.md), if you have any |
| `/run/statsforge` | hub | An empty folder |
| `/tmp` | proxy, hub, gateway, packages | An empty folder. The gateway needs the most room, for large tables. |
| `/var/lib/statsforge/team-packages` | packages | What teams publish as [team packages](team-packages.md) |
| `/var/run/secrets/kubernetes.io/serviceaccount` | hub | The service account token. Turn off automatic mounting for the pod, so no other container gets it. |

If a team has to [keep copies of what its jobs read](history.md#keep-copies-of-the-data) and you have no object storage, the `gateway` container also needs a claim for the folder in `data.copies`. To [keep the packages of old runs](history.md#keep-the-packages), the `packages` container needs one for the folder in `package_gateway.copies`.

Sessions of teams with a [pipeline](staging.md) also get an empty folder at `/work/releases`, which holds a copy of what was released. The hub adds it, so your chart doesn't have to.

### Security settings

Each container runs with a read-only filesystem, no added privileges and no capabilities, as any user ID in group 0. That fits OpenShift's `restricted-v2` policy.

## Service and addresses

| Service port | Name | Used by |
| --- | --- | --- |
| 80 | `web` | Your Route or Ingress |
| 8081 | `hub` | Sessions |
| 8082 | `data` | Sessions |
| 8083 | `packages` | Sessions |

Only `web` should be reachable from outside. It speaks HTTPS, so whatever is in front of it has to end TLS, [encrypt again](encryption.md#the-route-or-ingress) and allow WebSockets.

The second Service, `statsforge-sessions`, has `clusterIP: None` and selects the pods labeled `statsforge.dev/component: session`. It only gives them names, for their certificates to hold.

The settings expect the first Service to be called `statsforge`. If your chart names it differently, change these to match:

| Setting | Example |
| --- | --- |
| `hub.public_url` | `https://statsforge.example.com`, the address people use |
| `kubernetes.hub_url` | `https://my-release-statsforge:8081` |
| `data.url` | `https://my-release-statsforge:8082` |
| `package_gateway.url` | `https://my-release-statsforge:8083` |
| `kubernetes.sessions_service` | `my-release-statsforge-sessions` |

Most changes to `statsforge.toml` [need no restart](change-settings.md#on-kubernetes), if your chart changes the ConfigMap in place. To restart the pod for each change instead, put a checksum of the ConfigMap in the pod's annotations.

## Permissions

The hub starts each session as its own pod, so its service account needs this Role in its own namespace, and nothing else:

| Resources | Actions |
| --- | --- |
| `pods` | get, list, watch, create, delete |
| `persistentvolumeclaims` | get, create |
| `events` | get, list, watch |

A new service account has no rights until a RoleBinding gives it some. To see whether your pipeline may add one, run this as the pipeline's account:

```
oc auth can-i create rolebindings -n <namespace>
```

If the answer is no, someone with the `admin` role in the namespace can add the Role and RoleBinding once. Your chart then only needs to name the service account.

After installing, check that it worked:

```
oc auth can-i create pods -n <namespace> --as=system:serviceaccount:<namespace>:statsforge-hub
```

## Storage

| Claim | Access | Made by |
| --- | --- | --- |
| `home-<person>` | ReadWriteMany | The hub, with `kubernetes.home_storage_class` and `home_size` |
| `team-<organization>--<team>` | ReadWriteMany | The hub, when the team's first session starts |
| The `claim` named by each SAS library | ReadOnlyMany | You |
| `statsforge-team-packages` | ReadWriteOnce | You, with the cluster's default class unless you name one. Only the package gateway uses it, for [team packages](team-packages.md). |

These settings decide what the hub asks for:

| Setting | Default |
| --- | --- |
| `kubernetes.home_storage_class` | The cluster's default class |
| `kubernetes.home_size` | `10Gi` for each person |
| `kubernetes.scratch_size` | `20Gi` on the node's own disk for each session, for [large tables](large-tables.md). It is deleted with the session. |
| `kubernetes.team_storage_class` | The same class as home folders |
| `kubernetes.team_size` | `50Gi` for each team |
| `storage_size`, for one team | `kubernetes.team_size` |

The class has to support ReadWriteMany, because several sessions use a folder at once. Many clusters' default class doesn't.

- **To make a team's claim yourself,** for example on a drive that already exists, create it with the name above before the team's first session. The hub uses a claim that is already there and changes nothing about it.
- **To make a folder bigger,** change the claim itself, if its class allows that. The settings only matter when a claim is made.
- **Removing a team or a person keeps their files.** The hub has no right to delete claims, so an administrator does that when the files are no longer needed. A team that gets a new name also gets a new, empty folder.
- **Deleting the namespace deletes the claims.** Whether the files go too depends on the class's reclaim policy, so choose one with `Retain` if you can.
- **Back them up.** [Back up, and recover](backup.md) lists what to include.

## Network rules

| To | Ports | From |
| --- | --- | --- |
| Pods labeled `statsforge.dev/component: app` | 8000 | Anywhere |
| Pods labeled `statsforge.dev/component: app` | 8081, 8082, 8083 | The application and sessions |
| Pods labeled `statsforge.dev/component: session` | 8888 | The application |

Sessions may connect only to:

| To | Ports |
| --- | --- |
| Pods labeled `statsforge.dev/component: app` | 8081, 8082, 8083 |
| The cluster's DNS, in `kube-system` or `openshift-dns` | 53 and 5353, UDP and TCP |

The hub labels session pods itself. Put the `app` label on the Deployment's pod. **Without these rules, one session can connect to another, and send data anywhere.** [Control where Statsforge can connect](network-rules.md) explains how to allow more. [Processes and ports](processes-and-ports.md) lists firewall rules to request.

## Size the namespace

| Part | CPU requested | Memory requested | Memory limit |
| --- | --- | --- | --- |
| `proxy` | 100m | 128Mi | 512Mi |
| `hub` | 200m | 512Mi | 1Gi |
| `gateway` | 200m | 512Mi | 2Gi |
| `packages` | 100m | 128Mi | 1Gi |
| Each session | The team's `cpu_request` | The team's `mem_request` | The team's `mem_limit` |

The gateway also asks for 1Gi of temporary disk space and may use up to 20Gi, for large tables. Always set a request beside a limit, or Kubernetes reserves the whole limit.

[How large an installation has to be](sizing.md) has totals for 25, 100 and 500 sessions.

A session reserves less than it may use, because most sessions wait for their owner most of the time. These are the settings for a team:

| Setting | Default | Meaning |
| --- | --- | --- |
| `cpu_request` | 0.25 | Reserved for the session from start to stop |
| `mem_request` | `1G` | Reserved for the session from start to stop |
| `cpu_limit` | 2 | The most it can use. Above this, it slows down. |
| `mem_limit` | `4G` | The most it can use. Above this, the calculation is ended. |

With the defaults, 20 sessions reserve 5 CPUs and 20 GB, and may together use up to 40 CPUs and 80 GB. A quota can cap both, as `requests.*` and `limits.*`.

**Raise `mem_request` if sessions disappear when the cluster is busy.** When a node runs out of memory, Kubernetes ends pods that use more than they reserved. For a team whose work must not be interrupted, set `mem_request` equal to `mem_limit`. CPU is safer to share, because work only slows down.

Sessions that nobody uses stop by themselves after 4 hours. [When sessions stop](sessions.md) explains how to change that.

The quota also has to allow one pod for each session, each running [job](jobs.md) each running [app](live-apps.md) and each running [form](forms.md), one claim for each person and team, and one more pod for the application. These settings cap the number of sessions:

| Setting | Default |
| --- | --- |
| `hub.sessions_per_user` | 4 named sessions for each person, plus the main one |
| `max_sessions` for a team | 5 |
| `max_sessions` for an organization | 20 |
| `jobs.max_running` for a team | 2 jobs at the same time, on top of its sessions |
| `jobs.apps.max_running` for a team | 2 [live apps](live-apps.md) at the same time, on top of both |
| `jobs.forms.max_running` for a team | 2 reports of [forms](forms.md) at the same time, on top of those |
