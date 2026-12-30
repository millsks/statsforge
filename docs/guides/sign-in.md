# Connect your identity provider

Statsforge signs people in with OpenID Connect (OIDC), through PingFederate or another identity provider (IdP). It hasn't been tried with a real PingFederate yet.

```toml
[oidc]
title = "company sign-in"  # shown on the sign-in button
client_id = "statsforge"
server_url = "https://sso.example.com"
```

Put the client secret in the file `oidc-client-secret`. See [Secrets](secrets.md).

## What to ask your IdP team for

- **A client ID and secret** for each environment, such as test and production. Don't share them with another application.
- **This callback address,** registered exactly: `https://<your Statsforge address>/hub/oauth_callback`
- **The scopes** `openid` and `profile`, plus any that your team claims need. Set `scopes` if you need others.
- **How the client may send its secret,** in the request body or in a header
- **Refresh tokens,** and [team claims in the userinfo response](entitlements.md#what-to-ask-your-idp-team)

Teams that [schedule jobs](jobs.md#set-up-a-teams-job-account) each need another client, of a different kind.

## How it finds the addresses

The hub reads `<server_url>/.well-known/openid-configuration`, where most IdPs describe themselves. If yours doesn't, give the three addresses instead of `server_url`:

```toml
authorize_url = "https://sso.example.com/as/authorization.oauth2"
token_url = "https://sso.example.com/as/token.oauth2"
userinfo_url = "https://sso.example.com/idp/userinfo.openid"
```

With `server_url`, any of the three that you set wins over the one it finds. The hub looks once each time it starts, and writes the result to its log. If the IdP is down at that moment, the hub runs anyway and tries again when someone signs in.

Every address needs `https`, except on your own computer.

## How the secret is sent

| `token_auth_method` | The secret goes in |
| --- | --- |
| `client_secret_post` | The request body |
| `client_secret_basic` | An `Authorization` header |
| Left out | The body, unless the IdP's description lists only the header |

## If you use django-allauth

These come from its `openid_connect` provider:

| django-allauth | Statsforge |
| --- | --- |
| `server_url` | `server_url`, with the same value |
| `token_auth_method` | `token_auth_method`, with the same value and the same default |
| `uid_field` | `username_claim` |
| `client_id`, `secret` | Use a separate client, because the callback address is different |

allauth can read claims from the ID token. Statsforge reads them only from userinfo.

## If sign-in fails

| What you see | Likely cause |
| --- | --- |
| "The sign-in service doesn't accept this copy of Statsforge" | A wrong client ID or secret, or the wrong `token_auth_method`. The hub's log says which settings to check. |
| "The sign-in service isn't answering" | The hub can't reach the IdP, or can't use its description. The log says why. |
| A page from the IdP about the redirect address | The callback isn't registered exactly as above |
| 403 from Statsforge | Sign-in worked, but no claim gives access to a team. See [Entitlements](entitlements.md). |

A wrong client secret doesn't stop running sessions. They continue as they do when the IdP is down.

## On your own computer

`pixi run dev` starts a small test IdP with made-up users. It checks the client ID, the secret and the callback address, as a real one does. It has no passwords, and gives no ID tokens or refresh tokens.
