"""Mistakes that `python -m statsforge_hub.check` finds before a deployment."""

import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

pytest.importorskip("jupyterhub", reason="JupyterHub doesn't run here")

from statsforge_hub import check

ROOT = Path(__file__).parents[3]
KEY = "ab" * 32


@pytest.fixture
def place(tmp_path, monkeypatch):
    """The example settings for Kubernetes, and a full set of secrets."""
    text = (ROOT / "deploy" / "k8s" / "statsforge.toml").read_text(encoding="utf-8")
    text = text.replace('"/app/packs"', f"'{ROOT / 'packs'}'")
    (tmp_path / "statsforge.toml").write_text(text, encoding="utf-8")
    names = ["hub-database-password", "oidc-client-secret", "crypt-keys", "cookie-secret", "proxy-token"]
    for name in [*names, "gateway-token", "database-read-password", "database-write-password"]:
        (tmp_path / name).write_text(KEY)
    monkeypatch.setenv("STATSFORGE_SETTINGS", str(tmp_path / "statsforge.toml"))
    monkeypatch.setenv("STATSFORGE_SECRETS", str(tmp_path))
    monkeypatch.setenv("STATSFORGE_SOURCE_SECRETS", str(tmp_path / "sources"))
    return tmp_path


def change(place, old, new):
    file = place / "statsforge.toml"
    text = file.read_text(encoding="utf-8")
    changed = re.sub(old, new, text, count=1, flags=re.M)
    assert changed != text
    file.write_text(changed, encoding="utf-8")


def test_good_settings_and_secrets_pass(place, capsys):
    assert check.main([]) == 0
    assert check.main(["hub"]) == 0
    assert "Checked the secret crypt-keys" in capsys.readouterr().out
    assert check.main(["gateway"]) == 0


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (r"^public_url = .*", 'public_url = "http://statsforge.example.com"', "https://"),
        (r"^\[hub\]", "[hub]\nallow_insecure_local_sessions = true", "only for development"),
        (r"^client_id = .*", 'client_id = ""', "client_id"),
        (r"^\[hub\]", "[hub", "Problem with the settings"),
        (r"^home_size = .*", "home_size = 10", "home_size"),
    ],
)
def test_mistakes_in_the_settings(place, capsys, old, new, message):
    change(place, old, new)
    assert check.main([]) == 1
    assert message in capsys.readouterr().err


def test_every_wrong_secret_is_listed_without_showing_it(place, capsys):
    (place / "cookie-secret").write_text("not-hexadecimal")
    (place / "crypt-keys").write_text(f"{KEY}\ntoo-short")
    (place / "proxy-token").unlink()
    assert check.main(["hub"]) == 1
    said = capsys.readouterr()
    assert "cookie-secret: It isn't hexadecimal" in said.err and "Line 2 isn't a key" in said.err
    assert "'proxy-token'" in said.err and "3 to fix" in said.out
    assert not {"not-hexadecimal", "too-short", KEY} & set((said.out + said.err).split())


def test_shared_package_passwords(place, capsys):
    assert check.main(["packages"]) == 1
    assert "conda-internal" in capsys.readouterr().err


def test_a_missing_settings_file(place, monkeypatch, capsys):
    monkeypatch.setenv("STATSFORGE_SETTINGS", str(place / "nowhere.toml"))
    assert check.main([]) == 1
    assert "nowhere.toml" in capsys.readouterr().err


@pytest.fixture
def sign_in_service():
    answer = {"text": b'{"token_endpoint": "https://idp.example.com/token"}'}

    class Service(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/.well-known/openid-configuration" else 404)
            self.end_headers()
            self.wfile.write(answer["text"])

        def log_message(self, *arguments):
            pass

    server = HTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", answer
    server.shutdown()
    server.server_close()


def test_connections(place, hub_database_url, sign_in_service, capsys):
    pytest.importorskip("psycopg2", reason="the hub's database driver isn't installed on Windows")
    from sqlalchemy.engine import make_url

    parts, (address, answer) = make_url(hub_database_url), sign_in_service
    where = f"{parts.host}:{parts.port}/{parts.database}"
    change(place, r"^database_url = .*", f'database_url = "postgresql://sf_write@{where}"')
    change(place, r"^database_read_url = .*", f'database_read_url = "postgresql://sf_read@{where}"')
    change(place, r"^database_write_url = .*", f'database_write_url = "postgresql://sf_write@{where}"')
    change(place, r"^server_url = .*", f'server_url = "{address}"')
    assert check.main(["hub", "--connect"]) == 0
    assert "Checked the hub's database" in capsys.readouterr().out
    assert check.main(["gateway", "--connect"]) == 0

    answer["text"] = b"<html>Welcome</html>"
    change(place, r"^database_url = .*", f'database_url = "postgresql://nobody@{where}"')
    change(place, r"^database_read_url = .*", f'database_read_url = "postgresql://nobody@{where}"')
    assert check.main(["hub", "--connect"]) == 1
    said = capsys.readouterr().err
    assert "the sign-in service" in said and "nobody" in said and "2 to fix" not in said
    assert check.main(["gateway", "--connect"]) == 1
    assert "the read role" in capsys.readouterr().err
