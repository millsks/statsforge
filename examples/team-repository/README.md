# A team's repository

An example of what one team keeps in Git: its jobs, the code that they share, tests, and a pipeline that takes every change through SIT, UAT and PROD. Copy this folder into a repository of your own, and keep one of the three pipelines.

| File | What it is |
| --- | --- |
| `statsforge-jobs.toml` | The jobs, and what differs in each environment |
| `jobs/`, `alerts.py` | The code |
| `tests/` | Tests that need no data and no Statsforge |
| `.github/workflows/release.yml` | A pipeline for GitHub Actions |
| `.gitlab-ci.yml` | The same for GitLab |
| `Jenkinsfile` | The same for Jenkins |

[Move work from development to production](../../docs/guides/staging.md) explains all of it.
