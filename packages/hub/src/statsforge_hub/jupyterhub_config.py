"""JupyterHub configuration, driven by the file in STATSFORGE_SETTINGS."""

import os
import secrets as random_secrets
import sys
from base64 import b64encode
from pathlib import Path

from jupyterhub.log import log_request

from statsforge_hub import audit, certificates, logs, platform_page
from statsforge_hub.apps import Apps
from statsforge_hub.apps_api import handlers as app_handlers
from statsforge_hub.auth import StatsforgeAuthenticator, sign_in_options
from statsforge_hub.catalog import CatalogStore
from statsforge_hub.catalog_api import handlers as catalog_handlers
from statsforge_hub.database import before_start, hub_address
from statsforge_hub.dburl import HubDatabaseError, check_schema
from statsforge_hub.forms import Forms, Results
from statsforge_hub.forms_api import handlers as form_handlers
from statsforge_hub.git_accounts import GitAccounts
from statsforge_hub.git_api import handlers as git_handlers
from statsforge_hub.history import HistoryStore
from statsforge_hub.history_api import handlers as history_handlers
from statsforge_hub.hooks import make_apply_user_options, make_options_form, options_from_form, session_stopped
from statsforge_hub.job_access import JOB_SECRETS, job_secret
from statsforge_hub.job_alerts import senders as alert_senders
from statsforge_hub.job_callers import handlers as caller_handlers
from statsforge_hub.job_store import JobStore
from statsforge_hub.jobs import Scheduler
from statsforge_hub.jobs_api import handlers as job_handlers
from statsforge_hub.live_settings import LiveSettings
from statsforge_hub.pages import PageStore, Reader
from statsforge_hub.pages_api import handlers as page_handlers
from statsforge_hub.programs import ProgramStore
from statsforge_hub.programs_api import handlers as program_handlers
from statsforge_hub.releases_api import handlers as release_handlers
from statsforge_hub.sbom import Sboms
from statsforge_hub.sbom_api import handlers as sbom_handlers
from statsforge_hub.secretfiles import SecretError, SecretFiles
from statsforge_hub.settings import HUB_PORT, PROXY_API_PORT, WEB_PORT
from statsforge_hub.usage import Usage
from statsforge_hub.usage_api import handlers as usage_handlers

c = get_config()  # noqa: F821

settings = LiveSettings(os.environ["STATSFORGE_SETTINGS"])  # what they say can change while this runs
hub, oidc = settings.hub, settings.oidc
logs.setup(settings, "hub")
if logs.as_json():
    c.JupyterHub.logging_config = {"formatters": {"console": {"class": "statsforge_hub.logs.JsonFormatter"}}}
    # Only used where the hub starts the proxy itself, which isn't the case on Kubernetes.
    c.ConfigurableHTTPProxy.command = [sys.executable, "-m", "statsforge_hub.logs", "proxy", "configurable-http-proxy"]
if not oidc.get("client_id") or not (oidc.get("server_url") or oidc.get("token_url")):
    logs.stop("Set client_id and server_url under [oidc] in the settings file.")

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
    logs.stop(str(error))
except ValueError:
    logs.stop("The 'cookie-secret' secret isn't hexadecimal. Make one with `openssl rand -hex 32`.")
c.StatsforgeAuthenticator.read_client_secret = lambda: secrets.get("oidc-client-secret")

# Connections between the hub, the proxy, sessions and the gateways. See docs/guides/encryption.md.
config_dir = Path(os.environ.get("STATSFORGE_RUN_DIR", "."))
try:
    if folder := certificates.in_use(settings):
        certificates.give_to_jupyterhub(c, folder, config_dir / "certificates")
except certificates.CertificateError as error:
    logs.stop(str(error))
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
    logs.stop(str(error))
c.JupyterHub.allow_named_servers = True


def first_page(handler):
    """After signing in. Someone who only opens pages has no session to start."""
    user = handler.current_user
    return handler.hub.base_url + ("pages" if user and Reader.of(user).only_reads else "home")


c.JupyterHub.default_url = first_page
# The scheduler has limits of its own for jobs, and is the only service that starts anything.
c.JupyterHub.named_server_limit_per_user = lambda handler: (
    0 if handler.current_user.kind == "service" else settings.hub.get("sessions_per_user", 4)
)
c.JupyterHub.cleanup_servers = hub.get("stop_sessions_on_exit", False)

# The logo and colors
here = Path(__file__).parent
c.JupyterHub.template_paths = [str(here / "templates")]
c.JupyterHub.logo_file = str(here / "logo" / "statsforge-logo.svg")
c.JupyterHub.template_vars = {
    name: b64encode((here / "logo" / f"{name.replace('_', '-')}.svg").read_bytes()).decode()
    for name in ("statsforge_logo", "statsforge_logo_dark", "statsforge_icon")
}
c.JupyterHub.template_vars["statsforge_git"] = lambda user: bool(settings.git_servers)  # JupyterHub calls it
c.JupyterHub.template_vars["statsforge_works"] = lambda user: bool(user) and not Reader.of(user).only_reads
c.JupyterHub.template_vars["statsforge_may_look"] = platform_page.may_look

# Sign-in
c.JupyterHub.authenticator_class = StatsforgeAuthenticator
c.StatsforgeAuthenticator.client_id = oidc["client_id"]
c.StatsforgeAuthenticator.oauth_callback_url = hub["public_url"].rstrip("/") + "/hub/oauth_callback"
c.StatsforgeAuthenticator.update(sign_in_options(settings))
c.StatsforgeAuthenticator.username_claim = oidc.get("username_claim", "sub")
c.StatsforgeAuthenticator.scope = oidc.get("scopes", ["openid", "profile"])
c.StatsforgeAuthenticator.login_service = oidc.get("title", "single sign-on")

# Access is rechecked on a timer and before each launch, and stale access is refused.
c.Authenticator.manage_groups = True
c.Authenticator.enable_auth_state = True
c.Authenticator.auth_refresh_age = hub.get("recheck_access_seconds", 300)
c.StatsforgeAuthenticator.expired_sign_in_hours = hub.get("expired_sign_in_hours", 24)
c.StatsforgeAuthenticator.longest_session = lambda key: team.max_hours if (team := settings.team(key)) else None
c.Authenticator.refresh_pre_spawn = True
c.Authenticator.auth_refresh_strict = True

# The data gateway asks the hub who is calling and which team their session belongs to.
jobs_token = random_secrets.token_hex(32)  # only this process uses it, so each start can have a new one
c.JupyterHub.services = [
    {"name": "data-gateway", "api_token": gateway_token},
    {"name": "job-scheduler", "api_token": jobs_token},
]
c.JupyterHub.load_roles = [
    {"name": "data-gateway", "scopes": ["read:users:groups", "read:servers"], "services": ["data-gateway"]},
    {"name": "job-scheduler", "scopes": ["admin:users", "admin:servers"], "services": ["job-scheduler"]},
]

# Sessions
c.Spawner.options_form = make_options_form(settings)
c.Spawner.options_from_form = options_from_form

# Scheduled jobs. See docs/guides/jobs.md.
schedulers, senders = [], []


def start_scheduler(app):
    """Runs once JupyterHub is up. Jobs are looked at every few seconds from then on."""
    tls = certificates.client_context(folder) if folder else None
    address = f"{http}://127.0.0.1:{internal_port}/hub/api"
    store = JobStore(c.JupyterHub.db_url)
    schedulers.append(Scheduler(settings, store, app.users, app.authenticator, address, jobs_token, tls))
    schedulers[0].start()
    given = store, hub["public_url"].rstrip("/"), app.authenticator.log

    def start_senders():
        for sender in senders:
            sender.stop()
        senders[:] = alert_senders(settings, secrets, *given)
        for sender in senders:
            sender.start()

    def settings_changed(old, new):
        app.authenticator.use(old, new, app.users)
        if (old.channels, old.email) != (new.channels, new.email):
            start_senders()

    start_senders()
    settings.follow(settings_changed)
    settings.watch()
    history = HistoryStore(c.JupyterHub.db_url, settings)
    schedulers[0].tidy.append(history.forget_old)
    schedulers[0].history = history
    pages = schedulers[0].pages = PageStore(c.JupyterHub.db_url)
    schedulers[0].apps = Apps(schedulers[0], app.cookie_secret)
    schedulers[0].forms = Forms(schedulers[0], Results(c.JupyterHub.db_url))
    schedulers[0].tidy.append(schedulers[0].forms.forget_old)
    usage = schedulers[0].usage = Usage(c.JupyterHub.db_url, settings)
    usage.apps = schedulers[0].apps.teams_running
    usage.start(app.users)
    schedulers[0].tidy.append(usage.forget_old)
    sboms = Sboms(settings.vulnerabilities)
    accounts = GitAccounts(settings, secrets, c.JupyterHub.db_url, app.authenticator.log)
    return [
        *job_handlers(schedulers[0]),
        *caller_handlers(schedulers[0]),
        *release_handlers(schedulers[0], accounts.emails, sboms),
        *git_handlers(accounts, schedulers[0]),
        *history_handlers(history, schedulers[0]),
        *sbom_handlers(schedulers[0], history, sboms),
        *page_handlers(schedulers[0], pages),
        *app_handlers(schedulers[0], pages),
        *form_handlers(schedulers[0], pages),
        *catalog_handlers(schedulers[0], CatalogStore(c.JupyterHub.db_url)),
        *program_handlers(schedulers[0], ProgramStore(c.JupyterHub.db_url)),
        *usage_handlers(schedulers[0], usage),
        *platform_page.handlers(schedulers[0]),
    ]


def expected_run(username, server):
    return schedulers[0].expected(username, server) if schedulers else None


def job_name(run_id):
    found = schedulers[0].store.run(run_id) if schedulers else None
    return found["job_name"] if found else ""


def job_access_seen(team, groups):
    if schedulers:
        schedulers[0].access_seen(team, groups)


job_secrets = SecretFiles(os.environ.get(JOB_SECRETS, "/etc/statsforge-jobs"))
c.StatsforgeAuthenticator.settings = settings
c.StatsforgeAuthenticator.read_job_secret = lambda team: job_secrets.get(job_secret(team))
c.StatsforgeAuthenticator.job_access_seen = job_access_seen
c.StatsforgeAuthenticator.when_ready = start_scheduler
c.Spawner.apply_user_options = make_apply_user_options(settings, expected_run, job_name)
c.Spawner.post_stop_hook = session_stopped
c.Spawner.default_url = "/lab"
# The first session on a new computer loads every package from a cold disk, which took over a minute on a slow one.
c.Spawner.http_timeout = 120

target = hub.get("spawner", "local")
if target == "local":
    from statsforge_spawners.local import LocalTeamSpawner

    if hub.get("allow_insecure_local_sessions") is not True:
        logs.stop("The local spawner has no isolation between teams. Use it for development only.")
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
    c.TeamKubeSpawner.hub_connect_url = settings.kubernetes.get("hub_url", f"{http}://statsforge:{HUB_PORT}")
    c.ConfigurableHTTPProxy.should_start = False
    c.ConfigurableHTTPProxy.api_url = settings.kubernetes.get("proxy_api_url", f"{http}://127.0.0.1:{PROXY_API_PORT}")
else:
    logs.stop(f"Unknown spawner {target!r}. Use 'local' or 'kubernetes'.")

# What was refused anywhere in the hub goes into the audit records, with everything else. See docs/guides/audit.md.
c.JupyterHub.tornado_settings = {"log_function": lambda handler: audit.log_request(handler, log_request)}
try:
    audit.start(settings, "hub")
except audit.AuditError as error:
    logs.stop(str(error))

c.ConfigurableHTTPProxy.pid_file = str(config_dir / "proxy.pid")
# For other applications that sign in through the hub. Nothing does, so a new key at each start is fine, but it
# can't go in the current folder, which is read-only in a container.
c.JupyterHub.token_signing_keys_dir = str(config_dir / "jupyterhub_token_keys")
