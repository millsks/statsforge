# Upgrade, and go back

Your pipeline still installs Statsforge, from your own image and chart. These commands cover what a pipeline can't know: which versions belong together, whether the settings and secrets are right, and how to undo a change to the hub's database.

An upgrade has three steps: update your platform folder, check, and deploy.

## 1. Update the platform folder

In the folder that `statsforge init` made:

```
pixi exec -s statsforge statsforge upgrade
```

It moves the folder to the newest version and locks it. For a certain version, use `-s statsforge==0.3.0`. If you use your own channels, add each with `-c`, as you did for `init`.

- **It changes only what Statsforge put there.** Your settings, packs, channels and added packages stay as they are.
- **It lists every change.** Git can undo them.
- **It never replaces your `Containerfile`.** If this version has a different one, you get `Containerfile.new` to compare.

Jobs that [lock their own packages](staging.md#lock-the-packages) keep an older `statsforge-sas` until their team updates it. Tell those teams before you upgrade.

Then try it on your own computer:

```
pixi run setup
pixi run statsforge check
pixi run dev
```

When it works, commit the folder and build the image.

## 2. Check before you deploy

This finds mistakes while the old version is still running. It changes nothing.

| Command, in the new image | Looks at |
| --- | --- |
| `python -m statsforge_hub.check` | The settings file |
| `python -m statsforge_hub.check hub --connect` | Also the hub's secrets, its database and the sign-in service |
| `python -m statsforge_hub.check gateway --connect` | Also the data gateway's secrets and both database roles |
| `python -m statsforge_hub.check packages` | Also the package gateway's secrets |

Each one lists every problem that it finds, and exits with 1 if there are any. It names a wrong secret without showing it. It doesn't try object storage or package sources.

The first one needs no cluster, so it can run right after the build:

```
podman run --rm -v ./statsforge.toml:/etc/statsforge/statsforge.toml:ro,z \
  -e STATSFORGE_SETTINGS=/etc/statsforge/statsforge.toml my-platform python -m statsforge_hub.check
```

The others need the secrets, so they run in the namespace. [`deploy/k8s/jobs/check.yaml`](../../deploy/k8s/jobs/check.yaml) is a Job that runs all three. Put the new image in it, give it the settings you're about to deploy, and wait for it:

```
kubectl create configmap statsforge-job-settings --from-file=statsforge.toml --from-file=database-ca.crt --dry-run=client -o yaml | kubectl apply -f -
kubectl delete job statsforge-check --ignore-not-found
kubectl apply -f check.yaml
kubectl wait --for=condition=complete job/statsforge-check --timeout=180s
kubectl logs job/statsforge-check --all-containers
```

Leave out `database-ca.crt` if your settings don't use one. If the wait runs out, the logs say what is wrong.

## 3. Deploy

Deploy the new image the way you always do.

- **Sessions keep running.** People can't open them until the new pod is ready, which usually takes less than a minute. Each session stays on the old version until it's stopped and started again.
- **The database is upgraded by the hub, if it needs it.** Only some versions do. The hub first copies its tables, in the same schema. If it can't, it stops and changes nothing.
- **Settings and team data aren't touched.**

The copy holds the same private details as the hub's own tables, such as encrypted sign-in details. It needs as much room again, and is replaced by the next upgrade that changes the database.

**It isn't a backup.** It's in the same database, so it doesn't help if that is lost. See [Back up, and recover](backup.md).

**From a version without encryption,** first [set it up](encryption.md#set-it-up), change the addresses in `statsforge.toml` to `https://`, and have people save their work. Sessions that started before the upgrade can't talk to the new hub, so stop them all.

## Go back

First, find out whether the upgrade changed the database. In the new version:

```
kubectl exec deployment/statsforge -c hub -- python -m statsforge_hub.database status
```

**If there is no copy from this upgrade,** deploy the earlier image and settings again. That's all.

**If there is one,** the earlier version can't use the database until you put the copy back. If you deploy it anyway, the hub stops with a message that says so.

1. Stop the application. Sessions keep running.

   ```
   kubectl scale deployment/statsforge --replicas=0
   kubectl wait --for=delete pod -l statsforge.dev/component=app --timeout=120s
   ```

2. Run [`deploy/k8s/jobs/restore-database.yaml`](../../deploy/k8s/jobs/restore-database.yaml) with the **earlier** image, and the settings that belong to it:

   ```
   kubectl create configmap statsforge-job-settings --from-file=statsforge.toml --from-file=database-ca.crt --dry-run=client -o yaml | kubectl apply -f -
   kubectl apply -f restore-database.yaml
   kubectl wait --for=condition=complete job/statsforge-restore-database --timeout=180s
   kubectl logs job/statsforge-restore-database
   ```

3. Deploy the earlier image and settings, with one replica.

It either finishes or changes nothing. It refuses to run while the hub is connected, or with an image that the copy doesn't fit.

### What you lose

The hub's records go back to the moment before the upgrade.

- **Sessions started since then** keep running, but the hub no longer knows them. The job lists them. Delete their pods, after telling their owners:

  ```
  kubectl delete pod -l hub.jupyter.org/username=<person>,statsforge.dev/component=session
  ```

  That deletes all of that person's sessions, including older ones. Their files are kept.
- **Some people sign in again.**

Files, team tables and team packages aren't part of this.

## On one computer

`pixi run dev` copies and upgrades its local database in the same way. To use an earlier version there, `pixi run reset` is the easiest way back. It deletes all local data.

## What is tested

The tests upgrade a real database from JupyterHub 6.2 to 6.3, and go back. CI also upgrades one in a small Kubernetes, with sessions running. Nobody has tried this on OpenShift.
