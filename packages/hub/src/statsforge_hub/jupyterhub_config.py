"""JupyterHub configuration, driven by the file in STATSFORGE_SETTINGS."""

import os
from base64 import b64encode
from pathlib import Path

from statsforge_hub import certificates
from statsforge_hub.auth import StatsforgeAuthenticator
from statsforge_hub.database import before_start, hub_address
from statsforge_hub.dburl import HubDatabaseError, check_schema
from statsforge_hub.hooks import make_apply_user_options, make_options_form, options_from_form
from statsforge_hub.secretfiles import SecretError, SecretFiles
from statsforge_hub.settings import HUB_PORT, PROXY_API_PORT, WEB_PORT, load_settings

c = get_config()  # noqa: F821

settings = load_settings(os.environ["STATSFORGE_SETTINGS"])
hub, oidc = settings.hub, settings.oidc
if not oidc.get("client_id") or not (oidc.get("server_url") or oidc.get("token_url")):
    raise SystemExit("Set client_id and server_url under [oidc] in the settings file.")

try:
    secrets = SecretFiles.from_environment()
    # Access rechecks need encrypted sign-in state. The first key encrypts, and the others still decrypt.
    c.CryptKeeper.keys = secrets.lines("crypt-keys")
    c.JupyterHub.cookie_secret = bytes.fromhex(secrets.get("cookie-secret"))
    c.ConfigurableHTTPProxy.auth_token = secrets.get("proxy-token")
    c.StatsforgeAuthenticator.client_secret = secrets.get("oidc-client-secret")
    gateway_token = secrets.get("gateway-token")
    c.JupyterHub.db_url = hub_address(settings, secrets)
except (HubDatabaseError, SecretError) as error:
    raise SystemExit(str(error)) from None
except ValueError:
    raise SystemExit("The 'cookie-secret' secret isn't hexadecimal. Make one with `openssl rand -hex 32`.") from None
c.StatsforgeAuthenticator.read_client_secret = lambda: secrets.get("oidc-client-secret")

# Connections between the hub, the proxy, sessions and the gateways. See docs/guides/encryption.md.
config_dir = Path(os.environ.get("STATSFORGE_RUN_DIR", "."))
try:
    if folder := certificates.in_use(settings):
        certificates.give_to_jupyterhub(c, folder, config_dir / "certificates")
except certificates.CertificateError as error:
    raise SystemExit(str(error)) from None
http = "https" if folder else "http"

# Hub
c.JupyterHub.bind_url = hub.get("bind_url", f"http://:{WEB_PORT}")
internal_port = hub.get("internal_port", HUB_PORT)  # sessions talk to the hub here
c.JupyterHub.hub_port = internal_port
c.ConfigurableHTTPProxy.api_url = f"{http}://127.0.0.1:{hub.get('proxy_api_port', PROXY_API_PORT)}"
try:
    check_schema(c.JupyterHub.db_url, hub["db_schema"])
    before_start(c.JupyterHub.db_url)  # JupyterHub upgrades its tables next, if they need it
except HubDatabaseError as error:
    raise SystemExit(str(error)) from None
c.JupyterHub.allow_named_servers = True
c.JupyterHub.named_server_limit_per_user = hub.get("sessions_per_user", 4)
c.JupyterHub.cleanup_servers = hub.get("stop_sessions_on_exit", False)

# The logo and colors
here = Path(__file__).parent
c.JupyterHub.template_paths = [str(here / "templates")]
c.JupyterHub.logo_file = str(here / "logo" / "statsforge-logo.svg")
c.JupyterHub.template_vars = {
    name: b64encode((here / "logo" / f"{name.replace('_', '-')}.svg").read_bytes()).decode()
    for name in ("statsforge_logo", "statsforge_logo_dark", "statsforge_icon")
}

# Sign-in
c.JupyterHub.authenticator_class = StatsforgeAuthenticator
c.StatsforgeAuthenticator.client_id = oidc["client_id"]
c.StatsforgeAuthenticator.oauth_callback_url = hub["public_url"].rstrip("/") + "/hub/oauth_callback"
c.StatsforgeAuthenticator.server_url = oidc.get("server_url", "")
c.StatsforgeAuthenticator.authorize_url = oidc.get("authorize_url", "")
c.StatsforgeAuthenticator.token_url = oidc.get("token_url", "")
c.StatsforgeAuthenticator.userdata_url = oidc.get("userinfo_url", "")
c.StatsforgeAuthenticator.token_auth_method = oidc.get("token_auth_method", "")
c.StatsforgeAuthenticator.username_claim = oidc.get("username_claim", "sub")
c.StatsforgeAuthenticator.scope = oidc.get("scopes", ["openid", "profile"])
c.StatsforgeAuthenticator.entitlements_claim = oidc.get("entitlements_claim", "entitlements")
c.StatsforgeAuthenticator.entitlements = settings.entitlements
c.StatsforgeAuthenticator.data_claims = {claim for rule in settings.rules for claim in rule.claims}
c.StatsforgeAuthenticator.login_service = oidc.get("title", "single sign-on")

# Access is rechecked on a timer and before each launch, and stale access is refused.
c.Authenticator.manage_groups = True
c.Authenticator.enable_auth_state = True
c.Authenticator.auth_refresh_age = hub.get("recheck_access_seconds", 300)
c.StatsforgeAuthenticator.expired_sign_in_hours = hub.get("expired_sign_in_hours", 24)
c.StatsforgeAuthenticator.longest_session = lambda key: team.max_hours if (team := settings.team(key)) else 0
c.Authenticator.refresh_pre_spawn = True
c.Authenticator.auth_refresh_strict = True

# The data gateway asks the hub who is calling and which team their session belongs to.
c.JupyterHub.services = [{"name": "data-gateway", "api_token": gateway_token}]
c.JupyterHub.load_roles = [
    {"name": "data-gateway", "scopes": ["read:users:groups", "read:servers"], "services": ["data-gateway"]}
]

# Sessions
c.Spawner.options_form = make_options_form(settings)
c.Spawner.options_from_form = options_from_form
c.Spawner.apply_user_options = make_apply_user_options(settings)
c.Spawner.default_url = "/lab"

target = hub.get("spawner", "local")
if target == "local":
    from statsforge_spawners.local import LocalTeamSpawner

    if hub.get("allow_insecure_local_sessions") is not True:
        raise SystemExit("The local spawner has no isolation between teams. Use it for development only.")
    c.JupyterHub.spawner_class = LocalTeamSpawner
    c.LocalTeamSpawner.data_dir = str((settings.path.parent / hub.get("data_dir", ".dev")).resolve())
    c.LocalTeamSpawner.environments_dir = str(
        (settings.path.parent / hub.get("environments_dir", ".pixi/envs")).resolve()
    )
elif target == "kubernetes":
    from statsforge_spawners.kubernetes import TeamKubeSpawner

    c.JupyterHub.spawner_class = TeamKubeSpawner
    c.JupyterHub.hub_bind_url = f"{http}://:{internal_port}"
    # The proxy is in the hub's own pod. Going out through the Service and back can fail, because the network rules
    # may not recognize the pod's own traffic. Sessions are elsewhere, so they do use the Service.
    c.JupyterHub.hub_connect_url = f"{http}://127.0.0.1:{internal_port}"
    c.TeamKubeSpawner.http_timeout = 60  # a new session's name can take a few seconds to work
    c.TeamKubeSpawner.hub_connect_url = settings.kubernetes.get("hub_url", f"{http}://statsforge:{HUB_PORT}")
    c.ConfigurableHTTPProxy.should_start = False
    c.ConfigurableHTTPProxy.api_url = settings.kubernetes.get("proxy_api_url", f"{http}://127.0.0.1:{PROXY_API_PORT}")
else:
    raise SystemExit(f"Unknown spawner {target!r}. Use 'local' or 'kubernetes'.")

c.ConfigurableHTTPProxy.pid_file = str(config_dir / "proxy.pid")
# For other applications that sign in through the hub. Nothing does, so a new key at each start is fine, but it
# can't go in the current folder, which is read-only in a container.
c.JupyterHub.token_signing_keys_dir = str(config_dir / "jupyterhub_token_keys")
