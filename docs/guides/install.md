# Install Statsforge from packages

You don't need a copy of the repository to run Statsforge. Its conda packages and [Pixi](https://pixi.sh) are enough, on Linux or macOS on Apple silicon.

> **Not on conda-forge yet.** Until the packages are there, [build them](#build-the-packages-yourself) and use your own channel.

## Make a platform

```
pixi exec -s statsforge statsforge init my-platform
cd my-platform
pixi run setup
pixi run dev
```

`init` makes a folder that describes your platform. `setup` installs everything and makes a local database. `dev` starts it at http://127.0.0.1:8000 with made-up users. Local sessions aren't isolated from each other, so never do this on a shared server.

| File or folder | Purpose |
| --- | --- |
| `statsforge.toml` | Organizations, teams, libraries, sign-in and addresses |
| `pixi.toml` and `pixi.lock` | The exact software for the application and each pack |
| `packs/` | One small file for each [pack](packs.md) |
| `Containerfile` | Builds an image of the platform |
| `examples/` | Made-up data to start with |
| `.dev/` | Local data and passwords. Git ignores it. |

The folder is yours. Keep it in Git, with `pixi.lock`.

## Use your company's channels

Name each one with `--channel`, most important first. Pixi then uses only those:

```
statsforge init my-platform \
  --channel https://conda.example.com/statsforge \
  --channel https://conda.example.com/conda-forge
```

People's own [projects](projects.md) use the same channels, so one of them has to have `statsforge-sas`. If a channel needs a password, sign in with `pixi auth login`, and see [Package sources](package-sources.md) for sessions.

## Build an image

For Kubernetes or OpenShift, build one image from the same folder:

```
pixi lock
podman build -t my-platform .
```

It contains UBI 9, the application and the data science pack, exactly as `pixi.lock` lists them. Only `pixi.toml`, `pixi.lock` and `packs/` are copied in, so settings, passwords and local data stay out. [Packs](packs.md#packs-on-kubernetes) explains how to add more, and the comments in the file explain channels that need a password. If you use your own channels, the build has to be able to reach them.

[What a deployment has to provide](deployment.md) covers the chart, and [Upgrade, and go back](upgrade.md) what to run around it.

### Licenses and vulnerabilities

If you share the image, you have to share the licenses of what is in it. Their texts are in `/app/licenses`, one folder for each conda package.

To list what an image contains, and check it, use [pixi-sbom](https://millsks.github.io/pixi-sbom/). It reads `pixi.lock`, so it can run in your pipeline before the build:

```
pixi exec pixi-sbom --environment app --output app.cdx.json
```

Once Statsforge runs, [it can also say](sboms.md) which teams and jobs use a package. pixi-sbom can look up known vulnerabilities and enforce a license policy. Do the same for each pack. It doesn't cover UBI 9 itself, so scan the finished image too, with whatever your company uses.

## The packages

| Package | Holds | Needed by |
| --- | --- | --- |
| `statsforge` | The command, and the [SAS program scanner](scan-sas-programs.md) | Anyone setting up a platform |
| `statsforge-hub` | Sign-in, teams and launch rules | The application |
| `statsforge-gateway` | The data and package gateways | The application |
| `statsforge-spawners` | Starts sessions | The application |
| `statsforge-sas` | Libraries, SAS files and comparisons | Every session |

Sessions get only `statsforge-sas`, not the code that handles passwords. All five have the same version. [Upgrade, and go back](upgrade.md) explains how to move to a newer one.

## Build the packages yourself

In a copy of the repository:

```
pixi run conda-packages
```

This puts them in `dist/conda`, which works as a channel. Use it from the same computer with `--channel file:///path/to/statsforge/dist/conda --channel https://conda.anaconda.org/conda-forge`, or upload the `.conda` files to your company's repository. Projects can't use a `file://` channel, so upload them if people need projects.
