# Packs

A pack is a Pixi environment that people can choose when they start a session, plus a manifest in `packs/<name>/pack.toml`. The foundry creates and builds packs. The `pack` commands manage finished ones.

People can also add packages for themselves in a [project](projects.md). Make a pack when many people need the same packages.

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
podman build -f deploy/images/Containerfile --build-arg ENVIRONMENTS="app data-science visualization" -t statsforge:dev .
```

List `app` first, then every pack you turn on. A pack that isn't in the image can't start a session.

**A pack can have its own image instead.** That suits a very large pack, or one that changes often. Build it alone, then set `image` in its `pack.toml`:

```
podman build -f deploy/images/Containerfile --build-arg ENVIRONMENTS=visualization -t visualization:dev .
```

| | One image | A pack's own image |
| --- | --- | --- |
| To build and track | One | One more for each pack |
| Changing a pack | Rebuild everything, and restart the hub | Rebuild that pack |
| Size | Grows with each pack | Each stays smaller |
