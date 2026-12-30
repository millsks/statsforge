"""Certificates between the parts of Statsforge. tests/test_end_to_end.py tries them in real connections."""

import datetime
import os
import ssl
import subprocess
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("cryptography")

from cryptography import x509
from statsforge_hub import certificates

SETTINGS = SimpleNamespace(
    hub={"spawner": "kubernetes", "public_url": "https://statsforge.example.com"},
    kubernetes={"hub_url": "https://ours:8081"},
    data={"url": "https://ours-data:8082"},
    package_gateway={"url": "https://10.0.0.9:8083"},
)


@pytest.fixture
def made(tmp_path):
    certificates.make(tmp_path / "from")
    certificates.issue(SETTINGS, tmp_path / "from", tmp_path / "to", "analytics")
    return tmp_path


def read(path):
    return x509.load_pem_x509_certificate(path.read_bytes())


def names(certificate):
    listed = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return {*listed.get_values_for_type(x509.DNSName), *map(str, listed.get_values_for_type(x509.IPAddress))}


def connects(server, client, host):
    """A whole handshake in memory. Raises if either side refuses the other."""
    there, back = ssl.MemoryBIO(), ssl.MemoryBIO()
    ends = [server.wrap_bio(there, back, server_side=True), client.wrap_bio(back, there, server_hostname=host)]
    for _ in range(6):
        for end in ends:
            try:
                end.do_handshake()
            except ssl.SSLWantReadError:
                pass
    return ends[1].getpeercert()


def test_each_part_has_the_names_others_use(made):
    here = {"127.0.0.1", "::1", "localhost"}
    parts = made / "to"
    assert names(read(parts / "hub/tls.crt")) == here | {"ours"}
    assert names(read(parts / "gateway/tls.crt")) == here | {"ours-data"}
    assert names(read(parts / "packages/tls.crt")) == here | {"10.0.0.9"}
    # The last three are what a Route or Ingress may check.
    full = {"ours.analytics.svc", "ours.analytics.svc.cluster.local", "statsforge.example.com"}
    assert names(read(parts / "proxy/web.crt")) == here | {"ours"} | full


def test_only_the_hub_can_sign_and_only_for_sessions(made):
    keys = {str(file.relative_to(made / "to")) for file in made.glob("to/*/*ca.key")}
    assert {key.replace(os.sep, "/") for key in keys} == {"hub/session-ca.key"}
    if sys.platform != "win32":
        assert {file.stat().st_mode & 0o777 for file in made.rglob("*") if file.is_file()} == {0o600}


def test_parts_trust_the_application_and_not_sessions(made):
    gateway, hub = made / "to/gateway", made / "to/hub"
    server = certificates.server_context(gateway)
    assert connects(server, certificates.client_context(hub), "ours-data")
    with pytest.raises(ssl.SSLCertVerificationError, match="mismatch"):
        connects(server, certificates.client_context(hub), "elsewhere")

    # A session's certificate can't be used to pose as a gateway.
    text = certificates.for_session(hub, "session ana", ["ours-data"])
    (made / "session.pem").write_text(text)
    posing = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    posing.load_cert_chain(made / "session.pem")
    with pytest.raises(ssl.SSLCertVerificationError):
        connects(posing, certificates.client_context(gateway), "ours-data")


def test_a_company_can_use_its_own_web_certificate(made):
    own = made / "own"
    own.mkdir()
    for end in ("crt", "key"):
        (own / f"tls.{end}").write_bytes((made / f"to/gateway/tls.{end}").read_bytes())
    certificates.issue(SETTINGS, made / "from", made / "again", web=own)
    assert (made / "again/proxy/web.crt").read_bytes() == (own / "tls.crt").read_bytes()
    assert names(read(made / "again/proxy/tls.crt")) == {"127.0.0.1", "::1", "localhost"}
    (own / "tls.key").unlink()
    with pytest.raises(certificates.CertificateError, match="web port"):
        certificates.issue(SETTINGS, made / "from", made / "again", web=own)


def test_nothing_is_replaced_by_mistake(made):
    before = (made / "from/session-ca.key").read_bytes()
    with pytest.raises(certificates.CertificateError, match="already exists"):
        certificates.make(made / "from")
    assert (made / "from/session-ca.key").read_bytes() == before


def test_unusable_authorities_are_explained(made, monkeypatch):
    (made / "from/session-ca.key").write_bytes((made / "from/application-ca.key").read_bytes())
    with pytest.raises(certificates.CertificateError, match="doesn't belong"):
        certificates.Authority(made / "from", "session-ca")
    with pytest.raises(certificates.CertificateError, match="can't be read"):
        certificates.Authority(made / "nowhere", "session-ca")
    later = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=11 * 365)
    monkeypatch.setattr(certificates, "_now", lambda: later)
    with pytest.raises(certificates.CertificateError, match="expired"):
        certificates.Authority(made / "from", "application-ca")


def test_a_restart_that_is_due_is_in_the_log(made, monkeypatch, caplog):
    certificates.for_session(made / "to/hub", "session ana", ["x"])
    assert not caplog.records
    later = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=certificates.DAYS - 10)
    monkeypatch.setattr(certificates, "_now", lambda: later)
    certificates.for_session(made / "to/hub", "session ana", ["x"])
    assert "Restart it" in caplog.text


def test_a_deployment_cannot_leave_encryption_out(monkeypatch, tmp_path):
    monkeypatch.delenv("STATSFORGE_CERTIFICATES", raising=False)
    with pytest.raises(certificates.CertificateError, match="STATSFORGE_CERTIFICATES"):
        certificates.in_use(SETTINGS)
    local = SimpleNamespace(hub={}, kubernetes={}, data={"url": "http://127.0.0.1:8082"}, package_gateway={})
    assert certificates.in_use(local) is None
    monkeypatch.setenv("STATSFORGE_CERTIFICATES", str(tmp_path))
    assert certificates.in_use(SETTINGS) == tmp_path
    with pytest.raises(certificates.CertificateError, match=r"data\.url"):
        certificates.in_use(local)


def test_the_command(tmp_path):
    command = [sys.executable, "-m", "statsforge_hub.certificates", "make", str(tmp_path / "new")]
    assert "Keep the .key files secret" in subprocess.run(command, capture_output=True, text=True, check=True).stdout
    again = subprocess.run(command, capture_output=True, text=True)
    assert again.returncode == 1 and "already exists" in again.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="JupyterHub doesn't run on Windows")
def test_jupyterhub_can_use_a_read_only_folder(made, monkeypatch):
    pytest.importorskip("certipy")
    monkeypatch.setattr(os, "chmod", _refuse(os.chmod, made / "to"))
    config = SimpleNamespace(JupyterHub=SimpleNamespace())
    certificates.give_to_jupyterhub(config, made / "to/hub", made / "store")
    from certipy import Certipy

    bundles = Certipy(store_dir=str(made / "store")).trust_from_graph({"notebooks-ca": ["hub-ca"], "hub-ca": []})
    trusted = open(bundles["notebooks-ca"]).read()
    assert (made / "from/application-ca.crt").read_text().strip() in trusted
    assert (made / "from/session-ca.crt").read_text().strip() not in trusted


def _refuse(real, folder):
    def chmod(path, *arguments, **options):
        if str(path).startswith(str(folder)):
            raise OSError(30, "Read-only file system", str(path))
        return real(path, *arguments, **options)

    return chmod
