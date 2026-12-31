"""Against a real S3 server. Ana's library is analytics/fraud, and analytics/credit belongs to another team."""

import datetime
import decimal
import io
import logging
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from statsforge_gateway.access import Caller
from statsforge_gateway.database import NEW_NAME
from statsforge_gateway.objects import ObjectStorage
from statsforge_gateway.rules import RequestError

ANA, FOLDER = Caller("ana", "retail-banking/fraud-analytics", True), "analytics/fraud"


def connect(server, key=None, **options):
    endpoint, real, _ = server
    return ObjectStorage({"endpoint": endpoint, **options}, key or (lambda: real), NEW_NAME)


@pytest.fixture(scope="module")
def storage(s3_server):
    found = connect(s3_server)
    save(found, "secrets", pd.DataFrame({"n": [1]}), folder="analytics/credit")
    table = pa.table(
        {
            "id": pa.array([1, 2, 3, 4], pa.int32()),
            "amount": pa.array([decimal.Decimal(text) for text in ("120.50", "980.00", "43.25")] + [None]),
            "score": [1.5, float("nan"), 3.0, None],
            "region": pa.array(["EAST", None, "EAST", "WEST"]).dictionary_encode(),
            "day": pa.array([datetime.date(2026, 1, day) for day in (5, 6, 7)] + [None]),
            "seen": pa.array([datetime.datetime(2026, 1, day, tzinfo=datetime.UTC) for day in (5, 6, 7, 8)]),
            "ok": [True, False, True, None],
        }
    )
    upload(found, table, f"{FOLDER}/Alerts.parquet")
    for region, numbers in (("EAST", [1, 2]), ("WEST", [3])):
        upload(found, pa.table({"n": numbers}), f"{FOLDER}/parts/region={region}/part-0.parquet")
    for name in ("parts/_SUCCESS", "parts/_temporary/part-9.parquet", "notes.txt", ".hidden.parquet"):
        with found.files().open_output_stream(f"{FOLDER}/{name}") as file:
            file.write(b"not a table")
    with found.files().open_output_stream(f"{FOLDER}/broken.parquet") as file:
        file.write(b"not Parquet, although its name says so")
    return found


def upload(storage, table, path):
    with storage.files().open_output_stream(path) as file:
        pq.write_table(table, file, row_group_size=2)


def read(storage, table, folder=FOLDER, max_bytes=1 << 30, **request):
    sink = io.BytesIO()
    rows, _, _ = storage.read(ANA, folder, table, request, sink, max_bytes)
    sink.seek(0)
    frame = pa.ipc.open_stream(sink).read_all().to_pandas()
    assert len(frame) == rows
    return frame


def save(storage, table, frame, mode="create", folder=FOLDER):
    data, body = pa.Table.from_pandas(frame, preserve_index=False), io.BytesIO()
    with pa.ipc.new_stream(body, data.schema) as writer:
        writer.write_table(data)
    body.seek(0)
    return storage.write(ANA, folder, table, mode, body)[0]


def test_lists_and_reads(storage):
    assert storage.tables(ANA, FOLDER)[:3] == ["Alerts", "broken", "parts"]
    frame = read(storage, "alerts")
    assert frame["id"].tolist() == [1, 2, 3, 4] and frame["amount"].sum() == 1143.75
    assert list(read(storage, "ALERTS", columns=["region", "id"]).columns) == ["region", "id"]
    assert [read(storage, "alerts", limit=n)["id"].tolist() for n in (0, 1, 3)] == [[], [1], [1, 2, 3]]
    assert storage.describe(ANA, FOLDER, "alerts").types["day"] == "date32[day]"


@pytest.mark.parametrize(
    ("where", "ids"),
    [
        ([["region", "=", "EAST"]], [1, 3]),
        ([["region", "!=", "EAST"]], [4]),  # a missing value is neither, as in a database
        ([["region", "=", None]], [2]),
        ([["region", "!=", None]], [1, 3, 4]),
        ([["region", "in", ["EAST", "WEST", None]]], [1, 3, 4]),
        ([["region", "in", []]], []),
        ([["region", "like", "%ES_"]], [4]),
        ([["amount", ">", 100]], [1, 2]),
        ([["amount", "=", 43.25]], [3]),
        ([["score", "=", None]], [2, 4]),
        ([["score", "!=", None]], [1, 3]),
        ([["score", ">", 1]], [1, 3]),
        ([["score", "!=", 3]], [1]),
        ([["score", "in", [1.5, 3]], ["amount", ">", 50]], [1]),
        ([["id", ">=", 1.5], ["id", "<", 4]], [2, 3]),
        ([["id", "=", "3"]], [3]),
        ([["day", ">=", "2026-01-06"]], [2, 3]),
        ([["seen", ">", "2026-01-06"]], [3, 4]),
        ([["seen", ">", "2026-01-05T23:00:00-05:00"]], [3, 4]),
        ([["ok", "=", True]], [1, 3]),
    ],
)
def test_filters(storage, where, ids):
    assert read(storage, "alerts", where=where)["id"].tolist() == ids


def test_a_folder_of_files_is_one_table(storage):
    assert sorted(read(storage, "parts")["n"]) == [1, 2, 3]
    assert read(storage, "parts", where=[["region", "=", "WEST"]]).to_dict("list") == {"n": [3], "region": ["WEST"]}


@pytest.mark.parametrize(
    "request_",
    [
        {"columns": ["nope"]},
        {"columns": [1]},
        {"columns": "id"},
        {"where": [["nope", "=", 1]]},
        {"where": [["id", "or", 1]]},
        {"where": [["id", "=", {"x": 1}]]},
        {"where": [["id", "=", "x"]]},
        {"where": [["id", "=", True]]},
        {"where": [["ok", "=", 1]]},
        {"where": [["region", "<", 5]]},
        {"where": [["id", "like", "1%"]]},
        {"where": [["day", ">", "soon"]]},
        {"where": [["id"]]},
        {"where": "id = 1"},
        {"limit": -1},
        {"limit": True},
        {"by": ["region"]},
        {"path": "analytics/credit"},
        [],
    ],
)
def test_other_requests_are_refused(storage, request_):
    with pytest.raises(RequestError) as error:
        storage.read(ANA, FOLDER, "alerts", request_, io.BytesIO(), 1 << 30)
    assert error.value.status == 400


ELSEWHERE = ["../credit/secrets", "..", ".", "", "/", "secrets", "credit/secrets", "%2e%2e/credit/secrets"]
ELSEWHERE += ["analytics/credit/secrets", "parts/region=EAST/part-0", "Alerts.parquet", "notes", ".hidden", "*", "\0"]


@pytest.mark.parametrize("table", ELSEWHERE)
def test_no_name_leads_out_of_the_folder(storage, table):
    for action in (lambda: read(storage, table), lambda: storage.describe(ANA, FOLDER, table)):
        with pytest.raises(RequestError) as error:
            action()
        assert error.value.status == 404
    for mode in ("create", "replace"):
        if NEW_NAME.fullmatch(table):
            continue
        with pytest.raises(RequestError) as error:
            save(storage, table, pd.DataFrame({"n": [666]}), mode)
        assert error.value.status == 400
    assert read(storage, "secrets", folder="analytics/credit")["n"].tolist() == [1]


def test_a_folder_with_a_similar_name_is_separate(storage):
    save(storage, "other", pd.DataFrame({"n": [1]}), folder="analytics/fraud2")
    assert "other" not in storage.tables(ANA, FOLDER) and "2" not in "".join(storage.tables(ANA, FOLDER))


def test_saves_and_reads_back(storage):
    frame = pd.DataFrame(
        {
            "Name": ['Ünï, "q"\n', None, "x"],
            "n": [1, 2, 3],
            "score": [1.5, None, -2],
            "day": pd.to_datetime(["2026-01-01", None, "2026-03-01"]),
            "grade": pd.Categorical(["A", "B", "A"]),
        }
    )
    assert save(storage, "results", frame) == 3
    pd.testing.assert_frame_equal(read(storage, "results"), frame)
    with pytest.raises(RequestError, match="already exists"):
        save(storage, "results", frame)
    assert save(storage, "results", frame[["n"]], "replace") == 3
    assert list(read(storage, "results").columns) == ["n"]
    assert save(storage, "empty", frame.head(0)) == 0 and len(read(storage, "empty")) == 0
    for name, mode, status in (
        ("results", "append", 400),
        ("alerts", "replace", 409),  # Alerts, with other capitals
        ("alerts", "create", 409),
        ("parts", "replace", 409),
        ("Upper", "create", 400),
    ):
        with pytest.raises(RequestError) as error:
            save(storage, name, frame, mode)
        assert error.value.status == status, (name, mode)
    with pytest.raises(RequestError, match="Arrow|Parquet"):
        storage.write(ANA, FOLDER, "junk", "create", io.BytesIO(b"junk"))
    assert "junk" not in storage.tables(ANA, FOLDER)


def test_large_tables_go_up_in_parts(storage):
    count = 3_000_000  # more than 20 MB, so it needs several requests
    data = pa.table(
        {"n": pa.array(range(count)).cast(pa.float64()), "s": [f"{n * 7919 % 1000003}" for n in range(count)]}
    )
    body = io.BytesIO()
    with pa.ipc.new_stream(body, data.schema) as writer:
        writer.write_table(data, max_chunksize=20_000)
    body.seek(0)
    assert storage.write(ANA, FOLDER, "large", "create", body)[0] == count
    assert len(read(storage, "large", columns=["n"], where=[["n", ">=", count - 5]])) == 5
    with pytest.raises(RequestError) as error:
        read(storage, "large", max_bytes=1000)
    assert error.value.status == 413


def test_only_one_of_two_saves_at_once_creates_the_table(storage):
    def attempt(number):
        try:
            save(storage, "race", pd.DataFrame({"n": [number]}))
        except RequestError as error:
            return error.status
        return number

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(attempt, range(8)))
    (winner,) = [result for result in results if result != 409]
    assert read(storage, "race")["n"].tolist() == [winner]


def test_unreadable_files_are_explained(storage):
    with pytest.raises(RequestError, match="aren't readable Parquet"):
        read(storage, "broken")


def test_a_new_key_is_picked_up(s3_server):
    _, real, _ = s3_server
    keys = [(real[0], "old secret")]
    changing = connect(s3_server, key=lambda: keys[-1])
    with pytest.raises(RequestError) as error:
        changing.tables(ANA, "analytics/credit")
    assert error.value.status in (403, 503) and "secret" not in str(error.value)
    keys.append(real)
    assert changing.tables(ANA, "analytics/credit") == ["secrets"]


def test_problems_are_logged_at_the_start(s3_server, caplog):
    with caplog.at_level(logging.ERROR, "statsforge.gateway"):
        connect(s3_server).check(["analytics/credit", "analytics/not-used-yet"])
        assert caplog.text == ""
        connect(s3_server).check(["no-such-bucket/fraud"])
        assert "no-such-bucket/fraud doesn't work" in caplog.text


def test_the_catalog_of_a_folder(s3_server, storage, monkeypatch):
    fresh = connect(s3_server)
    monkeypatch.setattr("statsforge_gateway.objects.CATALOG_SECONDS", -1)
    assert fresh.catalog(ANA, FOLDER) == ([], False)
    monkeypatch.setattr("statsforge_gateway.objects.CATALOG_SECONDS", 60)
    found, complete = fresh.catalog(ANA, FOLDER)
    tables = {one["table"]: [name for name, _, _ in one["columns"]] for one in found}
    assert complete and tables["Alerts"][:2] == ["id", "amount"] and tables["broken"] == []
    assert "parts" in tables and "secrets" not in tables and "notes" not in tables
    monkeypatch.setattr("statsforge_gateway.objects.CATALOG_SECONDS", -1)  # now it knows them
    assert fresh.catalog(ANA, FOLDER) == (found, True)
