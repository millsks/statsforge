# Releasing

One workflow prepares a release, and starts a second, which publishes all five packages to PyPI. They always have the same version.

**The next release waits until every package can go out together**, on both PyPI and conda-forge. Only the `statsforge` command is out so far, as 0.1.0.

| Package | What it is | Environment on GitHub |
| --- | --- | --- |
| `statsforge` | The command, which scans and drafts programs and sets up a platform | `pypi` |
| `statsforge-sas` | The library that people use in Python | `pypi-sas` |
| `statsforge-hub` | Sign-in, access and launch rules | `pypi-hub` |
| `statsforge-gateway` | The data and package gateways | `pypi-gateway` |
| `statsforge-spawners` | Starts sessions as processes or pods | `pypi-spawners` |

## Set up once

Someone with a PyPI account and admin access to the repository does this.

1. On GitHub, open **Settings**, then **Environments**, and create each environment in the table. Under deployment branches and tags, allow only tags that match `v*`, so that nothing else can be published. Once other people can push to the repository, add a required reviewer to each one too. Every release then waits for approval.
2. On PyPI, open [Publishing](https://pypi.org/manage/account/publishing/) and add a pending publisher for each package that isn't there yet. For example:

   | Field | Value |
   | --- | --- |
   | PyPI project name | `statsforge-hub` |
   | Owner | `millsks` |
   | Repository name | `statsforge` |
   | Workflow name | `publish.yml` |
   | Environment name | `pypi-hub` |

   GitHub proves to PyPI which workflow is asking, so there is no password or token to store. **A pending publisher doesn't hold the name.** The first release claims it, and until then somebody else could.

   **PyPI allows three pending publishers at once.** For the first release of all five, leave out `statsforge-spawners`, because nothing depends on it. You add it [on the day](#release-a-version).

   Each package has its own environment because people report that PyPI refuses a second pending publisher with the same details.

3. The release commit goes straight to `main`, which the branch rule only allows for the release GitHub App. Install that app on this repository with write access to its contents, and keep it on the rule's bypass list. Then open **Settings**, then **Secrets and variables**, then **Actions**, and add these to the repository:

   | Name | Kind | Value |
   | --- | --- | --- |
   | `APP_CLIENT_ID` | Variable | The app's client ID, from its settings page |
   | `APP_PRIVATE_KEY` | Secret | The app's private key, the whole `.pem` file |

## Release a version

On GitHub, open **Actions**, then **Release**, and choose **Run workflow**. Enter a version such as `0.2.0`, or leave it blank to raise the last number. **This publishes to PyPI without asking again.**

Then get the packages onto [conda-forge](#conda-forge), which builds from the tag.

If one package fails, open the Publish run, fix the cause and choose **Re-run failed jobs**. The others are already published, and stay as they are.

**The first time,** `statsforge-spawners` fails, because PyPI doesn't know it yet. Once the other packages are there, add its pending publisher and re-run the failed job.

The Release workflow does the rest:

1. It checks that CI passed on the newest commit on `main`.
2. It sets the version of every package and adds a section to `CHANGELOG.md`, made by [git-cliff](https://git-cliff.org) from the commit messages since the last release.
3. It builds the packages. In an empty environment, it scans the examples with the command. In another, it installs all five together, imports each one and reads a SAS file.
4. It commits that as `chore(release): v0.2.0`, and pushes the commit and the tag to `main` together.

The tag starts the Publish workflow, which builds and tries the packages again, and then publishes them. Nothing is pushed if a step fails.

To see what a release would look like, run `pixi run prepare-release` in a clean clone. It changes files but doesn't commit or push.

**PyPI never lets a version be replaced.** If one is wrong, yank it there and release the next number.

## conda-forge

The first `statsforge` recipe goes through [staged-recipes](https://conda-forge.org/docs/maintainer/adding_pkgs), and builds only that package. That [pull request](https://github.com/conda-forge/staged-recipes/pull/36429) goes ahead without waiting for the others, because it gives the project its feedstock. After that, one recipe there can build all five packages from the source on GitHub:

1. Check out the release's tag, and run `pixi run -q conda-recipe v0.2.0 > recipe.yaml`. It takes names, versions and dependencies from each package's `pyproject.toml`.
2. Ask conda-forge to allow the four new names on the feedstock, with an [admin request](https://github.com/conda-forge/admin-requests).
3. Open a pull request on the feedstock with that recipe.

After that, conda-forge's bot opens a pull request for each new version. It raises the version and the checksum, and nothing else. **If a release adds or changes a dependency, make the recipe again** and put it in the bot's pull request. The recipe's own tests fail if a dependency is missing.

To merge the bot's pull requests by themselves once their tests pass, add this to `conda-forge.yml` in the feedstock:

```yaml
bot:
  automerge: true
```

Wait with that until the recipe there builds all five packages.

CI builds the same packages from every pull request, installs a whole platform from them in an empty folder, and uses it.
