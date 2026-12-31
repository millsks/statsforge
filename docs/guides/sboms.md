# Packages and vulnerabilities

A package that was safe last year can have a known vulnerability today. This page shows how to find out exactly which packages something used on a given day, and what is known about them now.

The answer is an SBOM, a software bill of materials. It is a file in a standard format that security teams and their tools understand. [pixi-sbom](https://millsks.github.io/pixi-sbom/) makes it.

## For teams

In any notebook:

```python
from statsforge_sas import sbom

sbom(run="527bc437a1044b8e", check=True)
```

```
SBOM of the run 527bc437a1044b8e of daily-report, 2026-03-02 05:10 UTC: 325 packages
Known vulnerabilities today: 12, exploited: 1
  pillow 9.5.0: CVE-2023-4863. Upgrade pillow to 10.0.1
Not in the vulnerability database: 148 packages, such as C libraries
```

In a notebook, the list of packages comes right below that. The SBOM itself is a file for security tools, and `.save(...)` writes it:

```python
sbom().save("sbom.cdx.json")
```

| You want | Use |
| --- | --- |
| What a job's run used on that day | `sbom(run="...")` |
| What a release brings | `sbom(release="...")`, and `project="models"` if it has several |
| What one of your [projects](projects.md) uses | `sbom(project="churn")` |
| What this session has, with everything you installed yourself | `sbom()` |
| A file for someone else | `sbom(...).save("churn.cdx.json")` |
| Tables | `sbom(...).packages`, or `.vulnerabilities` after `check=True` |
| SPDX instead of CycloneDX | `sbom(..., format="spdx")` |

**The packages are from that day, and the vulnerabilities from today.** So you can look at an old run again whenever something new becomes known. "Exploited" means that it is on [CISA's list](https://www.cisa.gov/known-exploited-vulnerabilities-catalog) of vulnerabilities that attackers really use, called KEV.

You see only your own team's runs and releases.

## For administrators

```
kubectl exec deployment/statsforge -c hub -- python -m statsforge_hub.inventory check
```

On your own computer, leave out the part before `python`, and keep `pixi run dev` running in another terminal:

```
pixi run python -m statsforge_hub.inventory sboms > sboms.tar.gz
```

| Command | Gives |
| --- | --- |
| `inventory check` | Every package in use with a known, exploited vulnerability, with the teams and jobs. Add `--all` for the others too. |
| `inventory uses pillow==9.5.0` | Which jobs ever used it, how often, and when last. Leave out the version for all of them. |
| `inventory sboms > sboms.tar.gz` | An SBOM for each pack, each release in use, and each different set of packages that a job had |

`check` and `sboms` look at job runs of the last 90 days. Change that with `--days 365`, before the command's name. The results are tables with tabs in between, so they open in a spreadsheet.

`check` ends with 1 if it found one that is exploited, and with 2 if something couldn't be checked. So a daily `CronJob` or your pipeline can raise an alarm.

## Releases

When a [release](staging.md) arrives, Statsforge looks up the packages that it brings. By default, a known exploited vulnerability gives a warning. The pipeline's log shows it, and so does `jobs.look_at_release(...)` for whoever approves it:

```
Warning: pillow 9.5.0 has a vulnerability that is known to be exploited: CVE-2023-4863. Upgrade pillow to 10.0.1.
```

Each environment decides for itself, in its settings file:

```toml
[vulnerabilities]
releases = "refuse"  # or "warn", which is the default, or "off"
```

| | `warn` | `refuse` |
| --- | --- | --- |
| A package is known to be exploited | The release goes on, with a warning | The release is refused |
| The databases can't be reached | The release goes on, and says that it wasn't checked | The release is refused, because nobody can tell |
| Other vulnerabilities, however severe | Nothing | Nothing |
| Going back to an earlier release | Always possible | Always possible |

With `refuse` in PROD, use `warn` in DEV and SIT, so that teams hear about it early. `statsforge release push --check` shows it without sending anything.

**This isn't what keeps bad packages out.** Your package repository does that, such as Artifactory with a policy that blocks them. It covers every install, and this looks only at releases. A package that your repository blocks can't be installed here either.

## Where the data comes from

The hub asks these, and saves the answers for up to a day:

| Setting under `[vulnerabilities]` | Usually | For |
| --- | --- | --- |
| `osv_url` | `https://api.osv.dev` | Known vulnerabilities |
| `kev_url` | `https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json` | Which ones are exploited |
| `mapping_url` | `https://conda-mapping.prefix.dev/compressed-v0/compressed_mapping.json` | Which Python package a conda package is |

If the hub can't reach the internet, set them to copies inside your company. The two files can come from any web server, and `osv_url` needs a service that answers like OSV's. Without one, use `releases = "off"`, and give the SBOMs to the scanner that you already have. The hub also uses `HTTPS_PROXY` and `SSL_CERT_FILE`.

Only the names and versions of packages are sent there, and never who uses them.

## Know the limits

- **C libraries and R packages aren't checked.** OSV knows Python packages by name, and not conda's other packages, such as OpenSSL. The result says how many were left out. They are in the SBOM, so a scanner that uses another database may know them.
- **The operating system isn't included.** Scan the [image](install.md#licenses-and-vulnerabilities) for UBI 9.
- **A run says what was installed when it started.** If its code then installs something, that isn't listed.
- **Runs from before this was added** have no list. Notebooks that people run by hand aren't recorded either.
- **Packs with an image of their own** are listed only through their job runs, so scan those images too.
- **The lists stay as long as [the records of a run](history.md)** do.
