# Packs

A pack is a Pixi environment that people can choose when they start a session, plus a manifest in `packs/<name>/pack.toml`. The foundry creates and builds packs. The `pack` commands manage finished ones.

People can also add packages for themselves in a [project](projects.md). Make a pack when many people need the same packages.

## The packs that come with Statsforge

| Pack | For example | Good to know |
| --- | --- | --- |
| Data science | pandas, Polars, DuckDB, scikit-learn, statsmodels | |
| Data engineering | PySpark, Ibis, dbt with DuckDB | Has pandas 2, because PySpark doesn't fully support pandas 3 yet |
| Visualization | Plotly, Altair, Panel | Charts work without internet access, but Altair needs one extra line |

[examples/packs](../../examples/packs) has a short notebook for each. CI starts a session with every pack and runs them.

**Spark runs inside the session,** so it can use only that session's processors and memory. This suits learning, testing and moderate data. To use a real Spark cluster, set `SPARK_LOCAL_IP` to the session's own address first. Sessions keep Spark to themselves otherwise, because its web page has no password.

**Altair charts stay blank without internet access,** unless the notebook starts with this:

```python
alt.renderers.enable("jupyter", offline=True)
```

## Make a pack

```
pixi run statsforge foundry new risk-modeling xgboost
pixi run statsforge foundry build risk-modeling
pixi run statsforge pack add risk-modeling --org commercial-banking
```

`foundry new` adds the environment to `pixi.toml`. `foundry build` locks and installs it, then checks that a session can start in it. `pack add` turns it on, and `--org` allows it for one organization. Restart the hub to apply the change.

## See what is available

```
pixi run statsforge pack list
```

## Packs on Kubernetes

By default, everything runs from **one image** that holds the application and an environment for each pack. Sessions start from the image the hub is running from, so you don't repeat its tag anywhere.

```
podman build --build-arg ENVIRONMENTS="app data-science visualization" -t my-platform .
```

Run this in a [platform folder](install.md), after `pixi lock`. List `app` first, then every pack you turn on. A pack that isn't in the image can't start a session.

Spark needs its user to have a name in the image. The `Containerfile` names user 1001, and OpenShift names the user it picks. If your cluster runs sessions as another user, Spark won't start until the image names that one too.

**A pack can have its own image instead.** That suits a very large pack, or one that changes often. Build it alone, then set `image` in its `pack.toml`:

```
podman build --build-arg ENVIRONMENTS=visualization -t visualization .
```

| | One image | A pack's own image |
| --- | --- | --- |
| To build and track | One | One more for each pack |
| Changing a pack | Rebuild everything, and restart the hub | Rebuild that pack |
| Size | Grows with each pack | Each stays smaller |
