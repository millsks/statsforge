"""Finding tables by what is in them."""

import json

import pandas as pd
import pyreadstat
import pytest
from statsforge_sas import catalog
from statsforge_sas.jobs import JobError


class Hub:
    """The hub and the data gateway, as a session sees them."""

    def __init__(self):
        self.sent, self.entries, self.warehouse = [], [], []

    def ask(self, method, path, json=None, params=None):
        assert path == "catalog"
        if method == "POST":
            self.sent += json["entries"]
            answer = {"changed": len(json["entries"])}
        else:
            answer = {"entries": self.entries if params else [], "sensitivity": ["Internal", "Restricted"]}
        return type("Answer", (), {"json": lambda _: answer})()


@pytest.fixture
def hub(tmp_path, monkeypatch):
    hub, folder = Hub(), tmp_path / "sas"
    folder.mkdir()
    customers = pd.DataFrame({"CUST": [1.0], "REGN": ["EAST"]})
    labels = {"CUST": "Customer number", "REGN": "Sales region"}
    options = {"column_labels": labels, "file_format_version": 5}
    pyreadstat.write_xport(customers, folder / "customers.xpt", file_label="Everyone with an account", **options)
    customers.to_parquet(folder / "small.parquet")
    (folder / "broken.sas7bdat").write_bytes(b"not a dataset")
    settings = {"risk": {"kind": "sas", "path": str(folder)}, "warehouse": {"kind": "postgres"}}
    monkeypatch.setenv("STATSFORGE_LIBRARIES", json.dumps(settings))
    monkeypatch.setattr(catalog, "KNOWN", tmp_path / "cache" / "catalog.json")
    monkeypatch.setattr(catalog, "_ask", hub.ask)
    column = {
        "name": "region_code",
        "type": "text",
        "label": None,
        "description": "Sales region",
        "sensitivity": "Internal",
    }
    alerts = {"table": "alerts", "label": "From the database", "limits": ["columns"], "columns": [column]}
    hub.warehouse = [alerts | {"description": "Fraud alerts", "owner": "Fraud team"}]
    answer = lambda _: {"tables": hub.warehouse, "complete": True}  # noqa: E731
    monkeypatch.setattr(catalog.DatabaseLibrary, "catalog", answer)
    return hub


def names(words):
    return catalog.search(words)["table"].tolist()


def test_every_word_has_to_be_somewhere(hub):
    assert names("sales region") == ["risk.customers", "warehouse.alerts"]
    assert names("SALES customer") == ["risk.customers"]
    assert names("fraud") == ["warehouse.alerts"] and names("sales nothing") == []
    assert names("") == ["risk.broken", "risk.customers", "risk.small", "warehouse.alerts"]
    assert names("customers") == ["risk.customers"]
    found = catalog.search("region")
    assert found["columns that match"].tolist() == ["REGN", "region_code"]


def test_the_best_match_comes_first():
    one = {"library": "x", "description": "", "owner": "", "sensitivity": "", "columns": []}
    column = {"name": "sales", "description": "", "sensitivity": ""}
    tables = [
        one | {"table": "a", "columns": [column]},
        one | {"table": "b", "description": "All sales"},
        one | {"table": "sales_2025"},
        one | {"table": "sales"},
    ]
    assert [found["table"] for found in catalog.find(tables, "sales")] == ["sales", "sales_2025", "b", "a"]


def test_what_the_team_wrote_comes_before_the_label(hub):
    assert catalog.look("risk.customers").description == "Everyone with an account"
    hub.entries = [
        {"table": "customers", "column": "", "description": "Ours", "owner": "Risk", "sensitivity": "Restricted"},
        {"table": "customers", "column": "regn", "description": "Where they live", "owner": "", "sensitivity": ""},
    ]
    found = catalog.look("risk.CUSTOMERS")
    assert (found.description, found.owner, found.sensitivity) == ("Ours", "Risk", "Restricted")
    assert found.columns["description"].tolist() == ["Customer number", "Where they live"]
    assert "part of it" in repr(catalog.look("warehouse.alerts")) and "part of it" not in repr(found)


def test_files_are_read_once(hub, monkeypatch, tmp_path):
    names("")
    monkeypatch.setattr(catalog, "_describe", lambda file: pytest.fail(f"read {file} again"))
    assert "risk.customers" in names("customer number")


def test_too_many_files_for_one_search(hub, monkeypatch):
    monkeypatch.setattr(catalog, "SECONDS", -1)
    with pytest.warns(UserWarning, match="Search again to include more"):
        assert names("") == ["warehouse.alerts"]


def test_one_library_that_is_away_does_not_stop_the_others(hub, monkeypatch):
    def away(_):
        raise catalog.DataError("The data gateway isn't answering.")

    monkeypatch.setattr(catalog.DatabaseLibrary, "catalog", away)
    with pytest.warns(UserWarning, match="warehouse can't be searched now: The data gateway"):
        assert names("customer") == ["risk.customers"]

    def refused(*_, **__):
        raise JobError("No")

    monkeypatch.setattr(catalog, "_ask", refused)
    with pytest.warns(UserWarning):
        assert names("customer") == ["risk.customers"]


def test_describing(hub):
    catalog.describe(
        "risk.customers", "Ours", owner="Risk", columns={"regn": "Where", "CUST": {"sensitivity": "Restricted"}}
    )
    place = {"library": "risk", "table": "customers"}
    assert hub.sent == [
        {**place, "description": "Ours", "owner": "Risk"},
        {**place, "column": "REGN", "description": "Where"},
        {**place, "column": "CUST", "sensitivity": "Restricted"},
    ]
    with pytest.raises(KeyError, match="no column"):
        catalog.describe("risk.customers", columns={"SSN": "x"})
    with pytest.raises(KeyError, match="no table"):
        catalog.describe("credit.scores", "x")


def test_a_file_for_other_catalogs(hub, tmp_path):
    file = catalog.save(tmp_path / "catalog.csv", "risk")
    text = file.read_text(encoding="utf-8-sig")
    assert "risk,customers,REGN,Sales region,," in text and "warehouse" not in text
    assert catalog.load(file) == "0 changed" and not hub.sent  # labels aren't kept as if someone had written them
    text = text.replace("Sales region", "'=HYPERLINK(1)") + "risk,customers,SSN,Hidden,,\n"
    file.write_text(text, encoding="utf-8")
    assert catalog.load(file) == "1 changed. 1 aren't in your libraries, such as risk.customers.SSN"
    assert hub.sent == [{"library": "risk", "table": "customers", "column": "REGN", "description": "=HYPERLINK(1)"}]
    (tmp_path / "wrong.csv").write_text("a\n1\n")
    with pytest.raises(ValueError, match="first line"):
        catalog.load(tmp_path / "wrong.csv")
