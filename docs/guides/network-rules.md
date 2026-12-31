# Control where Statsforge can connect

On Kubernetes, a session can connect only to Statsforge itself. Code that someone runs can't send team data to an outside site, or reach a system that has nothing to do with their work. An administrator can allow more.

The rules are in [`deploy/k8s/network-policies.yaml`](../../deploy/k8s/network-policies.yaml). They don't exist in `pixi run dev`, where sessions can reach whatever your computer can.

## What a session can reach

| To | Ports | Why |
| --- | --- | --- |
| The application | 8081, 8082, 8083 | The hub, team data and packages |
| The cluster's DNS | 53, and 5353 on OpenShift | Finding the application by name |

Everything else is blocked: the internet, PostgreSQL, the Kubernetes API and other sessions. SAS drives and folders still work, because the node connects to those. Databases, object storage and packages still work, because the gateways fetch them. So does [Git](git.md).

**What people notice:** code that calls an outside address fails with "Connection refused", or waits until it times out. Pixi can take over half a minute to give up. Packages have to come from the [approved sources](package-sources.md).

## Allow something else

Add a rule of your own. Kubernetes adds rules together, so leave the ones from Statsforge as they are.

This lets one team's sessions reach an internal service. Leave out the two lines for the team, and it applies to everyone.

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: fraud-analytics-scoring
spec:
  podSelector:
    matchLabels:
      statsforge.dev/component: session
      statsforge.dev/organization: retail-banking
      statsforge.dev/team: fraud-analytics
  policyTypes: [Egress]
  egress:
    - to:
        - ipBlock: { cidr: 192.0.2.40/32 }
      ports:
        - { port: 443 }
```

It takes effect at once, for running sessions too. People can't change the labels on their session.

**Before you add one, ask what could go out.** Whoever can reach an address can send it anything they can read. A session belongs to one team, so a rule for one team exposes only that team's data.

**Rules take addresses, not names.** If a service's addresses change, use a proxy with a fixed address that allows certain names, and let sessions reach only that. Set `HTTPS_PROXY` for a team in its `team-<organization>--<team>` Secret.

## If sessions can't find the application

Then DNS is somewhere else than the rules expect, and notebooks open but team data and packages don't work. The rules look in the namespaces `kube-system` and `openshift-dns`. To see where yours is:

```
kubectl get pods -A | grep -i dns
```

Some clusters also run a DNS cache on each node, usually at 169.254.20.10. Either way, add a rule like the one above, with port 53 for both `UDP` and `TCP`.

## Check that the rules work

Some clusters accept these rules and don't apply them. That depends on the network plugin. In a terminal in JupyterLab:

```
python -c "import socket; socket.create_connection(('1.1.1.1', 443), timeout=5); print('NOT BLOCKED')"
```

An error is the right answer.

## The application itself

By default, the application can connect anywhere. It runs only Statsforge's own code, and it has to reach your identity provider, PostgreSQL, package repositories, object storage and the Kubernetes API. Their addresses are different in every company, and a wrong one stops sign-in. So limits here are a choice:

| Way | Good to know |
| --- | --- |
| [`optional/app-egress.yaml`](../../deploy/k8s/optional/app-egress.yaml) | Standard Kubernetes. Replace the example addresses with yours. |
| OpenShift's `EgressFirewall` | Accepts names, but covers every pod in the namespace. A cluster administrator has to add it. |

On OpenShift, the two kinds work together: the rules above keep sessions inside, and this keeps the application to known names.

```yaml
apiVersion: k8s.ovn.org/v1
kind: EgressFirewall
metadata:
  name: default # it has to be called this, and there can be only one
spec:
  egress: # the first rule that fits decides
    - type: Allow
      to: { cidrSelector: 192.0.2.0/28 } # the Kubernetes API: oc get ep kubernetes -n default
    - type: Allow
      to: { dnsName: sso.example.com }
    - type: Allow
      to: { dnsName: db.example.com }
    - type: Allow
      to: { dnsName: packages.example.com }
    - type: Deny
      to: { cidrSelector: 0.0.0.0/0 }
```

It limits only what leaves the cluster. [Red Hat's guide](https://docs.redhat.com/en/documentation/openshift_container_platform/latest/html/network_security/egress-firewall) has the details.

## What the rules don't stop

- **DNS.** A session can still look up names, and someone determined can hide small amounts of data in those lookups. Blocking that is up to your DNS servers.
- **Downloads in the browser.** A person who can read data can save it to their computer from JupyterLab.
- **The first moment of a session.** In our test, the network rules took about a tenth of a second to start. JupyterLab takes longer than that to begin.

## What is tested

CI checks on a small cluster that a session can't reach an outside address, the Kubernetes API or PostgreSQL, and that the hub can. It also adds a rule for one team and checks that another team doesn't get it, and runs the application with the optional limits. The `EgressFirewall` and OpenShift's own network haven't been tried.
