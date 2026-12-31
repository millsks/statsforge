"""Certificates for connections between the parts of Statsforge.

    python -m statsforge_hub.certificates make <folder>     the two authorities, once for each installation
    python -m statsforge_hub.certificates issue <from> <to>  a certificate for each part, each time it starts

There are two authorities. One signs the application's certificates, and the other signs sessions'. Sessions trust
only the first, so a session can't use its own certificate to open another session or to pose as the application.
"""

import argparse
import datetime
import ipaddress
import logging
import os
import socket
import ssl
from pathlib import Path
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from . import logs
from .settings import Settings, load_settings

FOLDER = "STATSFORGE_CERTIFICATES"
APPLICATION, SESSIONS = "application-ca", "session-ca"
YEARS, DAYS, WARN_DAYS = 10, 397, 30
HERE = ("127.0.0.1", "::1", "localhost")
log = logging.getLogger(__name__)


class CertificateError(Exception):
    pass


def _now():
    return datetime.datetime.now(datetime.UTC)


def _builder(name: str, issuer, key, days: int):
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name[:64])])
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer or subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_now() - datetime.timedelta(minutes=10))  # clocks differ a little
        .not_valid_after(_now() + datetime.timedelta(days=days))
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    )


def _usage(authority: bool):
    names = ("content_commitment", "key_encipherment", "data_encipherment", "key_agreement")
    names += ("encipher_only", "decipher_only")
    signs = {"key_cert_sign": authority, "crl_sign": authority, "digital_signature": not authority}
    return x509.KeyUsage(**dict.fromkeys(names, False), **signs)


def _pem(key) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def _write(path: Path, content: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(content)


def make(folder: Path):
    """The two authorities. Whoever holds their keys can pose as any part of Statsforge."""
    folder = Path(folder)
    for name in (APPLICATION, SESSIONS):
        for end in ("crt", "key"):
            if (folder / f"{name}.{end}").exists():
                raise CertificateError(f"{folder / name}.{end} already exists. Choose another folder.")
    for name in (APPLICATION, SESSIONS):
        key = ec.generate_private_key(ec.SECP256R1())
        built = _builder(f"Statsforge {name}", None, key, YEARS * 365)
        built = built.add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        built = built.add_extension(_usage(authority=True), critical=True)
        _write(folder / f"{name}.key", _pem(key))
        _write(folder / f"{name}.crt", built.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))


class Authority:
    def __init__(self, folder: Path, name: str):
        self.path = Path(folder) / f"{name}.crt"
        try:
            self.pem = self.path.read_bytes()
            self.certificate = x509.load_pem_x509_certificate(self.pem)
            self._key = serialization.load_pem_private_key((Path(folder) / f"{name}.key").read_bytes(), None)
        except OSError as error:
            raise CertificateError(
                f"{error.filename} can't be read: {error.strerror}. See docs/guides/encryption.md."
            ) from None
        except (ValueError, TypeError) as error:
            raise CertificateError(f"{name} in {folder} isn't a certificate and its key: {error}") from None
        if self.certificate.public_key() != self._key.public_key():
            raise CertificateError(f"{name}.key in {folder} doesn't belong to {name}.crt.")
        if days_left(self.certificate) <= 0:
            raise CertificateError(f"{self.path} has expired. See docs/guides/encryption.md.")

    def issue(self, name: str, names) -> tuple[bytes, bytes]:
        """A new certificate and its key, for the addresses that others use to connect."""
        key = ec.generate_private_key(ec.SECP256R1())
        days = min(DAYS, days_left(self.certificate))
        built = _builder(name, self.certificate.subject, key, days)
        built = built.add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        built = built.add_extension(_usage(authority=False), critical=True)
        both = [ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]
        built = built.add_extension(x509.ExtendedKeyUsage(both), critical=False)
        issuer = x509.AuthorityKeyIdentifier.from_issuer_public_key(self._key.public_key())
        built = built.add_extension(issuer, critical=False)
        built = built.add_extension(x509.SubjectAlternativeName([_address(one) for one in names]), critical=False)
        signed = built.sign(self._key, hashes.SHA256())
        return signed.public_bytes(serialization.Encoding.PEM), _pem(key)


def _address(name: str):
    try:
        return x509.IPAddress(ipaddress.ip_address(name))
    except ValueError:
        return x509.DNSName(name)


def days_left(certificate) -> int:
    return (certificate.not_valid_after_utc - _now()).days


def _addresses(settings: Settings) -> dict[str, str]:
    """The address that sessions use for each part."""
    found = {"data.url": settings.data.get("url"), "package_gateway.url": settings.package_gateway.get("url")}
    if settings.hub.get("spawner") == "kubernetes":
        found["kubernetes.hub_url"] = settings.kubernetes.get("hub_url", "https://statsforge")
    return {name: address for name, address in found.items() if address}


def wrong_addresses(settings: Settings) -> list[str]:
    return [name for name, address in _addresses(settings).items() if not address.startswith("https://")]


def in_use(settings: Settings) -> Path | None:
    """This process's folder of certificates, or None when connections aren't encrypted."""
    folder = os.environ.get(FOLDER)
    if not folder:
        if settings.hub.get("spawner") == "kubernetes":
            raise CertificateError(
                f"Set {FOLDER} to the folder with this container's certificates. See docs/guides/encryption.md."
            )
        return None
    if wrong := wrong_addresses(settings):
        raise CertificateError(
            f"Change {' and '.join(wrong)} to start with https://, because connections are encrypted."
        )
    return Path(folder)


def issue(settings: Settings, source: Path, target: Path, namespace: str = "", web: Path | None = None):
    """Give each part a folder with its own certificate and key, and the authorities it should trust.

    ``web`` is a folder with tls.crt and tls.key, for a company that has its own certificate for the web port.
    """
    application, sessions = Authority(source, APPLICATION), Authority(source, SESSIONS)
    hosts = {name: urlsplit(address).hostname for name, address in _addresses(settings).items()}
    service = hosts.get("kubernetes.hub_url")
    names = {
        "proxy": [],
        "hub": [service],
        "gateway": [hosts.get("data.url")],
        "packages": [hosts.get("package_gateway.url")],
    }
    target = Path(target)
    for part, others in names.items():
        certificate, key = application.issue(f"statsforge {part}", _unique([*HERE, *others]))
        _write(target / part / "tls.crt", certificate)
        _write(target / part / "tls.key", key)
        _write(target / part / "application-ca.crt", application.pem)
    for part in ("proxy", "hub"):  # the only two that connect to sessions
        _write(target / part / "all-ca.crt", application.pem + sessions.pem)
    for end in ("crt", "key"):
        _write(target / "hub" / f"{SESSIONS}.{end}", (Path(source) / f"{SESSIONS}.{end}").read_bytes())

    if web and (Path(web) / "tls.crt").exists():
        try:
            certificate, key = ((Path(web) / f"tls.{end}").read_bytes() for end in ("crt", "key"))
        except OSError as error:
            raise CertificateError(f"The web port's own certificate in {web}: {error.strerror}") from None
    else:
        full = [f"{service}.{namespace}.svc", f"{service}.{namespace}.svc.cluster.local"] if namespace else []
        public = urlsplit(settings.hub.get("public_url", "")).hostname
        certificate, key = application.issue("statsforge web", _unique([*HERE, service, *full, public]))
    _write(target / "proxy" / "web.crt", certificate)
    _write(target / "proxy" / "web.key", key)


def _unique(names) -> list[str]:
    return list(dict.fromkeys(name for name in names if name))


def for_session(folder: Path, name: str, hosts) -> str:
    """One session's certificate, its key, and the authority it should trust, as one text."""
    left = days_left(x509.load_pem_x509_certificate((folder / "tls.crt").read_bytes()))
    if left < WARN_DAYS:
        log.warning("The application's certificates expire in %s days. Restart it to get new ones.", left)
    certificate, key = Authority(folder, SESSIONS).issue(name, hosts)
    return (certificate + key + (folder / "application-ca.crt").read_bytes()).decode()


def server_context(folder: Path) -> ssl.SSLContext:
    """For a gateway. It knows callers by their tokens, so it doesn't ask for a certificate."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(folder / "tls.crt", folder / "tls.key")
    return context


def client_context(folder: Path) -> ssl.SSLContext:
    """For connecting to the hub, which does ask for one."""
    context = ssl.create_default_context(cafile=str(folder / "application-ca.crt"))
    context.load_cert_chain(folder / "tls.crt", folder / "tls.key")
    return context


def give_to_jupyterhub(c, folder: Path, store: Path):
    """Turn on JupyterHub's own encryption, with these certificates instead of the ones it would make."""
    from certipy import Certipy

    records = Certipy(store_dir=str(store), remove_existing=True).store
    # It changes the permissions of what it reads, and ours are read-only, so it gets copies. None of these is secret.
    copies = {name: store / f"statsforge-{name}.crt" for name in (APPLICATION, SESSIONS, "tls")}
    for name, copy in copies.items():
        _write(copy, (folder / f"{name}.crt").read_bytes())
    application = {"cert": str(copies[APPLICATION])}
    authorities = {
        **dict.fromkeys(("hub-ca", "proxy-api-ca", "proxy-client-ca", "services-ca"), application),
        "notebooks-ca": {"cert": str(copies[SESSIONS])},
    }
    for name, files in authorities.items():
        records.add_record(name, is_ca=True, files={"key": "", "ca": "", **files})
    own = {"key": str(folder / "tls.key"), "cert": str(copies["tls"]), "ca": application["cert"]}
    # The last two are for a proxy that the hub starts itself.
    for name in ("hub-internal", "proxy-api", "proxy-client"):
        records.add_record(name, files=own)
    c.JupyterHub.internal_ssl = True
    c.JupyterHub.internal_certs_location = str(store)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m statsforge_hub.certificates")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("make").add_argument("folder", type=Path)
    each = actions.add_parser("issue")
    each.add_argument("source", type=Path)
    each.add_argument("target", type=Path)
    each.add_argument("--web", type=Path, help="a folder with your own certificate for the web port")
    args = parser.parse_args(argv)
    try:
        if args.action == "make":
            make(args.folder)
            print(f"Made {APPLICATION} and {SESSIONS} in {args.folder}. Keep the .key files secret.")
        else:
            settings = load_settings(os.environ["STATSFORGE_SETTINGS"])
            logs.setup(settings, "certificates")
            issue(settings, args.source, args.target, os.environ.get("STATSFORGE_NAMESPACE", ""), args.web)
            logs.say(f"Made certificates for {socket.gethostname()}, for up to {DAYS} days")
    except CertificateError as error:
        logs.stop(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
