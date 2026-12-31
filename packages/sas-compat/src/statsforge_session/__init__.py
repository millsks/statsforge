"""Put a session's certificate in files, then start JupyterLab.

    python -m statsforge_session jupyterhub-singleuser ...

It's a package of its own, so starting a session doesn't load pandas twice. It uses only Python itself.
"""

import os
import ssl
from pathlib import Path

CERTIFICATE = "STATSFORGE_SESSION_CERTIFICATE"
# Where Linux distributions keep the authorities that a computer trusts, including a company's own.
SYSTEM = ("/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/certs/ca-certificates.crt")


def prepare(environment) -> dict[str, str]:
    """Write the files, and return the environment that JupyterLab should have."""
    environment = dict(environment)
    # Taken out, so that notebooks and the programs they start don't inherit the key.
    given = environment.pop(CERTIFICATE, "")
    if not given:
        return environment
    folder = Path(environment["RATTLER_AUTH_FILE"]).with_suffix(".tls")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    certificate, key, authority = _parts(given)

    def write(name, content):
        path = folder / name
        path.unlink(missing_ok=True)
        path.touch(mode=0o600)
        path.write_text(content)
        return str(path)

    own = write("application-ca.crt", authority)
    environment |= {
        "JUPYTERHUB_SSL_CERTFILE": write("tls.crt", certificate),
        "JUPYTERHUB_SSL_KEYFILE": write("tls.key", key),
        "JUPYTERHUB_SSL_CLIENT_CA": own,
        "STATSFORGE_CA": own,
        # Pixi reads this one. It replaces the usual authorities, so they have to be in it too.
        "SSL_CERT_FILE": write("trusted.crt", "\n".join([*_usual(environment), authority])),
    }
    return environment


def _parts(given: str) -> list[str]:
    parts = [part + "-----\n" for part in given.split("-----\n") if part.strip()]
    pairs = ["".join(parts[start : start + 2]) for start in range(0, len(parts), 2)]
    if len(pairs) != 3:
        raise SystemExit(f"{CERTIFICATE} should hold a certificate, a key and an authority.")
    return pairs


def _usual(environment) -> list[str]:
    chosen = environment.get("SSL_CERT_FILE")
    places = [chosen] if chosen else [ssl.get_default_verify_paths().cafile, *SYSTEM]
    return [Path(place).read_text() for place in places if place and Path(place).is_file()]


def main(command: list[str]):
    from . import logs  # not before, because it is also a program of its own

    command = logs.command(command, os.environ)
    os.execvpe(command[0], command, prepare(os.environ))  # noqa: S606
