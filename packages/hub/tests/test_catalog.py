"""What teams write about their tables, and who gets it."""

from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("cronsim", reason="The hub doesn't run here")
from statsforge_hub.catalog import CatalogStore
from statsforge_hub.settings import SettingsError, load_settings

ROOT = Path(__file__).parents[3]
FRAUD, CREDIT = "retail-banking/fraud-analytics", "commercial-banking/credit-risk"
SETTINGS = load_settings(ROOT / "statsforge.toml")
TEAM = SETTINGS.team(FRAUD)


@pytest.fixture
def store(tmp_path):
    return CatalogStore(f"sqlite:///{tmp_path / 'hub.sqlite'}")


def about(table, column="", library="warehouse", **given):
    return {"library": library, "table": table, "column": column, **given}


def written(store, library="warehouse", team=TEAM):
    return {(one["table"], one["column"]): one for one in store.of(team, library)}


def test_only_what_is_given_changes(store):
    assert (
        store.write(
            TEAM, "ana", [about("Alerts", description="One row each"), about("alerts", "AMOUNT", description="USD")]
        )
        == 2
    )
    assert store.write(TEAM, "cam", [about("ALERTS", owner="Fraud team")]) == 1
    assert store.write(TEAM, "cam", [about("alerts", owner="Fraud team")]) == 0
    found = written(store)
    table = found["alerts", ""]
    assert (table["description"], table["owner"], table["changed_by"]) == ("One row each", "Fraud team", "cam")
    assert found["alerts", "amount"]["description"] == "USD"
    store.write(TEAM, "ana", [about("alerts", "amount", description="")])
    assert set(written(store)) == {("alerts", "")}


def test_each_team_and_library_has_its_own(store):
    store.write(TEAM, "ana", [about("alerts", description="A"), about("alerts", library="fraud", description="B")])
    assert written(store)["alerts", ""]["description"] == "A"
    assert written(store, "fraud")["alerts", ""]["description"] == "B"
    assert written(store, team=SETTINGS.team(CREDIT)) == {}


def test_a_library_with_another_name_keeps_them(store):
    store.write(TEAM, "ana", [about("alerts", description="A")])
    libraries = {("dwh" if name == "warehouse" else name): value for name, value in TEAM.libraries.items()}
    assert written(store, "dwh", replace(TEAM, libraries=libraries))["alerts", ""]["description"] == "A"


def test_folders_inside_each_other_stay_apart(store):
    lake = {"kind": "s3", "bucket": "b", "prefix": "a_b"}
    libraries = {"lake": lake, "inner": lake | {"prefix": "a_b/c"}, "like": lake | {"prefix": "axb"}}
    team = replace(TEAM, libraries=libraries)
    store.write(team, "ana", [about("t", library=name, description=name) for name in libraries])
    for name in libraries:
        assert [one["description"] for one in store.of(team, name)] == [name]


def test_the_words_for_how_sensitive_something_is(tmp_path):
    assert SETTINGS.catalog["sensitivity"] == ("Public", "Internal", "Confidential", "Restricted")
    text = (ROOT / "statsforge.toml").read_text(encoding="utf-8")
    text = text.replace("[hub]", f'[hub]\npacks_dir = "{(ROOT / "packs").as_posix()}"', 1)
    file = tmp_path / "statsforge.toml"
    file.write_text(text + '\n[catalog]\nsensitivity = ["Low", "High"]\n', encoding="utf-8")
    assert load_settings(file).catalog["sensitivity"] == ("Low", "High")
    for wrong in ("[]", '"Low"', '["A", "A"]', "[1]"):
        file.write_text(text + f"\n[catalog]\nsensitivity = {wrong}\n", encoding="utf-8")
        with pytest.raises(SettingsError, match="catalog"):
            load_settings(file)
