# Encrypt connections

On Kubernetes, every connection between the parts of Statsforge uses TLS. You make two signing authorities once. Statsforge makes everything else itself, each time it starts.

It uses files and nothing that belongs to a certain cluster, so the same thing works on Kubernetes, OpenShift and a single server.

## Set it up

In your platform folder:

```
pixi run python -m statsforge_hub.certificates make authorities
kubectl create secret generic statsforge-certificates --from-file=authorities
```

Put the four files in your vault, then delete the folder. **Whoever has the `.key` files can pose as any part of Statsforge,** so treat them like a password.

| File | Signs certificates for | Who can read its key |
| --- | --- | --- |
| `application-ca` | The proxy, the hub and both gateways | Only the container that runs before the others start |
| `session-ca` | Sessions | That container and the hub |

## What is encrypted

| Connection | Port | How each side is sure of the other |
| --- | --- | --- |
| Route or Ingress to the proxy | 8000 | The Route checks the proxy's certificate, if you tell it to. People sign in. |
| Proxy to the hub | 8081 | Both show a certificate |
| Hub to the proxy's control port | 8001 | Both show a certificate, and the hub sends a token |
| Proxy and hub to a session | 8888 | Both show a certificate |
| Session to the hub | 8081 | Both show a certificate, and the session sends its token |
| Session to a gateway | 8082, 8083 | The gateway shows a certificate. The session sends its token. |
| Gateways to the hub | 8081 | Both show a certificate, and the gateway sends a token |
| Hub and gateway to PostgreSQL | 5432 | See [PostgreSQL](#postgresql) |

The gateways don't ask for a certificate, because Pixi can't show one. A session's token says more anyway: which person and team it belongs to, and whether they still have access.

Sessions trust only the application's authority. So a session's certificate can't open another session, or pose as the hub or a gateway.

Each session gets a new certificate when it starts, and a name such as `fraud-analytics-1a2b3c4d5e6f.statsforge-sessions` for it to hold. The hub passes the certificate the same way as the session's token. It needs no right to create Secrets.

## The Route or Ingress

The web port speaks HTTPS too, so whatever is in front of it has to encrypt again.

**OpenShift:** use a Route with `termination: reencrypt`. Put the content of `application-ca.crt` in `destinationCACertificate`.

**An Ingress:** tell it that the backend uses HTTPS. For ingress-nginx, that is the annotation `nginx.ingress.kubernetes.io/backend-protocol: HTTPS`. It doesn't check the certificate unless you also turn that on.

**To use your own certificate there,** create a Secret called `statsforge-web` with the keys `tls.crt` and `tls.key`, then restart. These can make one:

- **OpenShift:** the annotation `service.beta.openshift.io/serving-cert-secret-name: statsforge-web` on the `statsforge` Service. The Route then needs no `destinationCACertificate`.
- **cert-manager:** a `Certificate` with `secretName: statsforge-web`.

Both renew the Secret by themselves, but the proxy reads it only when it starts. Restart Statsforge before the old one expires.

This hasn't been tried on OpenShift yet.

## Renew

| What | Lasts | To renew it |
| --- | --- | --- |
| The application's certificates | 13 months | Restart the application. Every upgrade does that too. |
| A session's certificate | 13 months | Stop the session and start it again |
| The two authorities | 10 years | Replace both, below |

```
kubectl rollout restart deployment/statsforge
```

**Sessions keep running.** They trust the authority, not one certificate. In the last 30 days, the hub's log says that a restart is due each time a session starts.

**To replace the authorities,** make new ones, replace the Secret and restart. Running sessions still trust the old ones, so stop them first. `statsforge check` with the hub's secrets fails when an authority has less than 13 months left.

## PostgreSQL

Your database team turns TLS on at the server. Then use `sslmode=verify-full` in all three addresses. Anything less encrypts without checking that it's really your database.

```toml
database_url = "postgresql://statsforge_hub@db.example.com:5432/statsforge?sslmode=verify-full&sslrootcert=/etc/statsforge/database-ca.crt"
```

`sslrootcert` is the authority that signed the server's certificate. It isn't secret, so it can go in the same ConfigMap as `statsforge.toml`:

```
kubectl create configmap statsforge-settings --from-file=statsforge.toml --from-file=database-ca.crt
```

If a public authority signed it, use `sslrootcert=system` instead.

## On your own computer

`pixi run dev` doesn't encrypt, because nothing leaves your computer. To try it:

```toml
[data]
url = "https://127.0.0.1:8082"

[package_gateway]
url = "https://127.0.0.1:8083"

[dev]
encrypt = true
```

Change those lines where they already exist. The address in your browser stays `http://127.0.0.1:8000`.

[Bare metal](https://github.com/millsks/statsforge/issues/20) isn't built yet. It will use the same files, with encryption on. CI already runs the hub, proxy, gateways and sessions this way without Kubernetes.

## If something goes wrong

| Message | What to do |
| --- | --- |
| `Set STATSFORGE_CERTIFICATES to the folder with this container's certificates` | Your chart leaves out that variable or its volume. See [what a deployment has to provide](deployment.md). |
| `Change data.url to start with https://` | An address in `statsforge.toml` is from before encryption |
| `application-ca.crt can't be read` | The Secret `statsforge-certificates` is missing a key |
| A Route or Ingress answers 502 or 503 | It still talks plain HTTP to the web port, or doesn't trust the certificate |
| A session never becomes ready | The Service `statsforge-sessions` is missing, or something blocks DNS for the application |
| `certificate verify failed` from the database | `sslrootcert` isn't the authority that signed the server's certificate, or the address uses another name than the certificate |
