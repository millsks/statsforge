"""What a session does with its certificate before JupyterLab starts."""

import sys

import pytest
import statsforge_session as session


def pem(kind, text):
    return f"-----BEGIN {kind}-----\n{text}\n-----END {kind}-----\n"


OWN, KEY, AUTHORITY = pem("CERTIFICATE", "own"), pem("PRIVATE KEY", "key"), pem("CERTIFICATE", "authority")


def test_files_replace_the_text(tmp_path):
    usual = tmp_path / "company.crt"
    usual.write_text("the company's own")
    given = {
        "RATTLER_AUTH_FILE": str(tmp_path / "statsforge" / "pixi.json"),
        "SSL_CERT_FILE": str(usual),
        "STATSFORGE_SESSION_CERTIFICATE": OWN + KEY + AUTHORITY,
        "HOME": "/work/home",
    }
    for _ in range(2):  # a session that starts again writes over the last one's files
        found = session.prepare(given)
    assert "STATSFORGE_SESSION_CERTIFICATE" not in found and found["HOME"] == "/work/home"

    def text(name):
        return open(found[name]).read()

    assert (text("JUPYTERHUB_SSL_CERTFILE"), text("JUPYTERHUB_SSL_KEYFILE")) == (OWN, KEY)
    assert text("JUPYTERHUB_SSL_CLIENT_CA") == text("STATSFORGE_CA") == AUTHORITY
    # Pixi still trusts what it trusted before.
    assert "the company's own" in text("SSL_CERT_FILE") and AUTHORITY in text("SSL_CERT_FILE")
    if sys.platform != "win32":
        key = tmp_path / "statsforge" / "pixi.tls" / "tls.key"
        assert key.stat().st_mode & 0o777 == 0o600


def test_nothing_changes_without_a_certificate():
    assert session.prepare({"HOME": "/home/ana"}) == {"HOME": "/home/ana"}


def test_a_cut_off_certificate_stops_the_session(tmp_path):
    with pytest.raises(SystemExit, match="STATSFORGE_SESSION_CERTIFICATE"):
        session.prepare({"RATTLER_AUTH_FILE": str(tmp_path / "x.json"), "STATSFORGE_SESSION_CERTIFICATE": OWN})
