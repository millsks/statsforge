import re
import shutil
from pathlib import Path

import pytest
from statsforge_hub.launch import LaunchDenied, available_teams, resolve_launch, safe_name
from statsforge_hub.settings import SettingsError, load_settings, storage_folder

ROOT = Path(__file__).parents[3]
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"


@pytest.fixture
def settings():
    return load_settings(ROOT / "statsforge.toml")


def launch(settings, groups, team, pack="data-science", running=()):
    return resolve_launch(settings, "ana", groups, {"team": team, "pack": pack}, running)


def test_member_gets_their_own_team(settings):
    result = launch(settings, [FRAUD], FRAUD)
    assert result.team.key == FRAUD
    assert set(result.team.libraries) == {"fraud", "warehouse"}
    assert result.can_write is False
    assert launch(settings, [FRAUD, FRAUD + ":reader"], FRAUD).can_write is False
    assert launch(settings, [FRAUD, FRAUD + ":member"], FRAUD).can_write is True
    assert launch(settings, [FRAUD, CREDIT + ":member"], FRAUD).can_write is False
    # Someone with both roles gets the higher one.
    assert launch(settings, [FRAUD, FRAUD + ":reader", FRAUD + ":member"], FRAUD).can_write is True


@pytest.mark.parametrize("team", [CREDIT, "", None, "retail-banking", FRAUD + "/", ["x"], "../" + FRAUD])
def test_any_other_team_is_refused(settings, team):
    with pytest.raises(LaunchDenied):
        launch(settings, [FRAUD], team)


def test_team_without_settings_waits_for_an_administrator(settings):
    assert available_teams(settings, ["retail-banking/new-team"]) == []
    with pytest.raises(LaunchDenied):
        launch(settings, ["retail-banking/new-team"], "retail-banking/new-team")


@pytest.mark.parametrize("pack", ["data-engineering", "nope", "", None, ["data-science"]])
def test_pack_must_be_allowed_for_the_organization(settings, pack):
    with pytest.raises(LaunchDenied):
        launch(settings, [FRAUD], FRAUD, pack)


def test_session_limits(settings):
    launch(settings, [FRAUD], FRAUD, running=[FRAUD] * 4 + [CREDIT] * 30)
    with pytest.raises(LaunchDenied, match="Fraud Analytics"):
        launch(settings, [FRAUD], FRAUD, running=[FRAUD] * 5)
    with pytest.raises(LaunchDenied, match="Retail Banking"):
        launch(settings, [FRAUD], FRAUD, running=["retail-banking/another"] * 20)


def test_safe_names_never_collide():
    names = ["ana", "Ana", "ana@x.com", "ana-x.com", "ana-x-com", "../ana", "..", "", "a--b", "a-b", "é", "a" * 41]
    slugs = [safe_name(name) for name in names]
    assert len(set(slugs)) == len(names)
    assert all(set(slug) <= set("abcdefghijklmnopqrstuvwxyz0123456789-") and slug for slug in slugs)
    assert safe_name(safe_name("Ana")) != safe_name("Ana")


@pytest.mark.parametrize(
    "text",
    [
        '[platform]\npacks = ["missing"]',
        '[organizations."Bad Name"]',
        '[organizations.a]\npacks = ["data-science"]',
        "[organizations.a.teams.b]\nmax_sessions = 0",
        '[oidc]\nentitlements_pattern = "sf-{organization}-{team}-{role}"',
        '[oidc]\nauthorize_url = "https://sso.example.com/a"\ntoken_url = "https://sso.example.com/t"',
        '[oidc]\nserver_url = "sso.example.com"',
        '[oidc]\nserver_url = "http://sso.example.com"',
        '[oidc]\nserver_url = "https://sso.example.com"\ntoken_auth_method = "basic"',
        '[oidc.entitlement_names]\nx = "retail-banking/no-such-team:member"',
        '[organizations.a.teams.b]\nlibraries.x = { kind = "sas" }',
        '[organizations.a.teams.b]\nlibraries.x = { kind = "postgres" }',
        '[organizations.a.teams.b]\nlibraries.x = { kind = "postgres", schema = "statsforge" }',
        '[organizations.a.teams.b]\nlibraries.x = { kind = "postgres", schema = "Statsforge" }',
        '[organizations.a.teams.b]\nlibraries.x = { kind = "postgres", schema = "x", url = "secret" }',
        '[organizations.a.teams.b]\nlibraries.x = { kind = "postgres", schema = "x", access = "all" }',
        '[organizations.a.teams.b]\nlibraries.x = { kind = "postgres", schema = "pg_catalog" }',
    ],
)
def test_bad_settings_stop_the_hub(tmp_path, text):
    (tmp_path / "statsforge.toml").write_text(f'{text}\n[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"')
    with pytest.raises(SettingsError):
        load_settings(tmp_path / "statsforge.toml")


@pytest.mark.parametrize(
    "text",
    [
        "[projects]\nchannels = []",
        '[projects]\npypi_index = "pypi"',
        '[projects]\nchannels = ["https://user:secret@conda.example.com/x"]',
        '[projects]\nchanels = ["conda-forge"]',
    ],
)
def test_bad_project_sources_stop_the_hub(tmp_path, text):
    (tmp_path / "statsforge.toml").write_text(f'{text}\n[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"')
    with pytest.raises(SettingsError, match="projects"):
        load_settings(tmp_path / "statsforge.toml")


def test_an_organization_can_turn_projects_off(tmp_path):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    text = text.replace('title = "Retail Banking"', 'title = "Retail Banking"\nprojects = false')
    text = text.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"')
    (tmp_path / "statsforge.toml").write_text(text, encoding="utf-8")
    settings = load_settings(tmp_path / "statsforge.toml")
    assert settings.projects_for(settings.team(FRAUD)) is None
    assert settings.projects_for(settings.team(CREDIT))["channels"] == ["http://127.0.0.1:8083/conda/conda-forge"]


def load(tmp_path, text):
    shutil.copytree(ROOT / "packs", tmp_path / "packs", dirs_exist_ok=True)
    (tmp_path / "statsforge.toml").write_text(text, encoding="utf-8")
    return load_settings(tmp_path / "statsforge.toml")


def with_settings(tmp_path, team="", org="", hub=""):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8").replace("idle_hours = 4 ", f"{hub} ")
    text = text.replace('title = "Retail Banking"', f'title = "Retail Banking"\n{org}')
    text = text.replace('title = "Fraud Analytics"', f'title = "Fraud Analytics"\n{team}')
    settings = load(tmp_path, text)
    return settings.team(FRAUD), settings.team(CREDIT)


def test_the_closest_time_limit_wins(tmp_path):
    fraud, credit = with_settings(tmp_path)
    assert (fraud.idle_hours, fraud.max_hours) == (credit.idle_hours, credit.max_hours) == (4, 0)
    fraud, credit = with_settings(tmp_path, hub="idle_hours = 8\nmax_hours = 72")
    assert (fraud.idle_hours, fraud.max_hours) == (credit.idle_hours, credit.max_hours) == (8, 72)
    fraud, credit = with_settings(tmp_path, org="idle_hours = 2.5")
    assert (fraud.idle_hours, credit.idle_hours) == (2.5, 4)
    fraud, _ = with_settings(tmp_path, org="idle_hours = 2", team="idle_hours = 0")
    assert fraud.idle_hours == 0


def test_sessions_reserve_less_than_their_limit(tmp_path):
    fraud, _ = with_settings(tmp_path)
    assert (fraud.cpu_request, fraud.mem_request, fraud.cpu_limit, fraud.mem_limit) == (0.25, "1G", 2, "4G")
    fraud, _ = with_settings(tmp_path, team='cpu_request = 2\nmem_request = "4G"')
    assert (fraud.cpu_request, fraud.mem_request) == (2, "4G")


@pytest.mark.parametrize(
    "team",
    ["idle_hours = -1", "idle_hours = true", 'max_hours = "8"', "cpu_request = 3", 'mem_request = "5G"']
    + [
        'storage_size = "0Gi"',
        "storage_size = 50",
        'storage_size = "big"',
        'mem_request = "4097M"',
        'mem_request = "lots"',
        'mem_request = "0G"',
        "mem_request = 1",
    ],
)
def test_wrong_limits_are_refused(tmp_path, team):
    with pytest.raises(SettingsError, match="fraud-analytics"):
        with_settings(tmp_path, team=team)


def test_a_small_limit_lowers_what_is_reserved(tmp_path):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8").replace("cpu_limit = 2", "cpu_limit = 0.1")
    team = load(tmp_path, text.replace('mem_limit = "4G"', 'mem_limit = "512M"')).team(FRAUD)
    assert (team.cpu_request, team.mem_request) == (0.1, "512M")


def with_rule(tmp_path, rule, name="limit"):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    return load(tmp_path, f"{text}\n[data.rules.{name}]\n{rule}").rules


def test_data_rules(tmp_path):
    assert load_settings(ROOT / "statsforge.toml").rules == ()
    rule = 'schema = "fraud"\ntables = ["alerts"]\nunless = ["all"]\nmask = { account = "last4" }\n'
    rule += 'rows_by = "region"\nrows = { "app:east" = ["EAST"], "app:west" = ["WEST", "NORTH"] }'
    (found,) = with_rule(tmp_path, rule)
    assert (found.name, found.unless, found.rows["app:west"]) == ("limit", ("all",), ("WEST", "NORTH"))
    assert found.claims == {"all", "app:east", "app:west"}
    assert found.covers("ALERTS") and not found.covers("alerts2")
    assert with_rule(tmp_path, 'schema = "fraud"\ntables = ["*"]\nhide = ["ssn"]')[0].covers("anything")


@pytest.mark.parametrize(
    "rule",
    [
        'tables = ["a"]\nhide = ["x"]',
        'schema = "frraud"\ntables = ["a"]\nhide = ["x"]',
        'schema = "fraud"\nhide = ["x"]',
        'schema = "fraud"\ntables = "a"\nhide = ["x"]',
        'schema = "fraud"\ntables = []\nhide = ["x"]',
        'schema = "fraud"\ntables = ["*", "a"]\nhide = ["x"]',
        'schema = "fraud"\ntables = ["a"]',
        'schema = "fraud"\ntables = ["a"]\nhide = "x"',
        'schema = "fraud"\ntables = ["a"]\nhidden = ["x"]',
        'schema = "fraud"\ntables = ["a"]\nmask = { x = "last5" }',
        'schema = "fraud"\ntables = ["a"]\nmask = ["x"]',
        'schema = "fraud"\ntables = ["a"]\nhide = ["x"]\nunless = "all"',
        'schema = "fraud"\ntables = ["a"]\nrows_by = "x"',
        'schema = "fraud"\ntables = ["a"]\nrows = { c = ["x"] }',
        'schema = "fraud"\ntables = ["a"]\nrows_by = "x"\nrows = { c = "x" }',
        'schema = "fraud"\ntables = ["a"]\nrows_by = "x"\nrows = { c = [] }',
        'schema = "fraud"\ntables = ["a"]\nrows_by = "x"\nrows = { c = [true] }',
        'schema = "fraud"\ntables = ["a"]\nrows_by = "x"\nrows = { c = ["x"], d = [1] }',
        'schema = "fraud"\ntables = ["a"]\nhide = ["x"]\nunless = ["%s"]' % ("c" * 241),
    ],
)
def test_a_wrong_data_rule_stops_the_hub(tmp_path, rule):
    with pytest.raises(SettingsError, match="data.rules.limit"):
        with_rule(tmp_path, rule)


STORAGE = '[object_storage]\nendpoint = "https://grid.example.com:10443"\n'


def with_storage(
    tmp_path, fraud='bucket = "data", prefix = "fraud"', credit='bucket = "data", prefix = "credit"', top=STORAGE
):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    for title, library in (("Fraud Analytics", fraud), ("Credit Risk", credit)):
        text = text.replace(f'title = "{title}"', f'title = "{title}"\nlibraries.lake = {{ kind = "s3", {library} }}')
    return load(tmp_path, f"{text}\n{top}")


def test_object_storage_libraries(tmp_path):
    settings = with_storage(tmp_path)
    assert settings.object_storage == {"endpoint": "https://grid.example.com:10443"}
    assert sorted(storage_folder(library) for library in settings.libraries("s3")) == ["data/credit", "data/fraud"]
    # The same folder can be shared on purpose, and similar names don't overlap.
    with_storage(tmp_path, credit='bucket = "data", prefix = "fraud", access = "read"')
    with_storage(tmp_path, credit='bucket = "data", prefix = "fraud2"')
    with_storage(tmp_path, 'bucket = "one-bucket"', 'bucket = "another"')
    (tmp_path / "ca.pem").write_text("x")
    found = with_storage(tmp_path, top=STORAGE + 'ca_file = "ca.pem"').object_storage["ca_file"]
    assert Path(found) == (tmp_path / "ca.pem").resolve()


@pytest.mark.parametrize(
    "change",
    [
        {"credit": 'bucket = "data"'},  # holds the other team's folder
        {"credit": 'bucket = "data", prefix = "fraud/inner"'},
        {"credit": 'bucket = "data", prefix = "../fraud"'},
        {"credit": 'bucket = "data", prefix = "x//y"'},
        {"credit": 'bucket = "data", prefix = "/x"'},
        {"credit": 'bucket = "data", prefix = ""'},
        {"credit": 'bucket = "data/fraud"'},
        {"credit": 'prefix = "x"'},
        {"credit": 'bucket = "data", prefix = "x", access = "all"'},
        {"credit": 'bucket = "data", prefix = "x", key = "secret"'},
        {"top": ""},
        {"top": '[object_storage]\nendpoint = "http://grid.example.com"'},
        {"top": '[object_storage]\nendpoint = "https://key:secret@grid.example.com"'},
        {"top": '[object_storage]\nendpoint = "https://grid.example.com/bucket"'},
        {"top": STORAGE + 'secret_key = "x"'},
        {"top": STORAGE + 'ca_file = "missing.pem"'},
    ],
)
def test_wrong_object_storage_settings_stop_the_hub(tmp_path, change):
    with pytest.raises(SettingsError, match="object.storage|like a folder"):
        with_storage(tmp_path, **change)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("jobs = {}", "client_id"),
        ('jobs.client_id = ""', "client_id"),
        ('jobs = { client_id = "a", secret = "b" }', "use only"),
        ('jobs = { client_id = "a", max_running = 0 }', "positive"),
        ('jobs = { client_id = "a", max_running = 1.5 }', "whole"),
        ('jobs = { client_id = "a", max_hours = -1 }', "positive"),
        ("jobs = true", "use only"),
        ('jobs = { client_id = "a", schedulers = "x" }', "list of client IDs"),
        ('jobs = { client_id = "a", releases_only = "yes" }', "true or false"),
        ('jobs = { client_id = "a", releasers = ["a"] }', "client_id of their own"),
        ('jobs = { client_id = "a", schedulers = ["a"] }', "client_id of their own"),
        ('jobs = { client_id = "a", schedulers = ["statsforge-dev"] }', "client_id of their own"),
        ('jobs.client_id = "statsforge-dev-credit-jobs"', "client_id of its own"),
        ('jobs.client_id = "statsforge-dev"', "people sign in with"),
    ],
)
def test_a_teams_job_account_has_to_make_sense(tmp_path, line, message):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    text = text.replace("jobs.schedulers", "# jobs.schedulers").replace("jobs.releasers", "# jobs.releasers")
    before = 'jobs.client_id = "statsforge-dev-fraud-jobs"'
    assert before in text
    (tmp_path / "statsforge.toml").write_text(text.replace(before, line), encoding="utf-8")
    (tmp_path / "packs").symlink_to(ROOT / "packs")
    with pytest.raises(SettingsError, match=message):
        load_settings(tmp_path / "statsforge.toml")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('server = "127.0.0.1"', "", "email.server"),
        ('server = "127.0.0.1"', 'server = "https://mail"', "email.server"),
        ('security = "none"', 'security = "ssl"', "email.security"),
        ('security = "none"', 'security = "none"\nusername = "me"', "without encryption"),
        ("port = 8025", "port = true", "email.port"),
        ('sender = "statsforge@example.com"', 'sender = "Statsforge"', "email.sender"),
        ('domains = ["example.com"]', "", "email.domains"),
        ('domains = ["example.com"]', 'domains = ["example.com"]\npassword = "x"', "unknown setting password"),
        ('jobs.client_id = "statsforge-dev-fraud-jobs"', 'jobs = { client_id = "a", notify = ["x@y.org"] }', "x@y.org"),
        (
            'jobs.client_id = "statsforge-dev-fraud-jobs"',
            'jobs = { client_id = "a", notify = "x" }',
            "notify is a list",
        ),
    ],
)
def test_the_mail_server_has_to_make_sense(tmp_path, old, new, message):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    text = text.replace("jobs.schedulers", "# jobs.schedulers").replace("jobs.releasers", "# jobs.releasers")
    assert old in text
    (tmp_path / "statsforge.toml").write_text(text.replace(old, new), encoding="utf-8")
    (tmp_path / "packs").symlink_to(ROOT / "packs")
    with pytest.raises(SettingsError, match=message):
        load_settings(tmp_path / "statsforge.toml")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('kind = "irc"', "kind is"),
        ('kind = "slack"\nurl = "https://hooks.slack.com/x"', "goes in a secret called ops"),
        ('kind = "teams"\nsecret = "x"', "secret"),
        ('kind = "api"', "https://"),
        ('kind = "api"\nurl = "http://example.com"', "https://"),
        ('kind = "api"\nurl = "https://example.com/{secret}"', "end up in logs"),
        ('kind = "api"\nurl = "https://example.com"\nbody = "x"', "are tables"),
        ('kind = "slack"\nteams = ["nowhere"]', "teams is a list"),
    ],
)
def test_alert_channels_have_to_make_sense(tmp_path, text, message):
    settings = (ROOT / "statsforge.toml").read_text(encoding="utf-8") + f"\n[alert_channels.ops]\n{text}\n"
    (tmp_path / "statsforge.toml").write_text(settings, encoding="utf-8")
    (tmp_path / "packs").symlink_to(ROOT / "packs")
    with pytest.raises(SettingsError, match=message):
        load_settings(tmp_path / "statsforge.toml")


def test_an_environment_that_takes_releases_has_a_name(tmp_path):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    (tmp_path / "packs").symlink_to(ROOT / "packs")
    for environment, message in (("", "say which one"), ('environment = "Prod 1"', "short name")):
        changed = re.sub(r"^environment = .*", environment, text, count=1, flags=re.M)
        (tmp_path / "statsforge.toml").write_text(changed, encoding="utf-8")
        with pytest.raises(SettingsError, match=message):
            load_settings(tmp_path / "statsforge.toml")
