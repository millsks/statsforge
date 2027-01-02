<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="images/svg/statsforge-logo-dark.svg">
    <img src="images/svg/statsforge-logo.svg" alt="Statsforge" width="380">
  </picture>
</h1>

[![CI](https://img.shields.io/github/actions/workflow/status/millsks/statsforge/ci.yml?branch=main&label=CI)](https://github.com/millsks/statsforge/actions/workflows/ci.yml?query=branch%3Amain)
[![Platform: Python 3.14 or later](https://img.shields.io/badge/platform-Python%203.14%2B-3776AB?logo=python&logoColor=white)](#python-versions)
[![Scanner: Python 3.11 or later](https://img.shields.io/badge/scanner-Python%203.11%2B-3776AB?logo=python&logoColor=white)](#python-versions)
[![Scanner on PyPI](https://img.shields.io/pypi/v/statsforge?label=scanner%20on%20PyPI)](https://pypi.org/project/statsforge/)
[![Installs with Pixi](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/prefix-dev/pixi/main/assets/badge/v0.json)](https://pixi.sh)
[![License: Apache 2.0](https://img.shields.io/github/license/millsks/statsforge)](LICENSE)

An open-source, multi-tenant Python analytics platform for teams moving off SAS. It is built on JupyterHub and JupyterLab, and everything installs through [Pixi](https://pixi.sh).

**It isn't ready for real data yet.** The main parts work and are tested, also on a small Kubernetes cluster. It hasn't been tried on OpenShift, with a real identity provider or inside a company. See the [known limits](#known-limits).

![A notebook reads a SAS file and a database table, runs SQL, and saves the result for the team](docs/demos/use-data.gif)

All of the data is made up. [See more examples](docs/demos/README.md), such as scanning SAS programs and checking results against SAS.

## What it does

| | |
| --- | --- |
| **Moves SAS work to Python** | Scans SAS programs, reads SAS files and formats, and has SAS-style procedures. Compares results with SAS output. |
| **Keeps teams apart** | People sign in with your company's identity provider, which decides their teams. Rules can hide rows and columns. |
| **Connects data** | SAS files, PostgreSQL and object storage, through a gateway that holds the passwords |
| **Runs jobs** | On a schedule, after each other, or from Autosys and Control-M, with alerts by email, Teams, Slack or an API |
| **Moves work to production** | Git in JupyterLab, and reviewed releases from DEV to PROD with your own pipeline |
| **Answers auditors** | Who did what, how each result was made, an old run done again, and exactly which packages it used, with their known vulnerabilities |
| **Makes reports** | Excel, PowerPoint, Word, PDF and HTML |
| **Installs from conda-forge** | Everything comes through Pixi, so your company can build its own image and use its own Artifactory |

## Scan your SAS programs

Find out what your SAS programs use, and how hard each one looks to move to Python. You need Python 3.11 or later. The scanner doesn't run your programs or send anything over the network.

```
pip install statsforge
statsforge scan path/to/programs --report scan.md
```

The [guide](docs/guides/scan-sas-programs.md) explains the report. The same command can also [write a first Python version](docs/guides/draft-python.md) of each program, and marks what a person has to convert:

```
statsforge draft path/to/programs --to drafts
```

This package is the only part published so far. You can already [build the other packages](docs/guides/install.md) and install the whole platform from them.

## Python versions

| Part | Python |
| --- | --- |
| The platform: hub, gateways, sessions and the `statsforge_sas` library | **3.14 or later** |
| The `statsforge` command, with the SAS scanner | 3.11 or later |

You don't need to install Python for the platform, because Pixi brings its own. If you read or edit the code, set your editor to Python 3.14. Older versions report syntax errors that aren't there, such as for [`except OSError, ValueError:`](https://peps.python.org/pep-0758/), which needs no parentheses since 3.14.

## Run it

This runs the whole platform on your computer. You need Linux or macOS on Apple silicon, and [Pixi](https://pixi.sh) 0.87. You don't need containers or a database server. On Windows, see the [development guide](docs/guides/development.md).

```
git clone https://github.com/millsks/statsforge.git
cd statsforge
pixi run setup
pixi run dev
```

`setup` installs the data science pack and PostgreSQL 17, and makes example data. `dev` starts everything and prints a line when it is ready. Press Ctrl+C to stop.

Open http://127.0.0.1:8000 and choose a made-up user:

| User | What you see |
| --- | --- |
| ana | Fraud Analytics only |
| ben | Credit Risk only |
| cam | Both teams, one per session |
| dee | No access |
| eli | A team that no administrator has set up |
| fay | Fraud Analytics, but can only read database tables |
| pat | The page for administrators, and no team |
| vic | Only the pages that Fraud Analytics shares |

Start a session, then open `getting-started.ipynb`. It reads a SAS file, reads a database table, runs SQL and saves a result.

In your own notebooks, open a library by name:

```python
from statsforge_sas import lib

lib("fraud")["alerts"].head()  # SAS files in a team folder
lib("warehouse")["alerts"].read()  # tables in PostgreSQL
```

To add a package that isn't in the pack, make your own project. See [Projects](docs/guides/projects.md).

To see access being removed, edit `.dev/users.json` while a session is running. The session stops at the next recheck, within about five minutes. Lower `recheck_access_seconds` in `statsforge.toml` to see it sooner.

## Documentation

Start with [Meet Statsforge](docs/infographics/README.md#meet-statsforge), a visual overview. [All of the documentation](docs/README.md) is in `docs`.

**Use it**

- [Learn Statsforge](docs/guides/learn.md): a hands-on course for SAS users, inside JupyterLab
- [Read SAS files](docs/guides/read-sas-files.md), and [use SAS formats](docs/guides/formats.md)
- [Convert SAS programs](docs/guides/convert-sas-programs.md), [DATA steps](docs/guides/data-step.md) and [procedures](docs/guides/procedures.md)
- [Compare results with SAS](docs/guides/compare-with-sas.md)
- [Look at data](docs/guides/data-viewer.md) and [analyze it](docs/guides/analyze.md) without code, and [make reports](docs/guides/reports.md)
- [Run jobs on a schedule](docs/guides/jobs.md)
- [Use Git in JupyterLab](docs/guides/git.md)
- [Add packages](docs/guides/projects.md), and [share your team's own](docs/guides/team-packages.md)

**Run it for a company**

- [Install from packages](docs/guides/install.md), and [what a deployment has to provide](docs/guides/deployment.md)
- [Try it on a test cluster](docs/guides/test-cluster.md)
- [Sign-in](docs/guides/sign-in.md), and [match your identity provider's names](docs/guides/entitlements.md)
- [Database](docs/guides/database.md), [object storage](docs/guides/object-storage.md) and [package sources](docs/guides/package-sources.md)
- [Secrets](docs/guides/secrets.md), [encryption](docs/guides/encryption.md) and [network rules](docs/guides/network-rules.md)
- [Upgrade, and go back](docs/guides/upgrade.md), and [back up, and recover](docs/guides/backup.md)

**Control and audit**

- [Move work from development to production](docs/guides/staging.md)
- [Limit rows and columns](docs/guides/data-rules.md)
- [See how a result was made](docs/guides/history.md), and do an old run again
- [Logs](docs/guides/logs.md) and [audit records](docs/guides/audit.md): who did what, for Splunk or any other logging system
- [Change settings while people work](docs/guides/change-settings.md): teams, limits, packs and data rules, without a restart
- [Work with tables that are larger than memory](docs/guides/large-tables.md): sort, join, summarize and model them from disk
- [How large an installation has to be](docs/guides/sizing.md): processors, memory, and how long common work takes
- [Find and describe data](docs/guides/catalog.md): search tables and columns, and write down what they mean
- [Retire SAS programs](docs/guides/retire-sas-programs.md): a list of each team's programs, with evidence and approvals
- [Published pages](docs/guides/published-pages.md): share finished results with people who don't write code
- [Live apps](docs/guides/live-apps.md): let them ask questions of their own, and get answers from your Python
- [Forms](docs/guides/forms.md): let them run a report with their own choices, without seeing any code
- [The page for administrators](docs/guides/platform-page.md): who is running what, and how teams are set up
- [Packages and vulnerabilities](docs/guides/sboms.md): SBOMs for a run, a release or the whole platform

**Work on it**

- [Inside Statsforge](docs/infographics/README.md#inside-statsforge): an interactive guide to the code base, from novice to pro
- [Architecture](docs/architecture/README.md), and the [decision log](docs/decisions/README.md)
- [Development](docs/guides/development.md): local commands, problems and Windows

## Layout

| Folder | Contents |
| --- | --- |
| `packages/hub` | Claims, settings, launch rules, jobs, releases, records and JupyterHub configuration |
| `packages/gateway` | The data gateway and the package gateway, the only parts that can sign in to the team database, Git and private package sources |
| `packages/spawners` | How a session starts, locally and on Kubernetes |
| `packages/sas-compat` | What people use in a notebook: libraries, SAS files, procedures, reports, jobs and the data viewer |
| `packages/cli` | The `statsforge` command, the SAS program scanner and the test IdP |
| `packs` | One manifest per software pack |
| `examples` | SAS programs with their Python versions, and a team repository with pipelines |
| `demos` | Scripts that make the recordings |
| `docs` | Architecture, decisions, guides, demos and infographics |
| `images` | The logo as SVG, PNG and JPEG |
| `deploy` | Kubernetes manifests, the image checks and bare-metal notes |

`packages/hub/src/statsforge_hub/launch.py` and everything in `packages/gateway` keep teams apart. Review changes to them with extra care.

## Test it

```
pixi run test
pixi run lint
pixi run -e py315 test
```

Run `pixi run setup` once first. The end-to-end tests start a real hub and try to cross team boundaries.

## Get involved

See [Contributing](CONTRIBUTING.md). Report security problems privately, as the [security policy](SECURITY.md) explains.

## Known limits

- **Local sessions aren't isolated.** They all run as you. The settings file has to opt in, and it must never be used on a shared server.
- **Real company systems are untested,** such as PingFederate, Artifactory, Autosys and mail servers. The tests use stand-ins.
- **OpenShift is untested.** CI installs Statsforge into a small Kubernetes and checks that teams stay apart, but it hasn't run on OpenShift or with real shared storage. The project doesn't publish an image.
- **SAS libraries are read-only.** New results go to PostgreSQL, object storage or the team folder.
- **Object storage is tested with a small S3 server,** not yet with StorageGRID or AWS.

## License

Statsforge is licensed under [Apache 2.0](LICENSE). SAS is a registered trademark of SAS Institute Inc. This project isn't affiliated with or endorsed by SAS Institute.

Packages installed by Pixi keep their own licenses. Most are BSD, MIT or Apache. The PostgreSQL drivers (psycopg) are LGPL, and are used as separate, unmodified libraries. If you share container images, include the license texts of the packages inside them.
