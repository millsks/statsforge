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

## Move a pack to Python 3.15

Packs use Python 3.14. Each can move on its own, because it doesn't share an environment with the application or other packs.

| Pack | Ready for 3.15? | What holds it up |
| --- | --- | --- |
| Data science | Yes, on Linux, macOS and Windows | Nothing. CI starts sessions with it on 3.15. |
| Visualization | Not yet | `vl-convert-python` 1.x, which draws Altair charts without internet access. Its 2.0 pre-releases work. |
| Data engineering | Not yet | PySpark needs pandas 2, and dbt needs `protobuf` 6. Neither is built for 3.15. |

This is what conda-forge had in December 2026. To move a pack in a [platform folder](install.md), change `pixi.toml` and build your image again:

```toml
[feature.py315.dependencies]
python = "3.15.*"

[environments]
data-science = { features = ["py315", "session", "data-science"] }
```

If a package isn't ready, `pixi lock` stops and names it. People's own [projects](projects.md) keep the Python they were made with.

## Make a pack

```
pixi run statsforge foundry new risk-modeling xgboost
pixi run statsforge foundry build risk-modeling
pixi run statsforge pack add risk-modeling --org commercial-banking
```

`foundry new` adds the environment to `pixi.toml`. `foundry build` locks and installs it, then checks that a session can start in it. `pack add` turns it on, and `--org` allows it for one organization. The hub [notices the change](change-settings.md) by itself.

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
| Changing a pack | Rebuild everything, and deploy the new image | Rebuild that pack |
| Size | Grows with each pack | Each stays smaller |
