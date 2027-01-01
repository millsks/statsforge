# Move work from development to production

This guide is for a company with several environments, such as DEV, SIT, UAT and PROD. It covers two things that move through them:

- **[Team releases](#part-2-a-teams-work):** a team's notebooks, programs and jobs. These move often, and each team moves its own.
- **[The platform](#part-3-the-platform-itself):** Statsforge itself, with its image, settings and packs. This moves less often, for everyone at once.

Start with [Part 1](#part-1-set-up-the-environments), once. [When something goes wrong](#when-something-goes-wrong) and the [checklists](#checklists) are at the end.

**What has been tried:** CI sends releases through a real hub and a small Kubernetes, with approval and rollback. The three example pipelines are checked for mistakes, but haven't run on a real GitHub, GitLab or Jenkins. Neither PingFederate nor OpenShift has been tried yet.

## How it works

Each environment is a Statsforge installation of its own. They share nothing: not a database, not a folder, not a password. The only thing that goes from one to the next is a commit from Git, and a pipeline takes it there.

```mermaid
flowchart LR
    person["Someone in DEV<br/>JupyterLab"] -->|commit and push| git["Git server<br/>review and approval"]
    git --> pipeline["Your pipeline"]
    pipeline -->|"release push --to sit"| sit["SIT"]
    pipeline -->|"release push --to uat"| uat["UAT"]
    pipeline -->|"release push --to prod"| prod["PROD"]
```

| What | How it gets to the next environment |
| --- | --- |
| Notebooks, programs, SQL and shared code | In a release |
| Jobs, with their schedules and settings | In the same release. It can hold small differences for each environment. |
| Packages | In a [pack](packs.md), which is part of the platform's image. Or [locked in the release](#lock-the-packages). |
| [Team packages](team-packages.md) | Publish them in each environment |
| Data | It doesn't move. `lib("warehouse")` has the same name everywhere, and each environment's settings say which database that is. |
| Home and team folders | They don't move. Each environment has its own. |

**A release is one commit, whole.** Statsforge keeps every file that Git holds for it. It never changes afterward, so what runs in PROD is exactly what was tested in UAT.

## What people see

Teams with a pipeline get a third folder in JupyterLab:

```
home/        your own files
team/        shared with your team
releases/    what the pipeline delivered
  fraud-reports/
```

- **It's only for reading.** What people open in PROD is what was approved. To try something, copy a file to `home`.
- **Each release replaces its folder completely.** A file that was deleted in Git is gone here too, so old code can't be used by mistake. Other releases, `home` and `team` aren't touched.
- **The switch happens in one step,** within a minute or so. Nobody sees half a release. A notebook that is open keeps its files until the release after that.
- **Jobs don't use this folder.** Each run gets the files straight from Statsforge. A run that has started finishes with the version it began with. One that is still waiting gets the new version.
- **Results don't belong there.** Save them to `team` or to a table.

## Part 1: Set up the environments

### One installation each

Follow [What a deployment has to provide](deployment.md) once for each environment, in a namespace or cluster of its own. Give each one its name:

```toml
[hub]
environment = "uat"
public_url = "https://statsforge-uat.example.com"
```

A release says which environment it's meant for. If that isn't the one it reaches, nothing happens. So a wrong address in a pipeline can't put a test into production.

### What should differ, and what shouldn't

| | The same everywhere | Different in each |
| --- | --- | --- |
| Image | Yes, down to the digest | |
| Packs | Yes, in SIT, UAT and PROD | DEV can be ahead, to try new packages |
| Names of organizations, teams, libraries, [package sources](package-sources.md) and [alert channels](jobs.md#teams-slack-and-other-services) | Yes, or releases don't fit | |
| `environment`, `public_url` | | Yes |
| Databases, drives and buckets behind the libraries | | Yes |
| Passwords, keys and certificates | | Yes, all of them |
| Clients at the identity provider | | Yes, all of them |
| [Git](git.md) | | Only in DEV |
| Entitlements | | Yes. See below. |
| Where alerts go, limits and sizes | | Usually |
| `releases_only`, `release_approval` | | Usually. See below. |

**Give each environment entitlements of its own.** Otherwise anyone who may work in DEV can also work in PROD. The simplest way is another prefix:

```toml
[oidc]
entitlements_pattern = "statsforge-prod:{organization}:{team}:{role}"
```

Many people need `member` in DEV, and only `reader` in PROD.

**Think about the data in SIT and UAT.** If it's a copy of production, the same [data rules](data-rules.md) have to protect it there.

### How strict to be

These are settings of a team's [job account](jobs.md#set-up-a-teams-job-account):

```toml
[organizations.retail-banking.teams.fraud-analytics.jobs]
client_id = "statsforge-prod-fraud-jobs"
releasers = ["pipeline-prod-fraud"]  # the pipeline's client at the identity provider
releases_only = true
release_approval = true
```

| | DEV | SIT | UAT | PROD |
| --- | --- | --- | --- | --- |
| `releases_only`: nobody can make or change a job by hand | No | Yes | Yes | Yes |
| `release_approval`: someone has to approve each release in Statsforge too | No | No | Your choice | Your choice |
| `releasers`: the pipeline | Optional | Yes | Yes | Yes |
| `schedulers`: who else may [run jobs from outside](jobs.md#start-jobs-from-another-scheduler) | | The pipeline, for its tests | | Autosys or similar, if you use it |

Even without `releases_only`, a job that came from a release can't be changed by hand. People can still run, stop, pause and resume jobs in every environment, if they are members.

### A client for the pipeline

Ask your IdP team for one client for each team and environment, with the client credentials grant. Its token needs the same kind of entitlement as a person's, as `member` of that one team in that one environment.

- **It needs both,** the entitlement and its name in `releasers`. Neither works alone.
- **Use different clients** for the pipeline, the team's jobs and people's sign-in. Statsforge refuses to start otherwise.
- **Keep each secret where only that environment's step can read it.** The examples below do that. Then a pull request, or the step for SIT, can't reach PROD.

With `--token-url`, the pipeline gets a token from your IdP itself, and Statsforge never sees the secret.

## Part 2: A team's work

### The repository

[`examples/team-repository`](../../examples/team-repository) is a complete example to copy. Its heart is `statsforge-jobs.toml`:

```toml
name = "fraud-reports"  # the folder that people see, and the name to roll back

[jobs.load-alerts]
file = "jobs/load_alerts.py"
pack = "data-science"
schedule = "0 5 * * *"
time_zone = "America/Chicago"
retries = 2
retry_minutes = 10

[jobs.daily-report]
file = "jobs/daily_report.py"
pack = "data-science"
after = "load-alerts"
late_after = 120
parameters = { region = "EAST", smallest = 1000 }

# Below is only what differs. An environment that isn't listed gets exactly what is above.

[environments.sit.jobs.load-alerts]
schedule = ""  # the pipeline runs it, as a test

[environments.uat.jobs.load-alerts]
schedule = "0 9 * * 1-5"  # when the testers are there

[environments.uat.jobs.daily-report]
parameters = { smallest = 0 }  # show everything, so that small test amounts appear
```

| Setting of a job | Meaning |
| --- | --- |
| `file` | The program or notebook, from the top of the repository |
| `pack` | The [pack](packs.md) that it runs with |
| `project` | A folder with packages of its own, [in place of the pack's](#lock-the-packages) |
| `schedule`, `time_zone` | As in [`jobs.create`](jobs.md#make-a-job). Leave both out for a job that only runs when asked. |
| `after` | One job or a list of them, to [follow](jobs.md#run-jobs-in-order) in place of a schedule |
| `parameters` | What `jobs.parameters()` returns |
| `retries`, `retry_minutes`, `late_after`, `notify` | What happens when it [fails or is late](jobs.md#hear-about-problems) |
| `only_in` | Environments that have this job, such as `["uat", "prod"]`. Everywhere, if you leave it out. |

**Differences go under `[environments.<name>.jobs.<job>]`.** They can change anything but `file`, `project` and `only_in`, or PROD could run something that nobody tested. `parameters` are merged, so name only the ones that differ. Keep this part short: every difference is something that UAT didn't test.

**Jobs can share code.** The top of the repository is on Python's path, so `from alerts import large` finds `alerts.py`. In a notebook too.

**[Live apps](live-apps.md#publish-through-a-release) and [forms](forms.md#publish-through-a-release)** go in the same file, as `[apps.<name>]` and `[forms.<name>]`. No two of a team's jobs, apps and forms can have the same name.

**Leave out** data, results and passwords. The limit is 20 MB, compressed. Links aren't allowed, and files in Git LFS or submodules don't come along.

**One repository or several?** Each has a `name`, and a team can have many. A release changes only the jobs and apps of its own name. Put jobs that follow each other in the same one, so they change together.

### Lock the packages

A job usually runs with the packages of its pack. Those change when the platform does. To decide that yourselves, put a [Pixi project](projects.md) in the repository, and name its folder:

```toml
[jobs.score]
file = "jobs/score.py"
pack = "data-science"
project = "models"  # holds pixi.toml and pixi.lock; "." is the top of the repository
```

Then the job runs with exactly the versions in `pixi.lock`, in every environment, for as long as you like. Going back to an earlier release brings back its packages too.

1. In DEV, make a project with [`new_project`](projects.md#make-a-project), and try your code in it.
2. Copy its `pixi.toml` and `pixi.lock` into the repository. Leave out `.pixi`.
3. To change a package later, run `pixi add` or `pixi update` there, and commit both files. If they don't match, the job fails and says so. It never picks other versions by itself.

A lock file that was made on your own computer works too, if it uses sources that the platform offers. For example, it can name conda-forge's public address, and the job still gets the packages through the [package gateway](package-sources.md).

- **`pack` is still needed.** It gives the job a place to start. Its packages can't be imported.
- **Add `ipykernel`** for a notebook, and `statsforge-sas` to use `lib()`. `new_project` adds both.
- **Each run installs the packages first,** because it starts in an empty container. That adds time, so keep projects small.
- **Keep `statsforge-sas` up to date.** The [data gateway](processes-and-ports.md#processes) belongs to the platform, and an old copy may not fit a newer one. If the versions differ, the job's log says so. After a platform upgrade, update it, and test in SIT first.
- **Security fixes are now your job.** A newer pack doesn't change a locked project.
- **Several jobs can share a project,** and one repository can have several.

A release is refused if its lock file uses a source that the environment doesn't have, or one that needs a person's own token. So use the same [source names and gateway address](#what-should-differ-and-what-shouldnt) everywhere.

### Work in DEV

1. [Clone the repository](git.md) into `home` in DEV's JupyterLab.
2. Write and try things there. `jobs.create` makes a job by hand, if you want to see it run by itself. Delete it before a release brings one of the same name.
3. Clear what notebooks show before you commit them. Tables in a saved notebook are data, and Git never forgets.
4. Run `statsforge release check` on your own computer, or let the pipeline do it. It finds the usual mistakes without asking anyone.
5. Commit, push and open a pull request.

SIT, UAT and PROD never need Git, because the pipeline does the work there.

### Review

Your Git server decides who has to approve. For work that reaches production, require at least one approval from someone other than the author, and don't let anyone push to the main branch directly.

Someone who reviews should look at `statsforge-jobs.toml` first. It says when things run, and what differs in PROD.

### The pipeline

Every pipeline does the same:

| Step | Command | Why |
| --- | --- | --- |
| Check | `statsforge release check`, and your own tests | Finds mistakes in the pull request |
| SIT | `statsforge release push <team> --to sit` | |
| Test in SIT | `statsforge job run <team> <job>` | Fails the pipeline if a job fails with real settings |
| UAT | `statsforge release push <team> --to uat` | After someone allows it |
| PROD | `statsforge release push <team> --to prod` | After someone else allows it |

Each step has these from the environment: `STATSFORGE_URL`, `STATSFORGE_CLIENT_ID`, `STATSFORGE_CLIENT_SECRET`, and `STATSFORGE_TOKEN_URL` if you use it.

- **It sends the commit that is checked out,** and refuses if a file isn't committed. So always use the same commit for every environment. Don't merge into a branch for each one, or PROD gets a commit that nobody tested.
- **It is safe to repeat.** Sending the same commit twice changes nothing.
- **Run one at a time.** Otherwise an older commit could reach PROD after a newer one.
- **`--check` only says what would change.** It's useful right before PROD.
- **`--label v1.4.0`** adds a version for people. The commit is always recorded.
- **`--author`** names the author, if that isn't who wrote the last commit. With a merge commit, Git names whoever merged.

The commands need Python 3.11 and the `statsforge` package, in a version after 0.1.0. The machine that runs them has to reach the web address of each environment. That's often only possible from inside your network, so the examples use your own runners.

#### GitHub Actions

Make an environment in the repository's settings for each of `sit`, `uat` and `prod`, each with its own variables and secret. Give `uat` and `prod` required reviewers.

```yaml
name: Release
on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read

# One at a time and in order, or an older commit could reach production after a newer one.
concurrency:
  group: release-${{ github.ref }}

env:
  TEAM: retail-banking/fraud-analytics
  STATSFORGE_CLIENT_ID: ${{ vars.STATSFORGE_CLIENT_ID }}
  STATSFORGE_CLIENT_SECRET: ${{ secrets.STATSFORGE_CLIENT_SECRET }}
  STATSFORGE_URL: ${{ vars.STATSFORGE_URL }}

jobs:
  check:
    runs-on: [self-hosted, linux]
    steps:
      - uses: actions/checkout@v7
      - run: python -m pip install statsforge pandas pytest
      - run: python -m pytest
        env: { PYTHONPATH: . }
      - run: statsforge release check

  sit:
    needs: check
    if: github.ref == 'refs/heads/main'
    environment: sit # each has its own address, client and secret
    runs-on: [self-hosted, linux]
    steps:
      - uses: actions/checkout@v7
      - run: python -m pip install statsforge
      - run: statsforge release push "$TEAM" --to "$GITHUB_JOB" --label "build-$GITHUB_RUN_NUMBER" --wait 8

  sit-test:
    needs: sit
    environment: sit
    runs-on: [self-hosted, linux]
    steps:
      - run: python -m pip install statsforge
      - run: statsforge job run "$TEAM" load-alerts
      - run: statsforge job run "$TEAM" daily-report

  uat:
    needs: sit-test
    environment: uat # give this one "Required reviewers" in the repository's settings
    runs-on: [self-hosted, linux]
    steps:
      - uses: actions/checkout@v7
      - run: python -m pip install statsforge
      - run: statsforge release push "$TEAM" --to "$GITHUB_JOB" --label "build-$GITHUB_RUN_NUMBER" --wait 8

  prod:
    needs: uat
    environment: prod # and this one, with other people
    runs-on: [self-hosted, linux]
    steps:
      - uses: actions/checkout@v7
      - run: python -m pip install statsforge
      - run: statsforge release push "$TEAM" --to "$GITHUB_JOB" --label "build-$GITHUB_RUN_NUMBER" --wait 8
```

#### GitLab

Set the variables once for each environment, protected and masked. Protect the environments `uat` and `prod`, so only some people can start those steps.

```yaml
stages: [check, sit, sit-test, uat, prod]

default:
  image: python:3.13
  before_script: [python -m pip install statsforge]

variables:
  TEAM: retail-banking/fraud-analytics

check:
  stage: check
  script:
    - python -m pip install pandas pytest
    - PYTHONPATH=. python -m pytest
    - statsforge release check

# STATSFORGE_URL, STATSFORGE_CLIENT_ID and STATSFORGE_CLIENT_SECRET are CI/CD variables, once for each environment.
.send:
  script:
    - statsforge release push "$TEAM" --to "$CI_ENVIRONMENT_NAME" --label "build-$CI_PIPELINE_IID" --wait 8
  resource_group: $CI_ENVIRONMENT_NAME # one at a time; also turn on "Prevent outdated deployment jobs"
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH

sit:
  extends: .send
  stage: sit
  environment: sit

sit-test:
  stage: sit-test
  environment: sit
  script:
    - statsforge job run "$TEAM" load-alerts
    - statsforge job run "$TEAM" daily-report
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH

uat:
  extends: .send
  stage: uat
  environment: uat
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
      when: manual # protect the environment too, so only some people can start it
  allow_failure: false

prod:
  extends: .send
  stage: prod
  environment: prod
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
      when: manual
  allow_failure: false
```

#### Jenkins

```groovy
def TEAM = 'retail-banking/fraud-analytics'

// Each environment has a "username and password" credential, such as statsforge-uat, with the client's ID and secret.
def statsforge(String environment, String command) {
    withCredentials([usernamePassword(credentialsId: "statsforge-${environment}",
                                      usernameVariable: 'STATSFORGE_CLIENT_ID',
                                      passwordVariable: 'STATSFORGE_CLIENT_SECRET')]) {
        withEnv(["STATSFORGE_URL=https://statsforge-${environment}.example.com"]) {
            sh ". .venv/bin/activate && statsforge ${command}"
        }
    }
}

pipeline {
    agent { label 'linux' }
    options { disableConcurrentBuilds() }
    stages {
        stage('Check') {
            steps {
                sh 'python3 -m venv .venv && . .venv/bin/activate && pip install statsforge pandas pytest'
                sh '. .venv/bin/activate && PYTHONPATH=. python -m pytest'
                sh '. .venv/bin/activate && statsforge release check'
            }
        }
        stage('SIT') {
            when { branch 'main' }
            steps {
                statsforge('sit', "release push ${TEAM} --to sit --label build-${BUILD_NUMBER} --wait 8")
                statsforge('sit', "job run ${TEAM} load-alerts")
                statsforge('sit', "job run ${TEAM} daily-report")
            }
        }
        stage('UAT') {
            when { branch 'main' }
            input { message 'Send this to UAT?'; submitter 'fraud-testers' }
            steps { statsforge('uat', "release push ${TEAM} --to uat --label build-${BUILD_NUMBER} --wait 8") }
        }
        stage('PROD') {
            when { branch 'main' }
            input { message 'Send this to PROD?'; submitter 'fraud-release-managers' }
            steps { statsforge('prod', "release push ${TEAM} --to prod --label build-${BUILD_NUMBER} --wait 8") }
        }
    }
}
```

**Other tools** need only a way to run a command and to keep a secret. If yours can't install Python packages, the [web calls](#without-the-command) do the same.

### Approve in Statsforge

With `release_approval = true`, a release waits until a member of the team approves it there. That is in addition to your Git server and your pipeline. It also waits if the job account can see data that the pipeline's client can't, because of a data rule.

```python
from statsforge_sas import jobs

jobs.releases()  # the newest first
release = jobs.look_at_release("3f2a9c...")
release  # its commit, its author, and which jobs it adds, changes and removes
release.save("home/look")  # every file, to read or compare
jobs.approve_release(release)
```

- **The author can't approve it.** Statsforge compares the person's sign-in name with the author's email in Git, up to the `@`, and with the account that they [connected for Git](git.md), if this environment has that. If neither matches, pass `--author`, and rely on your Git server for this rule.
- **`jobs.reject_release(id)`** turns it down.
- **A newer release replaces one that waits.**
- **`--wait 8`** lets the pipeline wait up to eight hours. It then says whether the release was approved.

### What happens to jobs

| When a release arrives | |
| --- | --- |
| All of its jobs change together | Or none do, if anything is wrong. A chain is never half old and half new. |
| A job runs at that moment | It finishes with the old version |
| A run waits for its turn, or for another try | It gets the new version |
| A job was due at that moment | It still runs |
| Someone had paused a job | It stays paused |
| The release no longer has a job | The job is removed. Its earlier runs stay for 90 days. |
| A job of that name was made by hand, or by another release | The release is refused, and says so |

`jobs.runs()` shows which release each run used, such as `fraud-reports 12 (a1b2c3d)`. So you can always find the code behind a result.

### Go back

From a notebook, as a member of the team:

```python
jobs.rollback("fraud-reports")  # the one before
jobs.rollback("fraud-reports", 11)  # or a certain one
```

Or from the pipeline:

```
statsforge release rollback retail-banking/fraud-analytics fraud-reports
```

It takes a few seconds, and nobody has to approve it, because that release was allowed before. Jobs and the `releases` folder both go back.

- **It doesn't undo what jobs did.** Tables and files stay as they are. To correct a table, run the job again with [`jobs.rerun`](jobs.md#when-one-of-them-fails), or restore it from a [backup](backup.md).
- **Undo the change in Git too.** Otherwise the next release brings it back.
- **The last 20 releases of each name are kept.**

### An urgent fix

1. **Go back first,** if the release before worked. That's the fastest way to safety.
2. If it can't wait and going back doesn't help, copy the file from `releases` to `home`, correct it there, and run it by hand. It then runs as you, with your access. Save to a new table, so others can check it.
3. Make the same change in Git, on a branch from the commit that is in PROD.
4. Send it through the same pipeline, with the same approvals. Shorten the waiting, but don't skip a step.

If someone changed something directly in PROD's database or team folder, write it down. A release doesn't know about it.

### Without the command

Everything goes through `https://<your address>/hub/api/statsforge/teams/<organization>/<team>`, with the client's ID and secret as HTTP Basic, or a token as `Bearer`:

| Call | What it does |
| --- | --- |
| `POST /releases` | Sends one. The body holds `environment`, `commit`, `author`, `version`, `source`, and `bundle`: the output of `git archive --format=tar.gz HEAD`, in base64. With `"check": true` it only says what would change. |
| `GET /releases/<id>` | Its `state`: `waiting`, `live`, `rejected`, `outdated` or `replaced` |
| `POST /releases/<name>/rollback` | Goes back. The body can hold `number`. |

### Packages with known vulnerabilities

Statsforge looks up the packages that a release brings, and warns about vulnerabilities that attackers are known to use. An environment such as PROD can refuse the release instead. See [packages and vulnerabilities](sboms.md#releases).

## Part 3: The platform itself

Your [platform folder](install.md) is a repository too. It holds `pixi.toml`, `pixi.lock`, the packs, the `Containerfile`, and one settings file for each environment:

```
my-platform/
  pixi.toml, pixi.lock
  packs/
  Containerfile
  settings/
    dev.toml  sit.toml  uat.toml  prod.toml
  chart/      your own Helm chart or manifests
```

### Build once

Build one image for each commit, and send that same image everywhere. Never build it again for PROD, because a new build can hold something new.

```
pixi lock --check
pixi exec pixi-sbom --environment app --output app.cdx.json
podman build -t registry.example.com/statsforge:$COMMIT .
podman push registry.example.com/statsforge:$COMMIT
```

Deploy it by its digest, such as `statsforge@sha256:...`. A tag can be moved, and a digest can't.

### For each environment

| Step | What to run |
| --- | --- |
| 1. Check the settings, without a cluster | `python -m statsforge_hub.check`, in the new image, with that environment's settings |
| 2. Check the secrets and connections there | The Job in [`deploy/k8s/jobs/check.yaml`](../../deploy/k8s/jobs/check.yaml). It also signs in as each team's job account. |
| 3. Deploy | However your chart does it. Jobs and sessions that are running carry on. |
| 4. Try it | Sign in, start a session, read a table, and `statsforge job run` a small job |
| 5. Watch it for a while | Then go on to the next environment |

[Upgrade, and go back](upgrade.md) has the details of steps 1 to 3, and how to return to the version before.

**Check all four settings files in every pull request.** Step 1 needs no secrets, so a mistake in `prod.toml` shows up weeks before anyone deploys it.

### Change a pack

Most jobs run with the pack from the platform's image. So a new version of pandas reaches them with the platform, not with the team's release. Jobs that [lock their packages](#lock-the-packages) don't change.

1. Change the pack, and raise the `version` in its `pack.toml`.
2. Deploy to DEV and SIT.
3. Have teams run their jobs in SIT. The step after `release push --to sit` does that, so running their pipelines again is enough.
4. Go on to UAT and PROD.

For a big change, add a second pack beside the first, such as `data-science-2027`. Teams then move one job at a time, by changing `pack` in their own repository. Remove the old one when nobody uses it.

### The order

- **Something new for teams,** such as a pack, a library or an alert channel: the platform first, then the releases that use it.
- **Something that goes away:** the releases that stop using it first, then the platform.

A release that names a pack, a library's channel or a job that isn't there is refused, and nothing changes. A library that is missing shows only when a job runs, so test for that in SIT.

### Settings are code

Change a settings file only through a pull request in the platform's repository, with approval from someone else. It decides who can reach what. That includes adding a team, giving it a `releasers` client, and changing a data rule.

## When something goes wrong

| What you see | Why, and what to do |
| --- | --- |
| `This is 'uat', and the release is meant for 'prod'` | `STATSFORGE_URL` belongs to another environment than `--to`. Nothing was sent. |
| `Sign in with a client ID and secret that this team allows for this.` | The secret is wrong, or the client isn't in the team's `releasers`. The hub's log says which. |
| `This client's entitlements don't let it run jobs for the team.` | The client signs in, but isn't a `member` of the team in this environment |
| `Some files aren't committed` | A step before this one wrote files. Add them to `.gitignore`, or send the release before that step. |
| `The job ... already exists, and was made by someone, by hand` | Delete it with `jobs.delete`. In UAT and PROD, set `releases_only`, so that it doesn't happen again. |
| `The job ... still follows ..., which this release removes` | A job outside this release depends on it. Change that one first. |
| `there is no channel called ...` or `This organization has no pack called ...` | The platform's settings in this environment don't have it. See [the order](#the-order). |
| `project is a folder in the release with a pixi.toml and a pixi.lock` | One of them is missing. Check that `.gitignore` doesn't leave out `pixi.lock`. |
| `isn't a package source here` | The lock file uses a channel or index that this environment doesn't offer. The message lists those that it does. |
| `The packages couldn't be installed, so the job didn't start.` | In the job's log, with Pixi's reason above it. Most often, `pixi.toml` was changed without `pixi.lock`. Run `pixi lock` and commit it. |
| The pipeline waits, then ends with code 5 | Nobody approved the release in time. It still waits, so it can be approved later. |
| It ends with code 3 | Statsforge refused. The line before says why. |
| It ends with code 4 | Statsforge didn't answer for 10 minutes. Check that this machine can reach the address. |
| `releases` shows an older version | It's looked at once a minute. If it stays, start the session again. |
| A job works in SIT and fails in PROD | Compare what differs: the data, the job account's entitlements, `[environments.prod]`, and the image's digest |

Everything is in the [audit records](audit.md): `release.send`, `release.use`, `release.approve`, `release.reject` and `release.rollback`. Each names the release, its commit, and who did it.

## Checklists

### A new environment

- [ ] `hub.environment` and `public_url` are its own
- [ ] Entitlements have a prefix of its own
- [ ] Every password, key and certificate is new
- [ ] Every client at the identity provider is new: for people, for each team's jobs and for each pipeline
- [ ] Libraries have the same names as elsewhere, and point to this environment's data
- [ ] `python -m statsforge_hub.check hub --connect` finds nothing
- [ ] `releases_only` is on, except in DEV
- [ ] Backups are on, and someone has [restored one](backup.md#rehearse-it)
- [ ] Someone gets the alerts

### A new team

- [ ] Its organization, name and libraries are in all four settings files
- [ ] It has a job client and a pipeline client in each environment
- [ ] Its repository requires approval from someone other than the author
- [ ] Its pipeline keeps the secret of each environment apart
- [ ] A small release has gone all the way to PROD, and back again with a rollback

### Before PROD

- [ ] The same commit has run in UAT, and someone from the business looked at the results
- [ ] `release push --to prod --check` shows only the changes that you expect
- [ ] The platform's image is the same as in UAT
- [ ] New packs, libraries, package sources and channels are already there
- [ ] You know what to do if it fails: roll back, and which tables to correct
- [ ] Nothing important is due in the next few minutes

### After PROD

- [ ] `jobs.releases()` shows it as `live`
- [ ] The first run has succeeded, and its results look right
- [ ] Old tables and files that nothing uses anymore are noted for removal
