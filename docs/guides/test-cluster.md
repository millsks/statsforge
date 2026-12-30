# Try it on a test cluster

This installs Statsforge into a small Kubernetes on your own computer, with made-up users and data. Then it checks that sessions work and that teams can't reach each other. CI does the same on every pull request.

Don't use it for real data. The sign-in has no passwords.

## Before you start

You need a copy of the repository, [Pixi](https://pixi.sh), the `docker` command, and a cluster that runs Docker's own images. On a Mac, [Colima](https://github.com/abiosoft/colima) gives you both in a profile of its own:

```
colima start statsforge --kubernetes --cpu 6 --memory 12 --disk 60
kubectl config use-context colima-statsforge
```

The commands below refuse to run against anything that doesn't look like a cluster on your computer.

## Install and check it

```
pixi run cluster-up
pixi run cluster-check
```

`cluster-up` builds the conda packages, makes a platform folder, builds one image from it, and installs that with [`deploy/k8s`](../../deploy/k8s). The first time takes 10 minutes or more. `cluster-check` takes about eight. At the end it deletes the namespace and restores it from copies, so don't keep anything there.

## Several nodes

Colima's own Kubernetes has one node. [k3d](https://k3d.io) makes a cluster with three, as containers in the same Docker:

```
brew install k3d
pixi run cluster-nodes
pixi run cluster-up
pixi run cluster-check
```

The checks then put sessions on different nodes, and empty a node while a session is on it. `cluster-nodes` switches `kubectl` to the new cluster. To go back, use `kubectl config use-context colima-statsforge`. `k3d cluster delete statsforge` removes it.

## Use it in a browser

Stop `pixi run dev` first, because both use port 8000. Then:

```
pixi run cluster-open
```

Open https://127.0.0.1:8000 and choose a user. Your browser warns you, because it doesn't know the authority that signed this test's certificate. Continue anyway. In another window, `kubectl get pods -n statsforge-test --watch` shows session pods come and go.

## Remove it

```
pixi run cluster-down
colima delete statsforge
```

## What it shows

| Checked | Not checked |
| --- | --- |
| The hub starts and stops session pods with rights in its own namespace only | OpenShift's rules for user IDs, and its Routes |
| Sessions run from the hub's own image | Pulling the image from a private registry |
| A session reaches its own team's folders, SAS files and tables, and no others | Real shared storage, such as NFS |
| The hub makes each team's folder, and can't delete any | Whether your storage class can make them |
| Readers can't write to the team folder | A node that fails without warning |
| Network rules keep sessions apart, the hub's private ports closed, and sessions away from everything outside | OpenShift's network and its `EgressFirewall` |
| Kubernetes' strictest pod policy accepts every pod | |
| Every connection is encrypted, and plain HTTP gets no answer | A Route that encrypts again, and your own certificates |
| The database's certificate is checked | |
| Idle sessions stop when their owner leaves the team | |
| Sessions keep running while the hub is replaced | |
| Everything can be restored into an empty namespace | Real storage snapshots and a managed database |
| With several nodes: a session can start again elsewhere, with its files | |

## If something goes wrong

- **Port forwarding fails and mentions `socat`:** Docker needs that program next to it. Install it in the machine that runs Docker. For Colima, that is `colima ssh --profile statsforge -- sudo apt-get install -y socat`.
- **"Port 8000" errors:** something else is using it, often `pixi run dev`.
- **A pod doesn't start:** `cluster-up` prints what the cluster says about it. After fixing the cause, `pixi run cluster-install` tries again without building the image.
