# Team packages

A team package holds functions that a whole team uses, the way SAS teams share a macro library. Each version you publish stays available and never changes, so a project keeps working the way it did when you made it.

## Start one

In any notebook:

```python
from statsforge_sas import new_package

new_package("fraud-tools")
```

This makes `home/packages/fraud-tools`, with an example function and a test. Use `shared=True` to put it in the team folder, so that others can work on it.

| File | Purpose |
| --- | --- |
| `src/fraud_tools/__init__.py` | Your functions |
| `tests` | A test for each function |
| `pyproject.toml` | The name and version |
| `pixi.toml` | The packages your code needs |
| `try-it.ipynb` | A notebook that uses the package |

## Publish a version

Raise the version in `pyproject.toml`, then:

```python
from statsforge_sas import publish

publish("fraud-tools")
```

This runs the tests, builds the package and publishes it for your team. If a test fails, nothing is published. A version can't be replaced, so fix a mistake with a new one.

Members of a team can publish. Readers can only use what is there.

## Use it

```python
from statsforge_sas import new_project, team_packages

team_packages()
new_project("churn", packages=["fraud-tools==0.1.0"], sources=["team"])
```

Then, in the project's notebook, `from fraud_tools import flag_large`.

The project stays on 0.1.0 until you change it, for example with `!pixi add "fraud-tools==0.2.0"`. For a project that you already have, copy the `team` address from `package_sources()` into the start of `channels` in `pixi.toml`.

## Replace a SAS macro

Suppose a macro library has this:

```sas
%macro flag_large(data=, out=, var=, limit=);
  data &out; set &data;
    large = (&var > &limit);
  run;
%mend;

%flag_large(data=work.txn, out=work.flagged, var=amount, limit=1000)
```

As a function, it takes a table and returns a new one:

```python
def flag_large(table, column, limit):
    """Add a column that says whether each value is above the limit. A missing value isn't."""
    return table.assign(large=table[column].gt(limit).fillna(False).astype(bool))
```

```python
flagged = flag_large(transactions, "amount", 1000)
```

- **Macro parameters become arguments.** Text such as `&var` becomes a column name in quotes.
- **`data=` and `out=` disappear.** The table goes in, and the result comes back.
- **Global macro variables become arguments too,** so a function depends only on what you give it.
- **Rules about missing values need a test.** SAS treats a missing number as smaller than any other, and Python doesn't. The [DATA step guide](data-step.md) has functions that follow SAS.

The [scanner](scan-sas-programs.md) lists the macros your programs define and use, which helps you choose the first ones.

If your functions use `statsforge_sas`, and Statsforge was installed from packages, add `statsforge-sas = "*"` under `[package.run-dependencies]` in `pixi.toml`.

## Know the limits

- **Python code only.** A package with compiled code is refused for now.
- **Up to 100 MB each.** Keep data in a library, not in a package.
- **Choose a name nobody else uses,** such as one that starts with your team's name. In a project, your team's packages come before those from other channels, so a package called `pandas` would replace the real one.
- **Not part of a release.** With [several environments](staging.md), publish a package in each. Code that only one repository uses can go in its release instead.

## For administrators

Turn it on with a folder that only the package gateway can write to:

```toml
[team_packages]
folder = "/var/lib/statsforge/team-packages"
```

Local development uses `.dev/team-packages`. On Kubernetes, [`deploy/k8s/app.yaml`](../../deploy/k8s/app.yaml) mounts a claim there. If your storage makes folders that only root can write to, set `fsGroup` for the pod. OpenShift does that by itself.

To let other teams use some of a team's packages:

```toml
[team_packages.share.fraud-tools]
team = "retail-banking/fraud-analytics"
packages = ["fraud-tools"]
with = ["retail-banking"]
```

`with` lists organizations or teams. They find the packages under the full name of the team that owns them, such as `sources=["retail-banking/fraud-analytics"]`.

- **Each request is checked** against the person's current claims. Publishing, downloads and refused attempts are in the audit log.
- **Building needs three packages** from your usual channel: `pixi-build-python`, `hatchling` and `pytest`. conda-forge has them all. A company mirror has to include them.
- **Nothing is deleted.** To withdraw a version, remove its file from the team's `versions` folder. Projects that use it can't be installed again after that.
- **Back up the folder.** It is the only copy. See [Back up, and recover](backup.md).

Other places to keep packages, such as object storage and Artifactory, are planned in [issue 69](https://github.com/millsks/statsforge/issues/69).
