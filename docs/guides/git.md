# Use Git in JupyterLab

People clone, commit, pull and push from JupyterLab or a terminal, and no session ever holds a password or token for the Git server. That matters because any code in a session could read it.

**What has been tried:** CI clones and pushes with real Git, through the real gateway, on one computer and on a small Kubernetes. The server there is a stand-in that follows GitHub's addresses and answers. It hasn't been tried with the real github.com yet, or with a company's single sign-on.

## For everyone

### Connect your account, once

1. Open **Git** at the top of the Statsforge page, or go to `/hub/git`.
2. Press **Connect**, sign in to GitHub as usual, and allow it.

If your company uses single sign-on, sign in with that first. Otherwise GitHub may hide the company's repositories.

It then works in every session, for every team of yours that uses Git. **Disconnect** on the same page ends it here and at GitHub.

### Work

Use the address from GitHub's website, with `https://` or `git@`. Both work.

| In JupyterLab | In a terminal |
| --- | --- |
| Open `home`, then the Git tab on the left, then **Clone a Repository** | `git clone https://github.com/your-organization/reports` |
| Stage files with **+**, write a message, and press **Commit** | `git add -A && git commit -m "..."` |
| The cloud buttons at the top of the tab | `git pull` and `git push` |

The tab also shows what changed in a notebook, cell by cell.

Make pull requests on GitHub's website. To send work on to other environments, see [Move work from development to production](staging.md).

- **Clone into `home`, not `team`.** Two people working in one copy get in each other's way. A copy in `team` can also hold hooks, which run as whoever uses Git there.
- **Clear what a notebook shows before you commit it:** **Edit**, then **Clear Outputs of All Cells**. Tables in it are data, and Git never forgets.
- **Your commits** get the name and email of the account that you connected. If you hide your email at GitHub, they get the one that GitHub made for that. Choose another with `git config --global user.email`.
- **Readers** of a team can clone and pull, but not push.
- **[Scheduled jobs](jobs.md) can't use Git.** Their code comes with a [release](staging.md).

### When it doesn't work

| Message | What to do |
| --- | --- |
| `Your account isn't connected yet.` or `Your connection has ended.` | Follow the link in the message. A connection that nobody uses ends after about six months. |
| `Your team can use only these here: ...` | The repository belongs to another organization. Ask an administrator, if your team needs it. |
| `There is no such repository, or you can't see it.` | Check the address. If you can open it on the website, an owner may have to install the app for it, or you may have to sign in to your company's single sign-on and connect again. |
| `This repository is public, so nothing can be pushed to it from here.` | Anyone in the world could read it. Use a private one. |
| `One push can hold up to ... MB.` | Take the data out of the commit. If it's already in several, start again from a clean copy. |
| `refusing to allow a GitHub App to create or update workflow` | From GitHub. See [the permissions](#1-register-a-github-app). |
| `Large files (Git LFS) don't work here.` | Not built. Keep large files in a library. |

## For administrators

### How it works

```mermaid
flowchart LR
    person["Browser"] -->|"1. Connect, once"| hub["Hub<br/>keeps the token, encrypted"]
    hub <-->|"2. Get and renew a token"| github["GitHub"]
    session["Session<br/>git push"] -->|"3. With the session's own token"| gateway["Package gateway<br/>checks the team and repository"]
    gateway -->|"4. Whose is it?"| hub
    gateway -->|"5. With the person's token"| github
```

Git in a session goes to the package gateway instead of the server. The gateway checks who is asking, their team and the repository, adds the person's token, and passes the request on. Commits and pushes stay under the person's own name. A session can't ask for the token.

### 1. Register a GitHub App

Each installation needs an app of its own, because the secret belongs to you. On github.com or your own GitHub server, open the settings of your organization or your account, then **Developer settings**, **GitHub Apps** and **New GitHub App**:

| Field | Value |
| --- | --- |
| Name | Anything, such as `Statsforge DEV` |
| Homepage URL | Your Statsforge address |
| Callback URL | Your Statsforge address, followed by `/hub/git/callback` |
| Expire user authorization tokens | On |
| Request user authorization during installation | Off |
| Webhook, Active | Off |
| Repository permissions, Contents | Read and write |
| Repository permissions, Workflows | Read and write, only if people should change files in `.github/workflows` from here |
| Where can this app be installed? | Only on this account |

Leave everything else as it is. GitHub adds read access to Metadata by itself. Then:

1. Note the **client ID**. It isn't secret.
2. Generate a **client secret**. GitHub shows it once.
3. Install the app on your organization, and choose the repositories. **Only select repositories** is safest.

An organization's owner has to install it, or approve it if someone else asks. With an enterprise on github.com, all of this happens on github.com too.

A person's token can do only what both the person and the app may do. So nobody gets more access than they have at GitHub, and repositories without the app can't be reached at all.

### 2. Add it to the settings

```toml
[git_servers.github]
url = "https://github.com"
client_id = "Iv23liEXAMPLE"

[organizations.retail-banking.teams.fraud-analytics]
git.github = ["acme-analytics", "acme-shared/macros"]
```

`git.github` lists what the team may use there: whole organizations, or single repositories. Everything else is refused, even if the person could reach it from their own computer. **This list matters,** because whoever can push somewhere can send data there, and anyone can have an account on github.com.

| Setting of a server | Default | Meaning |
| --- | --- | --- |
| `url` | None | `https://github.com`, or your own server |
| `client_id` | None | Your app's. Leave it out to use [personal tokens](#other-git-servers). |
| `push_limit_mb` | 100 | The most that one push can hold |
| `public_pushes` | `false` | Whether people may push to a repository that everyone in the world can read |

The package gateway needs its `url` too, under `[package_gateway]`.

**In production, leave this out.** SIT, UAT and PROD get their code from releases, so only DEV needs Git.

### 3. Save the secret

It goes with the hub's other [secrets](secrets.md), in a file called `git-<name>-secret`. For the server above, that is `git-github-secret`, a key in the Secret `statsforge-hub`.

### 4. Check it

```
python -m statsforge_hub.check hub --connect
```

This asks GitHub whether it accepts the client ID and secret. It can't see whether the callback URL is right, so connect an account yourself as well.

### The network

| From | To | Port |
| --- | --- | --- |
| Hub | `github.com` and `api.github.com`, or your own server | 443 |
| Package gateway | The same | 443 |

Sessions need no new rule. Both parts use `HTTPS_PROXY` if you set it for their containers. If your enterprise on GitHub accepts only certain addresses, add the one that these requests come from.

### In the log

Each line starts with `audit`. The hub writes `git-connect` and `git-disconnect`. The package gateway writes `git-fetch`, `git-push` and `git-refused`, with the person, their team, the repository, and how much was sent.

### What it does and doesn't protect

- **Data can still leave in a push** to a repository that the team may use. The list, the size limit and the log make that harder and visible, but can't look inside. Git compresses what it sends.
- **Someone who loses access to a team** can't use Git for it anymore, as soon as the hub notices. Their connection stays until they disconnect, it ends by itself, or their GitHub account is closed.
- **The hub's database holds the tokens,** encrypted with `crypt-keys`. If that key is lost, people connect again.
- **`releases` don't need this.** Your pipeline signs in to Git by itself.

### Other Git servers

Without a `client_id`, people make a personal token at the server and save it on the Git page. This suits GitLab, Bitbucket, or a GitHub where nobody can register an app:

```toml
[git_servers.gitlab]
url = "https://gitlab.example.com"
```

- **It can do whatever its owner chose,** so tell people to give it access to repositories only, and a short life.
- **It isn't renewed.** People make a new one when it ends.
- **`public_pushes` isn't checked,** because each kind of server answers that differently.

This has been tried only with the stand-in, not with a real GitLab or Bitbucket.

### Try it on your own computer

`pixi run dev` includes the stand-in, at `http://127.0.0.1:8091`, with a repository for the made-up team Fraud Analytics: `http://127.0.0.1:8091/acme-fraud/reports`. Nothing leaves your computer.

To use the real GitHub instead, register an app under your own account with the callback URL `http://127.0.0.1:8000/hub/git/callback`. Then change `url` and `client_id` in `statsforge.toml`, put your user name in the team's list, and save the client secret in `.dev/secrets/hub/git-github-secret`. Don't commit those changes.
