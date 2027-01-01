"""Settings file and pack catalog. Both are checked when the hub starts."""

import hashlib
import os
import re
import tomllib
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from .claims import DEFAULT_PATTERN, PLATFORM_ENTITLEMENT, EntitlementRules, is_slug

# docs/guides/processes-and-ports.md lists these, and a test keeps the two in step.
WEB_PORT, PROXY_API_PORT, HUB_PORT, GATEWAY_PORT, PACKAGES_PORT, SESSION_PORT = 8000, 8001, 8081, 8082, 8083, 8888


# How the hub can send its client secret, by the names that OpenID Connect gives them.
TOKEN_AUTH_METHODS = ("client_secret_post", "client_secret_basic")


_ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@([A-Za-z0-9.-]+)")


SENSITIVITY = ("Public", "Internal", "Confidential", "Restricted")


class SettingsError(ValueError):
    pass


def safe_address(url: str) -> bool:
    """Whether a secret can be sent there."""
    parts = urlsplit(url)
    return bool(parts.hostname) and (
        parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost"))
    )


@dataclass(frozen=True)
class AppLimits:
    """What a team's live apps may use. They have places of their own, so they never keep a session or job waiting."""

    max_running: int = 2  # apps at once, and 0 turns them off
    idle_minutes: float = 30  # without readers, until an app stops
    mem_limit: str = "2G"
    cpu_limit: float = 1
    always_on: bool = False  # whether the team can keep apps running without readers


@dataclass(frozen=True)
class FormLimits:
    """What the reports that a team's readers run may use. These have places of their own too."""

    max_running: int = 2  # at once, and 0 turns them off. Others wait.
    max_minutes: float = 15
    keep_days: float = 7  # how long a reader can open a result again
    mem_limit: str = "2G"
    cpu_limit: float = 1


@dataclass(frozen=True)
class JobAccount:
    """What a team's scheduled jobs run as: a client of its own at the identity provider."""

    client_id: str
    max_running: int = 2  # others wait
    max_hours: float = 12
    keep_runs: int = 50  # of each job
    notify: tuple[str, ...] = ()  # who hears about every job of the team
    schedulers: tuple[str, ...] = ()  # clients of the company's own scheduler that may run them
    releasers: tuple[str, ...] = ()  # clients of the company's pipeline that may send releases
    releases_only: bool = False  # nobody can make or change a job by hand
    release_approval: bool = False  # someone has to approve each release here too
    apps: AppLimits = AppLimits()
    forms: FormLimits = FormLimits()


@dataclass(frozen=True)
class Email:
    """The mail server that alerts about jobs go through."""

    server: str
    port: int
    sender: str
    domains: tuple[str, ...]  # nobody elsewhere gets email, so a job can't be used to send anything out
    security: str = "starttls"  # or tls, or none
    username: str = ""
    ca_file: str = ""

    def allows(self, address: str) -> bool:
        found = _ADDRESS.fullmatch(address)
        return bool(found and len(address) <= 254 and found[1].lower() in self.domains)

    def where(self) -> str:
        return "an address at " + " or ".join(self.domains)


@dataclass(frozen=True)
class Channel:
    """Another way to tell people about jobs, under a name that jobs use."""

    name: str
    kind: str  # teams, slack or api
    teams: tuple[str, ...] = ()  # organizations or teams that may use it; empty means everyone
    ca_file: str = ""
    # Only for an API. Teams and Slack have an address that is a secret itself.
    url: str = ""
    headers: dict = field(default_factory=dict)
    body: dict = field(default_factory=dict)
    body_works: dict = field(default_factory=dict)  # for when a job works again

    @property
    def needs_secret(self) -> bool:
        return self.kind != "api" or "{secret}" in f"{self.headers}{self.body}{self.body_works}"

    def open_to(self, team: str) -> bool:
        return not self.teams or team in self.teams or team.partition("/")[0] in self.teams


def check_notify(given, team: str, email: Email | None, channels: dict[str, Channel]) -> tuple[str, ...]:
    """Email addresses and names of channels that a team may use. Raises SettingsError with what is wrong."""
    if not isinstance(given, list) or len(given) > 10 or not all(isinstance(one, str) for one in given):
        raise SettingsError("notify is a list of up to 10 email addresses or channels")
    open_ones = sorted(name for name, channel in channels.items() if channel.open_to(team))
    for one in given:
        if "@" not in one:
            if one not in open_ones:
                known = f"This team can use {', '.join(open_ones)}" if open_ones else "This team has none yet"
                raise SettingsError(f"notify: there is no channel called {one!r}. {known}.")
        elif not email:
            raise SettingsError("notify: Statsforge can't send email yet. An administrator has to set that up first.")
        elif not email.allows(one):
            raise SettingsError(f"notify: {one!r} can't get email from here. Use {email.where()}.")
    return tuple(sorted({one.lower() for one in given}))


@dataclass(frozen=True)
class Team:
    organization: str
    name: str
    title: str
    max_sessions: int
    cpu_limit: float
    mem_limit: str
    libraries: dict = field(default_factory=dict)
    # What a session holds on to even when it is idle. It can use more, up to its limits.
    cpu_request: float = 0.25
    mem_request: str = "1G"
    # How long a session can go unused, and how long it can run at all. 0 means there is no such limit.
    idle_hours: float = 4
    max_hours: float = 0
    history_days: float = 0  # how long to keep records of how results were made. 0 keeps them.
    keep_inputs_days: float = 0  # how long to keep copies of what jobs read, to repeat a run. 0 keeps none.
    keep_packages_days: float = 0  # how long to keep the packages that a job's run installed. 0 keeps none.
    matching_cycles: int = 3  # how many in a row have to match SAS before a program can switch to Python
    storage_size: str = "50Gi"  # the team's shared folder, on Kubernetes
    jobs: JobAccount | None = None  # without one, the team can't schedule anything
    git: dict[str, tuple[str, ...]] = field(default_factory=dict)  # server: organizations or repositories there

    @property
    def key(self) -> str:
        return f"{self.organization}/{self.name}"


@dataclass(frozen=True)
class Organization:
    name: str
    title: str
    max_sessions: int
    packs: tuple[str, ...]
    teams: dict[str, Team]
    projects: bool = True


@dataclass(frozen=True)
class Pack:
    name: str
    title: str
    version: str
    environment: str
    description: str = ""
    image: str = ""


@dataclass(frozen=True)
class Source:
    """A package repository that sessions reach through the package gateway."""

    name: str
    kind: str  # conda or pypi
    url: str
    sign_in: str = "none"  # none, shared (the gateway's account) or personal (each person's token)
    username: str = ""
    teams: tuple[str, ...] = ()  # organizations or teams that may use it; empty means everyone
    files: tuple[str, ...] = ()  # other addresses a Python index keeps its files at

    def open_to(self, team: str) -> bool:
        return not self.teams or team in self.teams or team.partition("/")[0] in self.teams


@dataclass(frozen=True)
class GitServer:
    """Where teams keep their code. Sessions reach it through the package gateway."""

    name: str
    url: str
    client_id: str = ""  # of a GitHub App; without one, people save a personal token
    api: str = ""  # GitHub's API, worked out from the address
    push_limit_mb: int = 100
    public_pushes: bool = False  # whether anyone may push to a repository that the whole world can read

    @property
    def secret(self) -> str:
        """The file that holds the app's client secret, among the hub's."""
        return f"git-{self.name}-secret"


@dataclass(frozen=True)
class DataRule:
    """Hides part of some tables from everyone who doesn't have one of the ``unless`` claims."""

    name: str
    schema: str
    tables: tuple[str, ...]  # or ("*",) for every table in the schema that has the columns
    unless: tuple[str, ...] = ()
    hide: tuple[str, ...] = ()
    mask: dict[str, str] = field(default_factory=dict)  # column: last4 or all
    rows_by: str = ""
    rows: dict[str, tuple] = field(default_factory=dict)  # claim: values of the rows_by column it shows

    @property
    def everywhere(self) -> bool:
        return self.tables == ("*",)

    def covers(self, table: str) -> bool:
        return self.everywhere or table.lower() in {name.lower() for name in self.tables}

    @property
    def claims(self) -> set[str]:
        return {*self.unless, *self.rows}


@dataclass(frozen=True)
class Settings:
    path: Path
    hub: dict
    oidc: dict
    entitlements: EntitlementRules
    kubernetes: dict
    data: dict
    dev: dict
    projects: dict
    package_gateway: dict
    sources: dict[str, Source]
    packs: dict[str, Pack]
    organizations: dict[str, Organization]
    rules: tuple[DataRule, ...] = ()
    object_storage: dict = field(default_factory=dict)
    team_packages: dict = field(default_factory=dict)  # folder, and share: what teams let others use
    email: Email | None = None
    channels: dict[str, Channel] = field(default_factory=dict)
    git_servers: dict[str, GitServer] = field(default_factory=dict)
    platform_entitlements: frozenset[str] = frozenset({PLATFORM_ENTITLEMENT})  # who administers the whole platform
    vulnerabilities: dict = field(default_factory=lambda: {"releases": "warn"})
    catalog: dict = field(default_factory=lambda: {"sensitivity": SENSITIVITY})  # words for how sensitive data is
    logs: dict = field(default_factory=lambda: {"format": "text"})  # or json, one line for each message
    audit: dict = field(default_factory=dict)  # folder, for a copy of the audit records in files
    fingerprint: str = ""  # of the file these came from, which may have changed since

    @property
    def current(self) -> Settings:
        """Themselves. ``LiveSettings`` has the ones of this moment."""
        return self

    def git_for(self, team: Team) -> dict | None:
        """What a session needs to know to use Git."""
        if not team.git:
            return None
        return {
            "gateway": self.package_gateway["url"].rstrip("/"),
            "servers": {name: self.git_servers[name].url for name in sorted(team.git)},
            "connect": self.hub["public_url"].rstrip("/") + "/hub/git",
        }

    def libraries(self, kind: str) -> list[dict]:
        return _libraries(self.organizations, kind)

    def team(self, key: str) -> Team | None:
        organization, _, team = key.partition("/")
        found = self.organizations.get(organization)
        return found.teams.get(team) if found else None

    def projects_for(self, team: Team) -> dict | None:
        """Where this team's own Pixi projects get packages, or None if they are turned off."""
        organization = self.organizations.get(team.organization)
        if not self.projects or not organization or not organization.projects:
            return None
        gateway = self.package_gateway.get("url", "").rstrip("/")
        sources = {
            source.name: {
                "kind": source.kind,
                "address": self.address(source),
                "personal": source.sign_in == "personal",
            }
            for source in self.sources.values()
            if source.open_to(team.key)
        }

        for owner in self.organizations.values() if self.team_packages else ():
            for key in (one.key for one in owner.teams.values()):
                if self.shared_packages(key, team.key) != ():
                    # A team knows its own as "team", and others by their full names.
                    name, address = "team" if key == team.key else key, f"{gateway}/team/{key}"
                    sources[name] = {"kind": "conda", "address": address, "personal": False}

        def resolve(entry):
            return sources[entry]["address"] if entry in sources else entry

        return {
            "channels": [resolve(entry) for entry in self.projects["channels"]],
            "pypi_index": resolve(self.projects["pypi_index"]),
            "sources": sources,
            "gateway": self.package_gateway.get("url", "") if sources else "",
        }

    def mirrors(self, team: Team) -> dict[str, str]:
        """Where a scheduled job finds what its lock file knows by the source's own address, such as conda-forge's."""
        found = {}
        for source in self.sources.values() if self.projects_for(team) else ():
            if source.sign_in == "personal" or not source.open_to(team.key):
                continue
            address = self.address(source)
            found[source.url] = address
            if source.kind == "pypi":
                files = f"{address.removesuffix('/simple')}/files"
                found[source.url.rpartition("/")[0]] = f"{files}/-"
                for place in source.files:
                    parts = urlsplit(place.rstrip("/"))
                    found[place.rstrip("/")] = f"{files}/{parts.netloc}{parts.path}"
        return found

    def shared_packages(self, owner: str, team: str) -> tuple[str, ...] | None:
        """Which of the owner's packages a team may use. None means all of them, and an empty tuple means none."""
        if not self.team_packages or not self.team(owner):
            return ()
        if owner == team:
            return None
        names = {
            name
            for rule in self.team_packages["share"]
            if rule["team"] == owner and {team, team.partition("/")[0]} & set(rule["with"])
            for name in rule["packages"]
        }
        return tuple(sorted(names))

    def address(self, source: Source) -> str:
        """Where sessions find this source. Lock files keep these addresses, so they shouldn't change."""
        base = f"{self.package_gateway['url'].rstrip('/')}/{source.kind}/{source.name}"
        return base if source.kind == "conda" else f"{base}/simple"


def load_packs(directory: Path) -> dict[str, Pack]:
    packs = {}
    for manifest in sorted(directory.glob("*/pack.toml")):
        data = tomllib.loads(manifest.read_text())
        try:
            pack = Pack(**data)
        except TypeError as error:
            raise SettingsError(f"{manifest}: {error}") from None
        if not is_slug(pack.name) or pack.name != manifest.parent.name:
            raise SettingsError(f"{manifest}: name must be a slug that matches its folder")
        packs[pack.name] = pack
    return packs


def _cycles(where: str, *levels: dict) -> int:
    value = next(level["matching_cycles"] for level in levels if "matching_cycles" in level)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 60:
        raise SettingsError(f"{where}: matching_cycles is a whole number from 1 to 60")
    return value


def _place(path: Path) -> str:
    """A full path that keeps its links, because Kubernetes changes a mounted file by changing where a link leads."""
    return os.path.abspath(path)


def _positive(where: str, data: dict, key: str, default):
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise SettingsError(f"{where}: {key} must be a positive number")
    return value


def _hours(where: str, name: str, *levels: dict) -> float:
    """The closest setting wins: the team's, then the organization's, then the platform's."""
    value = next((level[name] for level in levels if name in level), 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise SettingsError(f"{where}: {name} must be a number, or 0 for no limit")
    return value


def _memory(where: str, name: str, value) -> int:
    found = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT])", value) if isinstance(value, str) else None
    if not found or not float(found[1]):
        raise SettingsError(f"{where}: {name} must be an amount of memory, such as 4G or 512M")
    return int(float(found[1]) * 1024 ** ("KMGT".index(found[2]) + 1))


def amount(memory: str) -> int:
    """In bytes, for something that was checked before."""
    return _memory("memory", "limit", memory)


def _size(where: str, name: str, value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[1-9]\d*[MGTP]i?", value):
        raise SettingsError(f"{where}: {name} must be an amount of storage, such as 50Gi")
    return value


def _jobs(where: str, team: str, options, email: Email | None, channels: dict) -> JobAccount | None:
    if options is None:
        return None
    if not isinstance(options, dict) or set(options) - {
        *("client_id", "max_running", "max_hours", "keep_runs", "notify", "schedulers"),
        *("releasers", "releases_only", "release_approval", "apps", "forms"),
    }:
        raise SettingsError(
            f"{where}: use only client_id, max_running, max_hours, keep_runs, notify, "
            "schedulers, releasers, releases_only, release_approval, apps and forms"
        )
    client = options.get("client_id")
    if not isinstance(client, str) or not client.strip():
        raise SettingsError(f"{where}: set client_id, the name of the team's own client at the identity provider")
    whole = {name: _positive(where, options, name, usual) for name, usual in (("max_running", 2), ("keep_runs", 50))}
    if any(not isinstance(value, int) for value in whole.values()):
        raise SettingsError(f"{where}: max_running and keep_runs are whole numbers")
    try:
        whole["notify"] = check_notify(options.get("notify", []), team, email, channels)
    except SettingsError as error:
        raise SettingsError(f"{where}: {error}") from None
    for name in ("schedulers", "releasers"):
        found = options.get(name, [])
        if not isinstance(found, list) or not all(isinstance(one, str) and one for one in found):
            raise SettingsError(f"{where}: {name} is a list of client IDs")
        whole[name] = tuple(found)
    for name in ("releases_only", "release_approval"):
        whole[name] = options.get(name, False)
        if not isinstance(whole[name], bool):
            raise SettingsError(f"{where}: {name} is true or false")
    whole["apps"] = _served(f"{where}.apps", options.get("apps", {}), AppLimits)
    whole["forms"] = _served(f"{where}.forms", options.get("forms", {}), FormLimits)
    return JobAccount(client, max_hours=_positive(where, options, "max_hours", 12), **whole)


def _served(where: str, options, kind):
    """The limits of a team's apps or forms."""
    usual, names = kind(), [one.name for one in fields(kind)]
    if not isinstance(options, dict) or set(options) - set(names):
        raise SettingsError(f"{where}: use only {', '.join(names[:-1])} and {names[-1]}")
    found = {"max_running": options.get("max_running", usual.max_running)}
    most = found["max_running"]
    if isinstance(most, bool) or not isinstance(most, int) or most < 0:
        raise SettingsError(f"{where}: max_running is a whole number, and 0 turns them off")
    if "always_on" in names:
        found["always_on"] = options.get("always_on", False)
        if not isinstance(found["always_on"], bool):
            raise SettingsError(f"{where}: always_on is true or false")
    found["mem_limit"] = options.get("mem_limit", usual.mem_limit)
    _memory(where, "mem_limit", found["mem_limit"])
    rest = [name for name in names if name not in found]
    return kind(**found, **{name: _positive(where, options, name, getattr(usual, name)) for name in rest})


def _resources(where: str, team: dict) -> dict:
    limits = {"cpu_limit": _positive(where, team, "cpu_limit", 2), "mem_limit": team.get("mem_limit", "4G")}
    most = _memory(where, "mem_limit", limits["mem_limit"])
    cpu = _positive(where, team, "cpu_request", min(0.25, limits["cpu_limit"]))
    memory = team.get("mem_request", "1G" if most >= 1024**3 else limits["mem_limit"])
    if cpu > limits["cpu_limit"] or _memory(where, "mem_request", memory) > most:
        raise SettingsError(f"{where}: a session can't be promised more than its limit")
    return {**limits, "cpu_request": cpu, "mem_request": memory}


def _database_address(where: str, value) -> str:
    """A database address without its password, because many people can read the settings file."""
    if value is None:
        return ""
    parts = urlsplit(value) if isinstance(value, str) else None
    if parts and parts.scheme == "sqlite" and where == "hub.database_url":
        return value
    if not parts or parts.scheme != "postgresql" or not parts.hostname or not parts.username:
        raise SettingsError(f"{where}: use an address such as postgresql://user@db.example.com:5432/statsforge")
    if parts.password is not None or "password" in dict(parse_qsl(parts.query, keep_blank_values=True)):
        raise SettingsError(f"{where}: take the password out, and put it in a file. See docs/guides/secrets.md")
    return value


def _library(where: str, library: dict, app_schema: str) -> dict:
    kind = library.get("kind")
    if kind == "sas":
        if not (library.get("path") or library.get("claim")):
            raise SettingsError(f"{where}: a SAS library needs a path or a claim")
    elif kind == "postgres":
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", str(library.get("schema", ""))):
            raise SettingsError(f"{where}: a database library needs a schema name")
        if library["schema"].lower().startswith("pg_") or library["schema"].lower() == "information_schema":
            raise SettingsError(f"{where}: system schemas can't be shared")
        # The roles that serve teams may be able to reach the hub's own tables, so this has to be refused here.
        if library["schema"].lower() == app_schema.lower():
            raise SettingsError(f"{where}: {app_schema!r} holds the hub's own tables and can't be a library")
        if set(library) - {"kind", "schema", "access"} or library.get("access", "write") not in ("read", "write"):
            raise SettingsError(f"{where}: a database library takes a schema and access = 'read' or 'write'")
    elif kind == "s3":
        if set(library) - {"kind", "bucket", "prefix", "access"} or library.get("access", "write") not in (
            "read",
            "write",
        ):
            raise SettingsError(f"{where}: an object storage library takes a bucket, a prefix and access")
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", str(library.get("bucket", ""))):
            raise SettingsError(f"{where}: an object storage library needs a bucket name")
        parts = library["prefix"].split("/") if isinstance(library.get("prefix"), str) else [""]
        if "prefix" in library and not all(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._=-]*", part) for part in parts):
            raise SettingsError(f"{where}: write the prefix like a folder, such as fraud/data")
    else:
        raise SettingsError(f"{where}: kind must be 'sas', 'postgres' or 's3'")
    return library


def _web_address(where: str, value, secret: bool = False) -> str:
    parts = urlsplit(value) if isinstance(value, str) else None
    if not parts or parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment:
        raise SettingsError(f"{where}: use a full address, such as https://example.com/some/place")
    if parts.username or parts.password:
        raise SettingsError(f"{where}: don't put a user name, password or token in an address")
    if secret and parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
        raise SettingsError(f"{where}: use https, because a secret is sent there")
    return value.rstrip("/")


def _email(options: dict, folder: Path) -> Email | None:
    if not options:
        return None
    known = {"server", "port", "sender", "domains", "security", "username", "ca_file"}
    if unknown := set(options) - known:
        raise SettingsError(f"email: unknown setting {', '.join(sorted(unknown))}")
    security, server = options.get("security", "starttls"), options.get("server")
    if security not in ("starttls", "tls", "none"):
        raise SettingsError("email.security: use starttls, tls or none")
    if not isinstance(server, str) or not re.fullmatch(r"[A-Za-z0-9.-]+", server):
        raise SettingsError("email.server: use the name of your mail server, such as smtp.example.com")
    port = options.get("port", {"starttls": 587, "tls": 465, "none": 25}[security])
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        raise SettingsError("email.port: use a port number")
    if security == "none" and options.get("username"):
        raise SettingsError("email: the password would be sent without encryption. Use starttls or tls.")
    domains = options.get("domains")
    if not isinstance(domains, list) or not domains or not all(isinstance(one, str) and one for one in domains):
        raise SettingsError("email.domains: list the domains that may get email, such as example.com")
    ca_file = _place(folder / options["ca_file"]) if options.get("ca_file") else ""
    domains = tuple(sorted(one.lower().lstrip("@") for one in domains))
    email = Email(server, port, options.get("sender", ""), domains, security, options.get("username", ""), ca_file)
    if not isinstance(email.sender, str) or not _ADDRESS.fullmatch(email.sender):
        raise SettingsError("email.sender: use the address that alerts come from, such as statsforge@example.com")
    return email


def _channels(data: dict, organizations: dict, folder: Path) -> dict[str, Channel]:
    known = {*organizations, *(f"{org}/{team}" for org, found in organizations.items() for team in found["teams"])}
    channels = {}
    for name, options in data.items():
        where = f"alert_channels.{name}"
        if not is_slug(name) or name == "email":
            raise SettingsError(f"{where}: not a valid name")
        try:
            channel = Channel(name=name, **options)
        except TypeError as error:
            raise SettingsError(f"{where}: {error}") from None
        if channel.kind not in ("teams", "slack", "api"):
            raise SettingsError(f"{where}: kind is teams, slack or api")
        only_api = channel.url or channel.headers or channel.body or channel.body_works
        if channel.kind == "api":
            if not isinstance(channel.url, str) or not safe_address(channel.url):
                raise SettingsError(f"{where}: url has to be a full address that starts with https://")
            if "{secret}" in channel.url:
                raise SettingsError(f"{where}: put the secret in headers or body, because addresses end up in logs")
        elif only_api:
            raise SettingsError(f"{where}: the address goes in a secret called {name}, and only an api has a body")
        if not isinstance(channel.teams, list | tuple) or set(channel.teams) - known:
            raise SettingsError(f"{where}: teams is a list of organizations and teams from this file")
        if not all(isinstance(one, dict) for one in (channel.headers, channel.body, channel.body_works)):
            raise SettingsError(f"{where}: headers, body and body_works are tables")
        ca_file = _place(folder / channel.ca_file) if channel.ca_file else ""
        channels[name] = replace(channel, teams=tuple(channel.teams), ca_file=ca_file)
    return channels


def _sign_in(oidc: dict) -> dict:
    names = ("authorize_url", "token_url", "userinfo_url")
    if not oidc.get("server_url") and any(name in oidc for name in names):
        for name in names:
            if not oidc.get(name):
                raise SettingsError(f"oidc.{name}: set this too, or use server_url instead of the three addresses")
    for name in ("server_url", *names, "jwks_url"):
        if name in oidc:
            _web_address(f"oidc.{name}", oidc[name], secret=name != "authorize_url")
    method = oidc.get("token_auth_method", "")
    if method and method not in TOKEN_AUTH_METHODS:
        raise SettingsError(f"oidc.token_auth_method: use {' or '.join(TOKEN_AUTH_METHODS)}, or leave it out")
    if not isinstance(oidc.get("job_scopes", []), list):
        raise SettingsError("oidc.job_scopes is a list")
    return oidc


def _platform_entitlements(oidc: dict, teams: EntitlementRules) -> frozenset[str]:
    """Exact names, so nobody becomes an administrator through a pattern."""
    given = oidc.get("platform_admins", [PLATFORM_ENTITLEMENT])
    if not isinstance(given, list) or not all(isinstance(one, str) and one for one in given):
        raise SettingsError("oidc.platform_admins is a list of entitlements")
    if taken := [one for one in given if teams.parse([one])]:
        raise SettingsError(f"oidc.platform_admins: {taken[0]!r} already is a role in a team")
    return frozenset(given)


def _catalog(data: dict) -> dict:
    words = data.get("sensitivity", list(SENSITIVITY))
    good = isinstance(words, list) and words and all(isinstance(one, str) and 0 < len(one) <= 40 for one in words)
    if set(data) - {"sensitivity"} or not good or len(set(words)) < len(words):
        raise SettingsError("catalog: sensitivity is a list of different words, the least sensitive first")
    return {"sensitivity": tuple(words)}


def _logs(data: dict, hub: dict) -> dict:
    """Text is for a copy on someone's own computer, where sessions are ordinary processes. Collectors want JSON."""
    found = {"format": "text" if hub.get("spawner", "local") == "local" else "json", **data}
    if set(found) != {"format"} or found["format"] not in ("text", "json"):
        raise SettingsError("logs: set only the format, to text or json")
    return found


def _audit(data: dict, folder: Path) -> dict:
    """Records always go to the normal output. A folder adds files, for a computer without a log collector."""
    if not data:
        return {}
    if set(data) != {"folder"} or not isinstance(data["folder"], str) or not data["folder"]:
        raise SettingsError("audit: set only the folder, or leave it out")
    return {"folder": _place(folder / data["folder"])}


def _vulnerabilities(data: dict) -> dict:
    """Where to look up vulnerabilities, and what happens to a release with one that is known to be exploited."""
    addresses = ("osv_url", "kev_url", "mapping_url")
    if unknown := set(data) - {"releases", *addresses}:
        raise SettingsError(f"vulnerabilities: unknown setting {', '.join(sorted(unknown))}")
    found = {"releases": "warn", **data}
    if found["releases"] not in ("off", "warn", "refuse"):
        raise SettingsError("vulnerabilities.releases is off, warn or refuse")
    for name in addresses:
        if name in found:
            found[name] = _web_address(f"vulnerabilities.{name}", found[name])
    return found


def _sources(data: dict, organizations: dict) -> dict[str, Source]:
    known = {*organizations, *(team.key for org in organizations.values() for team in org.teams.values())}
    sources = {}
    for name, options in data.items():
        where = f"package_sources.{name}"
        if not is_slug(name):
            raise SettingsError(f"{where}: not a valid name")
        try:
            source = Source(name=name, **options)
        except TypeError as error:
            raise SettingsError(f"{where}: {error}") from None
        if source.kind not in ("conda", "pypi") or source.sign_in not in ("none", "shared", "personal"):
            raise SettingsError(f"{where}: kind is conda or pypi, and sign_in is none, shared or personal")
        if not isinstance(source.teams, list | tuple) or not isinstance(source.files, list | tuple):
            raise SettingsError(f"{where}: teams and files are lists")
        if "teams" in options and not source.teams:
            raise SettingsError(f"{where}: list at least one team, or leave teams out to allow everyone")
        for team in source.teams:
            if team not in known:
                raise SettingsError(f"{where}: no organization or team called {team!r}")
        signed_in = source.sign_in != "none"
        url = _web_address(where, source.url, signed_in)
        files = tuple(_web_address(where, address) + "/" for address in source.files)
        sources[name] = replace(source, url=url, teams=tuple(source.teams), files=files)
    return sources


def _team_packages(data: dict, sources: dict, organizations: dict, folder: Path) -> dict:
    """Where packages that teams publish are kept, and which ones other teams may use."""
    if not data:
        return {}
    if set(data) - {"folder", "share"} or not isinstance(data.get("folder"), str) or not data["folder"]:
        raise SettingsError("team_packages: set the folder, and use only folder and share")
    if "team" in sources:
        raise SettingsError("package_sources.team: that name is for each team's own packages. Use another one")
    teams = {team.key for organization in organizations.values() for team in organization.teams.values()}
    share = []
    for name, rule in data.get("share", {}).items():
        where = f"team_packages.share.{name}"
        if not isinstance(rule, dict) or set(rule) != {"team", "packages", "with"}:
            raise SettingsError(f"{where}: give the team, its packages, and who to share them with")
        if rule["team"] not in teams:
            raise SettingsError(f"{where}: no team called {rule['team']!r}")
        for key in ("packages", "with"):
            if not isinstance(rule[key], list) or not rule[key] or not all(isinstance(one, str) for one in rule[key]):
                raise SettingsError(f"{where}: {key} is a list with at least one name")
        for one in rule["with"]:
            if one not in teams and one not in organizations:
                raise SettingsError(f"{where}: no organization or team called {one!r}")
        share.append(rule)
    return {"folder": _place(folder / data["folder"]), "share": tuple(share)}


def _copies(gateway: dict, organizations: dict, storage: dict, folder: Path):
    """Where the data gateway keeps copies of what jobs read: a folder, or a place in object storage."""
    for team in (team for organization in organizations.values() for team in organization.teams.values()):
        if team.keep_inputs_days and not gateway.get("copies"):
            raise SettingsError(f"{team.key}: keep_inputs_days needs a place for the copies, so set data.copies")
        if team.keep_inputs_days and 0 < team.history_days < team.keep_inputs_days:
            raise SettingsError(f"{team.key}: history_days has to be at least keep_inputs_days, or 0")
    place = gateway.get("copies")
    if place is None:
        return
    if not isinstance(place, str) or not place:
        raise SettingsError("data.copies: use a folder, or an address such as s3://bucket/folder")
    if not place.startswith("s3://"):
        gateway["copies"] = _place(folder / place)
        return
    if not storage:
        raise SettingsError("data.copies: set object_storage too, because the copies go there")
    ours = place.removeprefix("s3://").strip("/")
    for library in _libraries(organizations, "s3"):  # or people could read the copies as tables
        theirs = storage_folder(library)
        if f"{ours}/".startswith(f"{theirs}/") or f"{theirs}/".startswith(f"{ours}/"):
            raise SettingsError(f"data.copies: {ours} and the library at {theirs} can't be inside each other")


def _package_copies(gateway: dict, organizations: dict, folder: Path):
    """The folder where the package gateway keeps its own copies of packages."""
    place = gateway.get("copies")
    for team in (team for organization in organizations.values() for team in organization.teams.values()):
        if team.keep_packages_days and not place:
            raise SettingsError(f"{team.key}: keep_packages_days needs a folder for them: set package_gateway.copies")
        if team.keep_packages_days and 0 < team.history_days < team.keep_packages_days:
            raise SettingsError(f"{team.key}: history_days has to be at least keep_packages_days, or 0")
    if place is None:
        return
    if not isinstance(place, str) or not place or "://" in place:
        raise SettingsError("package_gateway.copies: use a folder")
    gateway["copies"] = _place(folder / place)


def storage_folder(library: dict) -> str:
    """The bucket and folder of an object storage library."""
    return "/".join(part for part in (library["bucket"], library.get("prefix")) if part)


def _libraries(organizations: dict, kind: str) -> list[dict]:
    teams = [team for organization in organizations.values() for team in organization.teams.values()]
    return [library for team in teams for library in team.libraries.values() if library["kind"] == kind]


def _object_storage(options: dict, organizations: dict, folder: Path) -> dict:
    folders = sorted({storage_folder(library) for library in _libraries(organizations, "s3")})
    if not options:
        if folders:
            raise SettingsError("object_storage: set the endpoint, because a library uses object storage")
        return {}
    if set(options) - {"endpoint", "region", "ca_file"}:
        raise SettingsError("object_storage: use only endpoint, region and ca_file")
    endpoint = _web_address("object_storage.endpoint", options.get("endpoint"), secret=True)
    if urlsplit(endpoint).path:
        raise SettingsError("object_storage.endpoint: leave out the bucket, and anything else after the port")
    # Someone with the outer folder would see the inner one as a table of theirs.
    for outer in folders:
        for inner in folders:
            if inner.startswith(f"{outer}/"):
                raise SettingsError(
                    f"object_storage: {inner} is inside {outer}, so one library would show the other's data"
                )
    found = {**options, "endpoint": endpoint}
    if "ca_file" in options:
        found["ca_file"] = _place(folder / options["ca_file"])
        if not Path(found["ca_file"]).is_file():
            raise SettingsError(f"object_storage.ca_file: there is no file at {found['ca_file']}")
    return found


def _git_servers(data: dict, package_gateway: dict) -> dict[str, GitServer]:
    servers = {}
    for name, options in data.items():
        where = f"git_servers.{name}"
        if not is_slug(name):
            raise SettingsError(f"{where}: not a valid name")
        if not isinstance(options, dict) or set(options) - {"url", "client_id", "push_limit_mb", "public_pushes"}:
            raise SettingsError(f"{where}: use only url, client_id, push_limit_mb and public_pushes")
        url = _web_address(f"{where}.url", options.get("url"), secret=True)
        parts, client = urlsplit(url), options.get("client_id", "")
        if not isinstance(client, str) or not re.fullmatch(r"[A-Za-z0-9._-]*", client):
            raise SettingsError(f"{where}: client_id is the one that GitHub shows for your app")
        limit, public = options.get("push_limit_mb", 100), options.get("public_pushes", False)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= 2000:
            raise SettingsError(f"{where}: push_limit_mb is a whole number, up to 2000")
        if not isinstance(public, bool):
            raise SettingsError(f"{where}: public_pushes is true or false")
        if parts.hostname == "github.com" or (parts.hostname or "").endswith(".ghe.com"):
            api = f"{parts.scheme}://api.{parts.hostname}"
        else:
            api = f"{url}/api/v3"
        servers[name] = GitServer(name, url, client, api, limit, public)
    if servers:
        _web_address("package_gateway.url", package_gateway.get("url"))
    if len({server.url.lower() for server in servers.values()}) < len(servers):
        raise SettingsError("git_servers: two of them have the same url")
    return servers


def _team_git(where: str, options, servers: dict[str, GitServer]) -> dict[str, tuple[str, ...]]:
    if not isinstance(options, dict):
        raise SettingsError(f'{where}: name a server, such as git.github = ["our-organization"]')
    found = {}
    for name, places in options.items():
        if name not in servers:
            raise SettingsError(f"{where}: there is no server called {name!r} in git_servers")
        for place in _names(where, name, places):
            if not all(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", part) for part in place.split("/")):
                raise SettingsError(f"{where}: write {place!r} like an organization, or organization/repository")
        found[name] = tuple(place.removesuffix(".git").lower() for place in places)
    return found


def _names(where: str, key: str, value) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value):
        raise SettingsError(f"{where}: {key} must be a list of names")
    return tuple(value)


def _data_rules(data: dict, organizations: dict) -> tuple[DataRule, ...]:
    """Everything here is checked closely, because a rule that is quietly ignored would show hidden data."""
    schemas = {library["schema"] for library in _libraries(organizations, "postgres")}
    if not isinstance(data, dict):
        raise SettingsError("data.rules: give each rule a name, such as [data.rules.hide-account-numbers]")
    rules = []
    for name, options in data.items():
        where = f"data.rules.{name}"
        if not is_slug(name) or not isinstance(options, dict):
            raise SettingsError(f"{where}: not a valid rule name")
        if unknown := set(options) - {"schema", "tables", "unless", "hide", "mask", "rows_by", "rows"}:
            raise SettingsError(f"{where}: unknown setting {', '.join(sorted(unknown))}")
        if options.get("schema") not in schemas:
            raise SettingsError(f"{where}: no library uses the schema {options.get('schema')!r}")
        lists = {key: _names(where, key, options[key]) for key in ("tables", "unless", "hide") if key in options}
        if "tables" not in lists or ("*" in lists["tables"] and len(lists["tables"]) > 1):
            raise SettingsError(f'{where}: tables must list table names, or be ["*"] for every table')
        mask, rows, rows_by = options.get("mask", {}), options.get("rows", {}), options.get("rows_by", "")
        if not isinstance(mask, dict) or any(kind not in ("last4", "all") for kind in mask.values()):
            raise SettingsError(f"{where}: mask gives each column 'last4' or 'all'")
        if not isinstance(rows_by, str) or not isinstance(rows, dict) or bool(rows_by) != ("rows" in options):
            raise SettingsError(f"{where}: rows_by names a column, and rows lists the values each claim shows")
        for claim, values in rows.items():
            kinds = {type(value) for value in values} if isinstance(values, list) else set()
            if kinds not in ({str}, {int}):
                raise SettingsError(f"{where}: rows for {claim!r} must be a list of texts or of whole numbers")
        if len({type(value) for values in rows.values() for value in values}) > 1:
            raise SettingsError(f"{where}: rows can't mix texts and numbers")
        if not (lists.get("hide") or mask or rows_by):
            raise SettingsError(f"{where}: use hide, mask or rows_by, or the rule does nothing")
        rule = DataRule(
            name=name,
            schema=options["schema"],
            mask=dict(mask),
            rows_by=rows_by,
            rows={claim: tuple(values) for claim, values in rows.items()},
            **lists,
        )
        if any(not claim or len(claim) > 240 for claim in rule.claims):
            raise SettingsError(f"{where}: claims must be 1 to 240 characters long")
        rules.append(rule)
    return tuple(rules)


def _projects(data: dict, sources: dict[str, Source]) -> dict:
    if set(data) - {"enabled", "channels", "pypi_index"}:
        raise SettingsError("projects: use only enabled, channels and pypi_index")
    if data.get("enabled", True) is not True:
        return {}
    channels = data.get("channels", ["conda-forge"])
    index = data.get("pypi_index", "https://pypi.org/simple")
    if not isinstance(channels, list) or not channels or not all(isinstance(item, str) and item for item in channels):
        raise SettingsError("projects.channels: list at least one conda channel")
    # Everyone can read these addresses, in their session and in each project's files.
    for channel in channels:
        if "://" in channel:
            _web_address("projects.channels", channel)
    if index not in sources:
        _web_address("projects.pypi_index", index)
    # New projects start with these, so they have to work for every team.
    for kind, entries in (("conda", channels), ("pypi", [index])):
        for source in (sources[entry] for entry in entries if entry in sources):
            if source.kind != kind or source.teams or source.sign_in == "personal":
                raise SettingsError(f"projects: {source.name!r} must be a {kind} source that every team can use")
    return {"channels": channels, "pypi_index": index}


def load_settings(path: str | Path) -> Settings:
    path = Path(os.path.abspath(path))  # a link stays one, because Kubernetes changes where it leads
    content = path.read_bytes()
    data = tomllib.loads(content.decode())
    hub = {
        "db_schema": "statsforge",
        "environment": "dev",
        "idle_hours": 4,
        "max_hours": 0,
        "history_days": 0,
        "keep_inputs_days": 0,
        "keep_packages_days": 0,
        "matching_cycles": 3,
        "usage_days": 400,
        **data.get("hub", {}),
    }
    _hours("hub", "usage_days", hub)
    app_schema = hub["db_schema"]
    if not isinstance(app_schema, str) or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", app_schema):
        raise SettingsError("hub.db_schema: use lowercase letters, numbers and underscores")
    gateway = dict(data.get("data", {}))
    rules = gateway.pop("rules", {})
    for name, usual in (("max_connections", 10), ("reads_per_person", 4)):
        gateway[name] = value = gateway.get(name, usual)
        if not isinstance(value, int) or not 0 < value <= 500:  # True is 1, which does no harm
            raise SettingsError(f"data.{name} must be a whole number from 1 to 500")
    hub["database_url"] = _database_address("hub.database_url", hub.get("database_url"))
    for name in ("database_read_url", "database_write_url"):
        gateway[name] = _database_address(f"data.{name}", gateway.get(name))
    catalog = load_packs(path.parent / hub.get("packs_dir", "packs"))

    enabled = data.get("platform", {}).get("packs", [])
    for name in enabled:
        if name not in catalog:
            raise SettingsError(f"platform.packs: no pack called {name!r}")

    if not is_slug(hub["environment"]):
        raise SettingsError("hub.environment: use a short name in lowercase, such as dev, sit, uat or prod")
    email = _email(data.get("email", {}), path.parent)
    names = {org: {"teams": found.get("teams", {})} for org, found in data.get("organizations", {}).items()}
    channels = _channels(data.get("alert_channels", {}), names, path.parent)
    git_servers = _git_servers(data.get("git_servers", {}), data.get("package_gateway", {}))
    kubernetes = data.get("kubernetes", {})
    team_size = _size("kubernetes", "team_size", kubernetes.get("team_size", "50Gi"))
    _size("kubernetes", "home_size", kubernetes.get("home_size", "10Gi"))
    _size("kubernetes", "scratch_size", kubernetes.get("scratch_size", "20Gi"))
    organizations = {}
    for org_name, org in data.get("organizations", {}).items():
        where = f"organizations.{org_name}"
        if not is_slug(org_name):
            raise SettingsError(f"{where}: not a valid name")
        packs = tuple(org.get("packs", []))
        for name in packs:
            if name not in enabled:
                raise SettingsError(f"{where}: pack {name!r} is not enabled in platform.packs")
        teams = {}
        for team_name, team in org.get("teams", {}).items():
            here = f"{where}.teams.{team_name}"
            if not is_slug(team_name):
                raise SettingsError(f"{here}: not a valid name")
            teams[team_name] = Team(
                organization=org_name,
                name=team_name,
                title=team.get("title", team_name),
                max_sessions=_positive(here, team, "max_sessions", 5),
                **_resources(here, team),
                idle_hours=_hours(here, "idle_hours", team, org, hub),
                max_hours=_hours(here, "max_hours", team, org, hub),
                history_days=_hours(here, "history_days", team, org, hub),
                keep_inputs_days=_hours(here, "keep_inputs_days", team, org, hub),
                keep_packages_days=_hours(here, "keep_packages_days", team, org, hub),
                matching_cycles=_cycles(here, team, org, hub),
                storage_size=_size(here, "storage_size", team.get("storage_size", team_size)),
                jobs=_jobs(f"{here}.jobs", f"{org_name}/{team_name}", team.get("jobs"), email, channels),
                git=_team_git(f"{here}.git", team.get("git", {}), git_servers),
                libraries={
                    name: _library(f"{here}.libraries.{name}", library, app_schema)
                    for name, library in team.get("libraries", {}).items()
                },
            )
        organizations[org_name] = Organization(
            name=org_name,
            title=org.get("title", org_name),
            max_sessions=_positive(where, org, "max_sessions", 20),
            packs=packs,
            teams=teams,
            projects=org.get("projects", True) is True,
        )

    _copies(gateway, organizations, data.get("object_storage", {}), path.parent)

    clients = [team.jobs.client_id for org in organizations.values() for team in org.teams.values() if team.jobs]
    if len(set(clients)) < len(clients):
        raise SettingsError("jobs: each team needs a client_id of its own, or one team's jobs could act for another")

    oidc = _sign_in(data.get("oidc", {}))
    accounts = [team.jobs for org in organizations.values() for team in org.teams.values() if team.jobs]
    callers = {one for account in accounts for one in (*account.schedulers, *account.releasers)}
    if any(account.releasers for account in accounts) and "environment" not in data.get("hub", {}):
        raise SettingsError("hub.environment: say which one this is, such as uat or prod, because releases come here")
    if callers & {*clients, oidc.get("client_id")}:
        raise SettingsError("jobs: schedulers and releasers need a client_id of their own, not one of people or jobs")
    if oidc.get("client_id") in clients:
        raise SettingsError("jobs: use a client_id of its own, and not the one that people sign in with")
    try:
        entitlements = EntitlementRules(
            oidc.get("entitlements_pattern", DEFAULT_PATTERN), oidc.get("entitlement_names", {})
        )
    except (ValueError, AttributeError) as error:
        raise SettingsError(f"oidc: {error}") from None
    for membership in entitlements.named:
        known = organizations.get(membership.organization)
        if not known or membership.team not in known.teams:
            raise SettingsError(f"oidc.entitlement_names: no team called {membership.key!r}")

    package_gateway = dict(data.get("package_gateway", {}))
    _package_copies(package_gateway, organizations, path.parent)
    sources = _sources(data.get("package_sources", {}), organizations)
    team_packages = _team_packages(data.get("team_packages", {}), sources, organizations, path.parent)
    if sources or team_packages:
        _web_address("package_gateway.url", package_gateway.get("url"))

    return Settings(
        path=path,
        hub=hub,
        oidc=oidc,
        entitlements=entitlements,
        kubernetes=kubernetes,
        data=gateway,
        dev=data.get("dev", {}),
        projects=_projects(data.get("projects", {}), sources),
        package_gateway=package_gateway,
        sources=sources,
        packs={name: catalog[name] for name in enabled},
        organizations=organizations,
        rules=_data_rules(rules, organizations),
        object_storage=_object_storage(data.get("object_storage", {}), organizations, path.parent),
        team_packages=team_packages,
        email=email,
        channels=channels,
        git_servers=git_servers,
        platform_entitlements=_platform_entitlements(oidc, entitlements),
        vulnerabilities=_vulnerabilities(data.get("vulnerabilities", {})),
        catalog=_catalog(data.get("catalog", {})),
        logs=_logs(data.get("logs", {}), hub),
        audit=_audit(data.get("audit", {}), path.parent),
        fingerprint=hashlib.sha256(content).hexdigest(),
    )
