"""How results are linked with what they were made from."""

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy
from tornado import web

pytest.importorskip("cronsim", reason="The hub doesn't run here")

from statsforge_hub import history
from statsforge_hub.history import EVENTS, MAKERS, HistoryStore, by_hand_id, table_place
from statsforge_hub.history_api import Records
from statsforge_hub.settings import SettingsError, load_settings

ROOT = Path(__file__).parents[3]
SETTINGS = load_settings(ROOT / "statsforge.toml")
FRAUD = SETTINGS.team("retail-banking/fraud-analytics")


@pytest.fixture
def store(tmp_path):
    found = HistoryStore(f"sqlite:///{tmp_path}/hub.sqlite", SETTINGS)
    yield found
    found.engine.dispose()


def maker(name, team=FRAUD.key, kind="by hand", **more):
    empty = dict.fromkeys(
        ("job", "release", "commit", "source", "code_hash", "lock_hash", "pack", "image", "platform", "file"), ""
    )
    return empty | {"id": name, "team": team, "person": "ana", "kind": kind, "due": None, "about": "{}"} | more


def event(kind, table, fingerprint="1", **more):
    about = {"kind": kind, "place": f"postgres:fraud/{table}", "name": f"warehouse.{table}", "asked": "{}"}
    return about | {"asked_hash": "", "rows": 1, "fingerprint": fingerprint, "limited": False, "reported": False} | more


def names(events):
    return [one["name"].partition(".")[2] for one in events]


def place(table):
    return f"postgres:fraud/{table}"


def test_a_table_leads_back_to_what_was_read_before_it(store):
    first, second = maker("a"), maker("b")
    store.add(first, [event("read", "raw"), event("read", "raw"), event("save", "clean"), event("read", "later")])
    store.add(second, [event("read", "clean"), event("save", "report"), event("read", "raw")])
    (clean,) = store.made(FRAUD.key, place=place("clean"))
    assert names(clean["read"]) == ["raw"] and clean["by"]["id"] == "a" and clean["read"][0]["times"] == 2
    (report,) = store.made(FRAUD.key, place=place("report"))
    assert names(report["read"]) == ["clean"] and report["read"][0]["saved_since"] == 0
    # Forward. Whoever read "raw" after saving didn't use it for that.
    assert names(store.used(FRAUD.key, place("raw"))) == ["clean"]
    assert names(store.used(FRAUD.key, place("clean"))) == ["report"] and store.used(FRAUD.key, place("later")) == []
    # Someone saves the source again, so the report is behind.
    store.add(first, [event("save", "clean", "2")])
    (report,) = store.made(FRAUD.key, place=place("report"))
    assert report["read"][0]["saved_since"] == 1
    assert [one["fingerprint"] for one in store.made(FRAUD.key, place=place("clean"))] == ["2", "1"]


def test_teams_see_only_their_own(store):
    store.add(maker("a"), [event("read", "raw"), event("save", "clean")])
    assert store.made("other/team", place=place("clean")) == [] and store.used("other/team", place("raw")) == []
    assert store.made("other/team", maker="a") == []


def test_what_a_session_says_later_changes_nothing(store):
    store.add(maker("a"), [])
    store.describe("a", FRAUD.key, "home/one.ipynb", {"commit": "abc"})
    store.describe("a", FRAUD.key, "home/two.ipynb", {})
    store.add(maker("job", kind="job", file="real.py"), [event("save", "clean")])
    store.describe("job", FRAUD.key, "fake.py", {})
    store.describe("a", "other/team", "x", {})
    with store.engine.connect() as connection:
        assert store._maker(connection, "a")["file"] == "home/one.ipynb"
        assert store._maker(connection, "job")["file"] == "real.py"
    # A second maker with a known name doesn't replace the first.
    store.add(maker("job", kind="job", file="other.py"), [])
    with store.engine.connect() as connection:
        assert store._maker(connection, "job")["file"] == "real.py"


def test_programs_in_one_session_are_apart():
    same = "team", "ana", "", "2026-12-30T12:00:00Z"
    assert by_hand_id(*same, "a") != by_hand_id(*same, "b") and by_hand_id(*same, "a") == by_hand_id(*same, "a")
    assert by_hand_id("team", "ben", *same[2:], "a") != by_hand_id(*same, "a")


def test_old_records_go_only_if_the_settings_say_so(store, monkeypatch):
    store.add(maker("a"), [event("read", "raw"), event("save", "clean")])
    with store.engine.begin() as connection:
        long_ago = history.now() - timedelta(days=40)
        connection.execute(sqlalchemy.update(EVENTS).values(last_at=long_ago))
        connection.execute(sqlalchemy.update(history.MAKERS).values(created=long_ago))
    store.forget_old()
    assert store.made(FRAUD.key, place=place("clean"))

    def keep(days):
        organization = SETTINGS.organizations["retail-banking"]
        teams = organization.teams | {"fraud-analytics": replace(FRAUD, history_days=days)}
        store.settings = replace(SETTINGS, organizations={"retail-banking": replace(organization, teams=teams)})
        store.forget_old()

    keep(60)
    assert store.made(FRAUD.key, place=place("clean"))
    keep(30)
    with store.engine.connect() as connection:
        for table in (EVENTS, history.MAKERS):
            assert connection.execute(sqlalchemy.select(sqlalchemy.func.count()).select_from(table)).scalar() == 0


def test_the_closest_setting_decides_how_long(tmp_path):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    text = text.replace("[hub]", f'[hub]\nhistory_days = 400\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    text = text.replace('title = "Fraud Analytics"', 'title = "Fraud Analytics"\nhistory_days = 2600')
    file = tmp_path / "statsforge.toml"
    file.write_text(text, encoding="utf-8")
    settings = load_settings(file)
    assert settings.team(FRAUD.key).history_days == 2600
    assert settings.team("commercial-banking/credit-risk").history_days == 400
    file.write_text(text.replace("history_days = 400", "history_days = -1"), encoding="utf-8")
    with pytest.raises(SettingsError, match="history_days"):
        load_settings(file)


def test_two_names_for_one_place_are_one_table():
    other = replace(FRAUD, name="other", libraries={"theirs": FRAUD.libraries["warehouse"]})
    assert table_place(FRAUD, "warehouse", "Alerts") == table_place(other, "theirs", "alerts") == place("alerts")


def test_messages_that_arrive_in_the_wrong_order(store):
    """A report is told by the session at once, and a read before it by the gateway a moment later."""
    began, saved = history.now(), history.now() + timedelta(seconds=1)
    store.add(maker("a"), [event("report", "file", place="report:x", at=saved)])
    store.add(maker("a"), [event("read", "raw", at=began)])
    assert names(store.made(FRAUD.key, place="report:x")[0]["read"]) == ["raw"]
    assert names(store.used(FRAUD.key, place("raw"))) == ["file"]


# --- Doing a run again


def run_of(**more):
    usual = {"id": "1" * 16, "team": FRAUD.key, "job_name": "daily", "release": "", "code_hash": "c", "lock_hash": ""}
    usual |= {"file": "daily.py", "due": history.now(), "project": "", "time_zone": "", "repeat_of": "", "inputs": ""}
    return usual | {"pack": "data-science", "parameters": {"n": 1}, "claims": {"app:east"}, "code": b"print(1)"} | more


def test_the_code_of_a_run_is_kept_once(store):
    store.start(run_of(), None, "image:1")
    store.start(run_of(id="2" * 16), None, "image:1")
    release = {"bundle": b"all of it", "commit": "abc", "source": "https://git.example.com/a"}
    store.start(run_of(id="3" * 16, release="reports 1", code=b"one file"), release, "")
    store.start(run_of(id="4" * 16, release="reports 1", code=b"-", repeat_of="3" * 16, inputs="now"), None, "")
    assert store.code_of("1" * 16) == b"print(1)" and store.bundle_of("1" * 16) == b""
    assert store.bundle_of("3" * 16) == store.bundle_of("4" * 16) == b"all of it"
    assert store.maker("4" * 16)["commit"] == "abc" and store.claims_of("1" * 16) == {"app:east"}
    with store.engine.connect() as connection:
        count = sqlalchemy.select(sqlalchemy.func.count()).select_from(history.CODE)
        assert connection.execute(count).scalar() == 2
    assert store.code_of("5" * 16) == b"" and store.claims_of("5" * 16) == frozenset()


def test_what_two_runs_have_in_common(store):
    first, again = "1" * 16, "2" * 16
    store.start(run_of(), None, "")
    store.start(run_of(id=again, code=b"-", repeat_of=first, inputs="now"), None, "")
    # It reads its own table again too, which shows only among what was saved.
    store.add(
        maker(first, kind="job"), [event("read", "a"), event("read", "b"), event("save", "x"), event("read", "x")]
    )
    store.add(maker(first, kind="job"), [event("save", "y")])
    store.add(maker(again, kind="job"), [event("read", "a"), event("read", "b", "2", rows=5), event("check", "x")])
    store.add(maker(again, kind="job"), [event("read", "x", "files"), event("check", "z")])
    found = store.compare(store.maker(again))
    assert [(one["name"], one["result"]) for one in found["read"]] == [
        *(("warehouse.a", "same"), ("warehouse.b", "different")),
    ]
    assert (found["read"][1]["rows_then"], found["read"][1]["rows_now"]) == (1, 5)
    assert [(one["name"].partition(".")[2], one["result"]) for one in found["saved"]] == [
        *(("x", "same"), ("y", "missing"), ("z", "new")),
    ]
    # An earlier version made fingerprints of another kind. That isn't a change of the data.
    store.add(maker(first, kind="job"), [event("read", "c", "rows:1"), event("read", "d", "table:1")])
    store.add(maker(again, kind="job"), [event("read", "c", "table:1"), event("read", "d", "table:2")])
    found = store.compare(store.maker(again))["read"]
    assert [one["result"] for one in found if one["name"] in ("warehouse.c", "warehouse.d")] == ["unknown", "different"]
    # Nothing was saved the second time, so it isn't how these tables were made.
    assert [one["by"]["id"] for one in store.made(FRAUD.key, place=place("x"))] == [first]
    assert store.made(FRAUD.key, place=place("z")) == [] and names(store.used(FRAUD.key, place("a"))) == ["y", "x"]


def test_how_long_copies_are_needed(store):
    store.add(maker("a"), [event("read", "raw", copy="old"), event("read", "raw", "2", copy="new")])
    with store.engine.begin() as connection:
        long_ago = history.now() - timedelta(days=40)
        connection.execute(sqlalchemy.update(EVENTS).where(EVENTS.c.copy == "old").values(last_at=long_ago))
    keeps = replace(FRAUD, keep_inputs_days=30)
    assert store.not_needed(keeps, ["old", "new", "unknown"]) == ["old", "unknown"]
    assert store.not_needed(replace(FRAUD, keep_inputs_days=60), ["old", "new"]) == []
    assert store.not_needed(FRAUD, ["old"]) == []  # turned off, which deletes nothing


@pytest.mark.parametrize(
    ("team", "data", "message"),
    [
        ("keep_inputs_days = 30", "", "set data.copies"),
        ("keep_inputs_days = 30\nhistory_days = 20", 'copies = "copies"', "at least keep_inputs_days"),
        ("", 'copies = "s3://bucket/copies"', "object_storage too"),
        ("", "copies = 1", "use a folder"),
        ("keep_inputs_days = 30", 'copies = "copies"', ""),
    ],
)
def test_settings_for_copies(tmp_path, team, data, message):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    text = text.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    text = text.replace('title = "Fraud Analytics"', f'title = "Fraud Analytics"\n{team}').replace(
        "[data]", f"[data]\n{data}"
    )
    file = tmp_path / "statsforge.toml"
    file.write_text(text, encoding="utf-8")
    if message:
        with pytest.raises(SettingsError, match=message):
            load_settings(file)
    else:
        settings = load_settings(file)
        assert settings.data["copies"] == str(tmp_path.resolve() / "copies")
        assert settings.team(FRAUD.key).keep_inputs_days == 30


def test_copies_are_not_a_library(tmp_path):
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    text = text.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    lake = 'libraries.lake = { kind = "s3", bucket = "analytics", prefix = "fraud" }'
    text = text.replace('title = "Fraud Analytics"', f'title = "Fraud Analytics"\n{lake}')
    text = text.replace("[data]", '[data]\ncopies = "s3://analytics/fraud/copies"')
    file = tmp_path / "statsforge.toml"
    file.write_text(text + '\n[object_storage]\nendpoint = "https://s3.example.com"\n', encoding="utf-8")
    with pytest.raises(SettingsError, match="can't be inside each other"):
        load_settings(file)


def test_many_programs_at_once(store):
    one, two = maker("a"), maker("b")
    store.add_all([(one, event("read", "raw")), (two, event("read", "raw")), (one, event("save", "clean"))])
    (clean,) = store.made(FRAUD.key, place=place("clean"))
    assert clean["by"]["id"] == "a" and names(clean["read"]) == ["raw"]
    store.add_all([])


def test_a_program_that_two_sides_speak_of_at_the_same_moment(store):
    """The gateway's records are stored beside the hub's other work, so a session's can arrive meanwhile."""
    with ThreadPoolExecutor(8) as threads:
        for number in range(20):
            one = maker(f"m{number}")
            list(threads.map(lambda table, one=one: store.add(one, [event("save", table)]), ("x", "y", "z", "w")))
    with store.engine.connect() as connection:
        counted = (sqlalchemy.select(sqlalchemy.func.count()).select_from(table) for table in (MAKERS, EVENTS))
        counts = [connection.execute(query).scalar() for query in counted]
    assert counts == [20, 80]


def test_the_records_of_a_removed_team_do_not_stop_the_others(store):
    answers, looked = [], []
    given = {"person": "ana", "server": "", "started": "now", "program": "", "kind": "save", "library": "warehouse"}
    given |= {"table": "alerts", "at": "2026-01-01T00:00:00+00:00"}
    gone, mine = given | {"team": "retail-banking/gone"}, given | {"team": FRAUD.key}

    def find(team, *about):
        looked.append(about)
        return maker("a")

    def post(*events):
        handler = SimpleNamespace(
            current_user=SimpleNamespace(kind="service", name="data-gateway"),
            get_json_body=lambda: {"events": list(events)},
            scheduler=SimpleNamespace(settings=SETTINGS),
            log=logging.getLogger("test"),
            maker=find,
            history=store,
            answer=answers.append,
            _event=Records._event,
        )
        asyncio.run(Records.post(handler))

    post(mine, gone, mine | {"table": "other"})
    assert answers == [{}] and len(looked) == 1  # the same session is looked up once
    assert store.made(FRAUD.key, place=place("alerts")) and store.made(FRAUD.key, place=place("other"))
    with pytest.raises(web.HTTPError):
        post(mine | {"table": "third"}, mine | {"kind": "report"})
    assert not store.made(FRAUD.key, place=place("third"))
