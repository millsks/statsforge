# Logs

For the people who run Statsforge, and for whoever collects its logs.

## Text or JSON

| Where | Format |
| --- | --- |
| A copy on your own computer, with `pixi run dev` | Plain text, for you to read |
| Everywhere else, such as Kubernetes and OpenShift | JSON, one line for each message |

To choose it yourself, in `statsforge.toml`:

```toml
[logs]
format = "text"  # or "json"
```

It applies to every part: the hub, the proxy, both gateways, sessions, and the container that makes certificates. All of them write to their container's normal output. Statsforge connects to no logging system, so your own collector takes the lines from there.

## What a line looks like

The fields follow [OpenTelemetry's log data model](https://opentelemetry.io/docs/specs/otel/logs/data-model/), like those of the [audit records](audit.md). It is a single line, and is spread out here:

```json
{
  "timestamp": "2026-12-31T14:11:02.481Z",
  "severity_text": "ERROR",
  "severity_number": 17,
  "body": "The data rules couldn't be checked",
  "scope": { "name": "statsforge.gateway" },
  "resource": {
    "service.namespace": "statsforge",
    "service.name": "data-gateway",
    "service.version": "0.1.0",
    "service.instance.id": "statsforge-7d9f-1-1798726262",
    "deployment.environment.name": "prod",
    "host.name": "statsforge-7d9f"
  },
  "attributes": {
    "code.file.path": "/app/.../server.py",
    "code.line.number": 251,
    "exception.type": "OperationalError",
    "exception.message": "connection refused",
    "exception.stacktrace": "Traceback (most recent call last): ..."
  }
}
```

| Field | Meaning |
| --- | --- |
| `severity_text` | `DEBUG`, `INFO`, `WARN`, `ERROR` or `FATAL` |
| `scope.name` | Which part of the program wrote it, such as `JupyterHub`. `statsforge.audit` marks an audit record. |
| `service.name` | `hub`, `proxy`, `data-gateway`, `package-gateway`, `session` or `certificates` |
| `trace_id`, `span_id` | Which request it belongs to, if it is known. The audit records of that request have the same. |
| `exception.*` | An error with all of its details, in one line |

Lines from a session also have `user.name` and `statsforge.team`, and `statsforge.session` if it has a name.

## Collect them

One rule is enough for all containers: read each line as JSON, take the time from `timestamp`, and the severity from `severity_text`. To send audit records somewhere else, pick those where `scope.name` is `statsforge.audit`.

This hasn't been tried with a real Splunk or with OpenShift's own log collector.

## Know the limits

- **Some lines can still be text:** an error in the settings file itself, and the last words of a program that the system kills.
- **In a session,** notebook kernels and other programs write text. Each of their lines becomes a line of JSON, so a longer message is several lines.
- **Commands that you run** answer in plain text, such as `python -m statsforge_hub.check`.
- **The proxy** can write only text, so Statsforge starts it through `python -m statsforge_hub.logs proxy`, which turns each line into JSON. If your chart starts the proxy directly, that still works, and its lines are text.
- **A line can hold addresses and names** of people, tables and sessions. It never holds passwords or tokens on purpose, but treat logs as confidential.
