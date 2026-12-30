<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="images/svg/statsforge-logo-dark.svg">
    <img src="images/svg/statsforge-logo.svg" alt="Statsforge" width="380">
  </picture>
</h1>

An open-source, multi-tenant Python analytics platform for teams moving off SAS. It is built on JupyterHub and JupyterLab, and everything installs through [Pixi](https://pixi.sh).

This is an early skeleton. It isn't ready for real data.

![A notebook reads a SAS file and a database table, runs SQL, and saves the result for the team](docs/demos/use-data.gif)

All of the data is made up. [See more examples](docs/demos/README.md), such as scanning SAS programs and checking results against SAS.

## Scan your SAS programs

Find out what your SAS programs use, and how hard each one looks to move to Python. You need Python 3.11 or later. The scanner doesn't run your programs or send anything over the network.

```
pip install statsforge
statsforge scan path/to/programs --report scan.md
```

The [guide](docs/guides/scan-sas-programs.md) explains the report. It's the only part published so far. You can already [build the other packages](docs/guides/install.md) and install the whole platform from them.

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

- [Demos](docs/demos/README.md): short recordings of what people can do
- [Meet Statsforge](docs/infographics/README.md#meet-statsforge): a visual overview for people new to the project
- [Inside Statsforge](docs/infographics/README.md#inside-statsforge): an interactive guide to the code base, from novice to pro
- [Architecture](docs/architecture/README.md): how it works and why
- [Decision log](docs/decisions/README.md): what is settled and what is open
- [Development](docs/guides/development.md): local commands, problems and Windows
- [Sign-in](docs/guides/sign-in.md): connect PingFederate or another IdP
- [Entitlements](docs/guides/entitlements.md): match your IdP's names
- [Object storage](docs/guides/object-storage.md): Parquet in StorageGRID or another S3-compatible system
- [Limit rows and columns](docs/guides/data-rules.md): hide part of a table from some of a team
- [Processes and ports](docs/guides/processes-and-ports.md): what runs, what it listens on and who connects
- [Database](docs/guides/database.md): schemas, roles and grants
- [Secrets](docs/guides/secrets.md): where passwords and keys go, and how to change them
- [When sessions stop](docs/guides/sessions.md): idle time, longest time and the warning
- [Projects](docs/guides/projects.md): add packages for yourself or your team
- [Team packages](docs/guides/team-packages.md): share functions and publish versions, in place of SAS macro libraries
- [Install from packages](docs/guides/install.md): run a platform without a copy of this repository
- [What a deployment has to provide](docs/guides/deployment.md): write or generate your own chart
- [Try it on a test cluster](docs/guides/test-cluster.md): run it on Kubernetes on your own computer
- [Package sources](docs/guides/package-sources.md): private channels, passwords and who can use them
- [Packs](docs/guides/packs.md): make your own
- [Scan SAS programs](docs/guides/scan-sas-programs.md): find out what your programs use and how hard they are to move
- [Convert SAS programs](docs/guides/convert-sas-programs.md): common SAS code beside Python that does the same, and the differences that change results
- [Convert DATA steps](docs/guides/data-step.md): merges, retained values, lags and dates that follow SAS's rules
- [Use SAS formats](docs/guides/formats.md): how numbers and dates look, words in place of codes, and formats from PROC FORMAT
- [Use SAS-style procedures](docs/guides/procedures.md): means, frequencies, distributions and regressions, with SAS's rules and layout
- [Make reports](docs/guides/reports.md): grouped tables with totals, saved as Excel, HTML, PDF, PowerPoint or Word
- [Look at data](docs/guides/data-viewer.md): browse libraries and filter tables in JupyterLab, without code
- [Read SAS files](docs/guides/read-sas-files.md): what can be read, and how dates, labels and encodings work
- [Compare results with SAS](docs/guides/compare-with-sas.md): check a rebuilt program against SAS output

## Layout

| Folder | Contents |
| --- | --- |
| `packages/hub` | Claims, settings, launch rules and JupyterHub configuration |
| `packages/gateway` | The data gateway and the package gateway, the only parts that can sign in to the team database and private package sources |
| `packages/spawners` | How a session starts, locally and on Kubernetes |
| `packages/sas-compat` | Named libraries, the data viewer, reports, SAS file reading and comparisons with SAS output |
| `packages/cli` | The `statsforge` command, the SAS program scanner and the test IdP |
| `packs` | One manifest per software pack |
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
- **OpenShift is untested.** CI installs Statsforge into a small Kubernetes and checks that teams stay apart, but it hasn't run on OpenShift or with real shared storage. The project doesn't publish an image.
- **SAS libraries are read-only.** New results go to PostgreSQL, object storage or the team folder.
- **Object storage is tested with a small S3 server,** not yet with StorageGRID or AWS.
- **The admin role** has no extra powers beyond `member` yet.

## License

Statsforge is licensed under [Apache 2.0](LICENSE). SAS is a registered trademark of SAS Institute Inc. This project isn't affiliated with or endorsed by SAS Institute.

Packages installed by Pixi keep their own licenses. Most are BSD, MIT or Apache. The PostgreSQL drivers (psycopg) are LGPL, and are used as separate, unmodified libraries. If you share container images, include the license texts of the packages inside them.
