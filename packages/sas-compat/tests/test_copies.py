"""A read from a copy has to give exactly what a read from the SAS file gives."""

import gzip
import json
import os
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pyreadstat
import pytest
from statsforge_sas import DataError, copies, lib

DATA = Path(__file__).parent / "data"
DATASETS = sorted(file.name.removesuffix(".gz") for file in DATA.glob("*.gz") if "sas7bcat" not in file.name)


@pytest.fixture
def library(tmp_path, monkeypatch):
    drive, team = tmp_path / "drive", tmp_path / "team"
    drive.mkdir(), team.mkdir()
    monkeypatch.setenv("STATSFORGE_LIBRARIES", json.dumps({"s": {"kind": "sas", "path": str(drive)}}))
    monkeypatch.setenv("STATSFORGE_TEAM_FOLDER", str(team))
    return drive


def put(library, name, change=lambda raw: raw):
    (library / name).write_bytes(change(gzip.decompress((DATA / f"{name}.gz").read_bytes())))
    return lib("s")[Path(name).stem]


def write(library, name="made", when=None, labels=None, **columns):
    path = library / f"{name}.xpt"
    pyreadstat.write_xport(pd.DataFrame(columns), str(path), column_labels=labels)
    if when:
        os.utime(path, (when, when))
    return lib("s")[name]


def seen(read):
    with warnings.catch_warnings(record=True) as told:
        warnings.simplefilter("always")
        return read(), [str(item.message) for item in told]


@pytest.fixture
def originals_read(monkeypatch):
    """Counts how often a SAS file's rows are read."""
    calls = []
    for name in ("read_sas7bdat", "read_xport"):
        real = getattr(pyreadstat, name)

        def counted(*args, real=real, **options):
            if not options.get("metadataonly"):
                calls.append(args)
            return real(*args, **options)

        monkeypatch.setattr(pyreadstat, name, counted)
    return calls


@pytest.mark.parametrize("pieces", [10_000, 3])
@pytest.mark.parametrize("name", DATASETS)
def test_nothing_differs_from_the_original(library, monkeypatch, originals_read, name, pieces):
    monkeypatch.setattr(copies, "FIRST", pieces)
    dataset = put(library, name)
    if name.startswith("survey"):
        put_catalog = gzip.decompress((DATA / "formats.sas7bcat.gz").read_bytes())
        (library / "formats.sas7bcat").write_bytes(put_catalog)
        dataset = lib("s")["survey"]
    some = list(dataset.labels)[::-2] or list(dataset.labels)
    reads = [
        dataset.read,
        lambda: dataset.read(labels=False),
        lambda: dataset.read(special_missing=True),
        lambda: dataset.read(columns=[column.upper() for column in some]),
        dataset.head,
        lambda: dataset.head(2),
        lambda: dataset.head(0),
        lambda: dataset.head(10_000),
    ]
    before, labels = [seen(read) for read in reads], dataset.labels
    assert dataset.convert() == len(before[0][0])
    originals_read.clear()
    for read, (frame, told) in zip(reads, before, strict=True):
        again, told_again = seen(read)
        pd.testing.assert_frame_equal(again, frame)
        assert told_again == told
    assert dataset.labels == labels
    assert not originals_read


def test_a_small_piece_doesnt_decide_a_columns_type(library, monkeypatch):
    monkeypatch.setattr(copies, "FIRST", 2)
    path = library / "times.xpt"
    frame = pd.DataFrame({"T": [60.0, np.nan, np.nan, np.nan, 111111.0], "S": [None, None, None, "x", None]})
    pyreadstat.write_xport(frame, str(path), variable_format={"T": "TIME8."})
    dataset = lib("s")["times"]
    before = dataset.read()
    dataset.convert()
    pd.testing.assert_frame_equal(dataset.read(), before)
    assert before["T"].iloc[0] == pd.Timedelta("60s")  # because the last value is longer than a day


def test_a_file_that_ends_with_a_piece(library, monkeypatch):
    monkeypatch.setattr(copies, "FIRST", 1000)
    dataset = write(library, N=np.arange(2000.0))
    assert dataset.convert() == 2000 and dataset.read()["N"].tolist() == list(range(2000))


def test_labels_are_in_the_copy_itself(library, tmp_path):
    dataset = write(library, labels=["Account number", "Grade"], ACCOUNT=[1.0], GRADE=["A"])
    dataset.convert()
    (copy,) = (tmp_path / "team").rglob("*.parquet")
    assert pq.read_schema(copy).field("ACCOUNT").metadata[b"label"] == b"Account number"
    assert dataset.labels == {"ACCOUNT": "Account number", "GRADE": "Grade"}


def test_the_copy_follows_the_original(library, originals_read):
    dataset = write(library, when=1_700_000_000, N=[1.0])
    dataset.convert()
    originals_read.clear()
    assert dataset.convert() == 1 and not originals_read  # nothing to do
    assert dataset.read(original=True)["N"].tolist() == [1] and originals_read
    write(library, when=1_700_000_100, N=[2.0])
    assert dataset.head()["N"].tolist() == [2] and originals_read
    originals_read.clear()
    assert dataset.read()["N"].tolist() == [2] and not originals_read
    write(library, when=1_600_000_000, N=[3.0])  # an older version was put back
    assert dataset.read()["N"].tolist() == [3]
    write(library, when=1_600_000_500, labels=["New"], N=[3.0])
    assert dataset.labels == {"N": "New"}
    assert dataset.remove_copy() and not dataset.remove_copy()
    originals_read.clear()
    assert dataset.read()["N"].tolist() == [3] and originals_read


def test_a_new_catalog_needs_no_new_copy(library, originals_read):
    dataset = put(library, "survey.sas7bdat")
    dataset.convert()
    assert dataset.read()["gender"].iloc[4] != "Male"
    (library / "formats.sas7bcat").write_bytes(gzip.decompress((DATA / "formats.sas7bcat.gz").read_bytes()))
    originals_read.clear()
    assert lib("s")["survey"].read()["gender"].iloc[4] == "Male" and not originals_read


def test_an_encoding_is_remembered(library, originals_read):
    def mislabel(raw):  # says UTF-8, holds Windows text
        raw = bytearray(raw.replace(b"Iris-setosa", b"Iris-s\xe9tosa"))
        raw[70] = 20
        return bytes(raw)

    dataset = put(library, "vietnamese.sas7bdat", mislabel)
    with pytest.raises(DataError, match="encoding="):
        dataset.convert()
    dataset.convert(encoding="windows-1252")
    originals_read.clear()
    assert dataset.read()["Species"].iloc[0] == "Iris-sétosa" and not originals_read
    # Someone who asks for another encoding gets that.
    assert dataset.read(encoding="cp1250")["Species"].iloc[0] == "Iris-sétosa" and originals_read


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="needs Unix permissions")
def test_readers_use_copies_but_dont_make_them(library, monkeypatch, tmp_path):
    dataset = write(library, when=1_700_000_000, N=[1.0])

    def refuse(*_, **__):
        raise PermissionError(30, "Read-only file system")

    with monkeypatch.context() as reader:
        reader.setattr(pq, "ParquetWriter", refuse)
        with pytest.raises(DataError, match="can't be saved in the team folder: Read-only"):
            dataset.convert()
    dataset.convert()
    write(library, when=1_700_000_100, N=[2.0])
    with monkeypatch.context() as reader:
        reader.setattr(pq, "ParquetWriter", refuse)
        assert dataset.read()["N"].tolist() == [2]  # from the original
    assert [file.name for file in (tmp_path / "team").rglob("*") if file.is_file()] == ["made.parquet"]


def test_a_file_that_changes_meanwhile_isnt_copied(library, monkeypatch, tmp_path):
    monkeypatch.setattr(copies, "FIRST", 1)
    dataset, real = write(library, when=1_700_000_000, N=[1.0, 2.0]), copies.read_stored

    def meanwhile(*args, **options):
        os.utime(library / "made.xpt", (1_700_000_100, 1_700_000_100))
        return real(*args, **options)

    monkeypatch.setattr(copies, "read_stored", meanwhile)
    with pytest.raises(DataError, match="changed while"):
        dataset.convert()
    assert not [file for file in (tmp_path / "team").rglob("*") if file.is_file()]


@pytest.mark.parametrize("damage", [b"", b"PAR1 junk", None])
def test_a_damaged_copy_is_ignored(library, tmp_path, damage):
    dataset = write(library, N=[1.0])
    dataset.convert()
    (copy,) = (tmp_path / "team").rglob("*.parquet")
    copy.write_bytes(copy.read_bytes()[:-20] if damage is None else damage)
    assert dataset.read()["N"].tolist() == [1] and dataset.convert() == 1 and dataset.read()["N"].tolist() == [1]


@pytest.mark.skipif(sys.platform == "win32", reason="sessions don't run on Windows, which can't replace a file in use")
def test_everyone_can_convert_at_once(library, tmp_path):
    dataset = write(library, N=np.arange(5000.0))
    with ThreadPoolExecutor(8) as pool:
        assert set(pool.map(lambda _: dataset.convert(), range(16))) == {5000}
    assert len(list((tmp_path / "team").rglob("*.*"))) == 2  # the folder and one copy


def test_copies_need_a_session_and_a_sas_file(library, monkeypatch):
    pd.DataFrame({"n": [1]}).to_parquet(library / "p.parquet")
    with pytest.raises(DataError, match="already Parquet"):
        lib("s")["p"].convert()
    dataset = write(library, N=[1.0])
    monkeypatch.delenv("STATSFORGE_TEAM_FOLDER")
    with pytest.raises(DataError, match="session"):
        lib("s")[dataset.name].convert()
    assert lib("s")[dataset.name].read()["N"].tolist() == [1]


@pytest.mark.parametrize("pieces", [10_000, 6, 1])
def test_special_missing_values_are_kept_or_reported(library, monkeypatch, pieces):
    monkeypatch.setattr(copies, "FIRST", pieces)
    dataset = put(library, "special_missing.sas7bdat")
    for _ in range(2):  # from the SAS file, then from a copy
        with pytest.warns(UserWarning, match=r"x \(\.A, \.H, \.Z\)\. To keep them"):
            assert dataset.read()["x"].isna().sum() == 3
        frame = dataset.read(special_missing=True)
        assert list(frame) == ["x", "x_missing"]
        assert frame["x_missing"].tolist() == ["", "", "", "", "", "A", "H", "Z"]
        assert seen(lambda: dataset.head(5))[1] == []  # none in these rows
        dataset.convert()
