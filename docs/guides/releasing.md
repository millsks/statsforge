# Releasing

One workflow prepares a release, and a second publishes the `statsforge` package to PyPI once you approve it. For now it holds the SAS program scanner. The rest of the platform isn't published.

## Set up once

Someone with a PyPI account and admin access to the repository does this.

1. On GitHub, open **Settings**, then **Environments**, and create one called `pypi`. Add yourself as a required reviewer, so nothing is published until you approve it. Under deployment branches and tags, allow only tags that match `v*`.
2. On PyPI, open [Publishing](https://pypi.org/manage/account/publishing/) and add a pending publisher for GitHub:

   | Field | Value |
   | --- | --- |
   | PyPI project name | `statsforge` |
   | Owner | `millsks` |
   | Repository name | `statsforge` |
   | Workflow name | `publish.yml` |
   | Environment name | `pypi` |

   GitHub proves to PyPI which workflow is asking, so there is no password or token to store. The first release claims the name.

3. The release commit goes straight to `main`, which the branch rule only allows for the release GitHub App. Install that app on this repository with write access to its contents, and keep it on the rule's bypass list. Then open **Settings**, then **Secrets and variables**, then **Actions**, and add these to the repository:

   | Name | Kind | Value |
   | --- | --- | --- |
   | `APP_CLIENT_ID` | Variable | The app's client ID, from its settings page |
   | `APP_PRIVATE_KEY` | Secret | The app's private key, the whole `.pem` file |

## Release a version

1. On GitHub, open **Actions**, then **Release**, and choose **Run workflow**. Enter a version such as `0.2.0`, or leave it blank to raise the last number.
2. When the Publish run starts, open it and approve it.

The Release workflow does the rest:

1. It checks that CI passed on the newest commit on `main`.
2. It sets the version and adds a section to `CHANGELOG.md`, made by [git-cliff](https://git-cliff.org) from the commit messages since the last release.
3. It builds the package, installs it in an empty environment and scans the examples.
4. It commits that as `chore(release): v0.2.0`, and pushes the commit and the tag to `main` together.

The tag starts the Publish workflow, which builds the package again and waits for your approval. Nothing is pushed if a step fails.

To see what a release would look like, run `pixi run prepare-release` in a clean clone. It changes files but doesn't commit or push.

**PyPI never lets a version be replaced.** If one is wrong, yank it there and release the next number.

## conda-forge

The first version needs a recipe in [staged-recipes](https://conda-forge.org/docs/maintainer/adding_pkgs), which downloads the source file from PyPI. After that, conda-forge's bot opens a pull request for each new version.
