"""Parquet copies of SAS files, kept in the team folder because they are much faster to read.

A copy holds the values as SAS stores them. Dates and labels are worked out on each read by the same code that reads
the original, so both give the same result. Each copy records which version of the original it was made from.
"""

import json
import os
import uuid
import warnings
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .database import DataError
from .files import SasFile, find_names, finish, is_moment, moment_type, moments, read_stored

KEY = b"statsforge"
VERSION = 2  # raise this if the way copies are written changes, and old ones are made again
FIRST = 10_000  # rows to read before the size of a row is known
PIECE = 128 << 20  # bytes in memory at a time, roughly
ROWS_IN_GROUP = 200_000
CODES = "special missing values of "  # the name of an extra column, for those that have any


@dataclass(frozen=True)
class Copies:
    """Where one library's copies are. ``folder`` is None outside a session."""

    folder: Path | None

    @classmethod
    def of(cls, library: str) -> Copies:
        team = os.environ.get("STATSFORGE_TEAM_FOLDER")
        return cls(Path(team) / ".sas-copies" / library if team else None)

    def _path(self, source: Path) -> Path:
        return self.folder / f"{source.stem.lower()}.parquet"

    def find(self, source: Path, encoding: str | None = None) -> Copy | None:
        """The copy of this file, whether or not it's up to date."""
        if self.folder is None:
            return None
        try:
            about = json.loads(pq.read_metadata(self._path(source)).metadata[KEY])
        except OSError, pa.ArrowInvalid, KeyError, TypeError, ValueError:
            return None  # there is none, or it's damaged
        if about.get("version") != VERSION or (encoding and encoding != about["encoding"]):
            return None
        return Copy(self._path(source), source, about)

    def make(self, source: Path, encoding: str | None = None) -> Copy:
        if self.folder is None:
            raise DataError("Copies are kept in the team folder, so they only work in a Statsforge session.")
        _state(source)  # a problem with the original isn't a problem with the team folder
        new = self.folder / f".{uuid.uuid4().hex}.tmp"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            for folder in (self.folder.parent, self.folder):
                with suppress(OSError):  # someone else on the team may own it
                    folder.chmod(0o775)
            coded: set[str] = set()
            while True:
                try:
                    about = _write(source, new, encoding, coded)
                    break
                except _MoreCodes as found:  # start again, because a file's columns are fixed from the start
                    coded |= found.names
            os.replace(new, self._path(source))  # so nobody ever sees part of a copy
        except (PermissionError, OSError) as error:
            raise CantSave(f"The copy can't be saved in the team folder: {error.strerror or error}.") from error
        finally:
            with suppress(OSError):
                new.unlink(missing_ok=True)
        return Copy(self._path(source), source, about)

    def remove(self, source: Path) -> bool:
        if self.folder is None or not self._path(source).exists():
            return False
        try:
            self._path(source).unlink()
        except OSError as error:
            raise CantSave(f"The copy can't be removed from the team folder: {error.strerror}.") from error
        return True


class _MoreCodes(Exception):
    def __init__(self, names):
        super().__init__()
        self.names = names


class CantSave(DataError):
    pass


@dataclass(frozen=True)
class Copy:
    path: Path
    source: Path
    about: dict

    @property
    def current(self) -> bool:
        return self.about["source"] == _state(self.source)

    @property
    def rows(self) -> int:
        return self.about["rows"]

    @property
    def labels(self) -> dict:
        return self.about["labels"]

    def read(self, columns=None, rows=0, catalog=None, words=None):
        """The same as reading the original."""
        names = find_names(self.about["labels"], columns, self.source.name) if columns is not None else None
        coded = [name for name in self.about["coded"] if names is None or name in names]
        wanted = None if names is None else [*names, *(CODES + name for name in coded)]
        with pq.ParquetFile(self.path) as file:
            if rows:
                batches = file.iter_batches(batch_size=rows, columns=wanted)
                table = pa.Table.from_batches(
                    [batch for batch, _ in zip(batches, (1,), strict=False)], self._schema(file, wanted)
                )
            else:
                table = file.read(columns=wanted)
        return self._finish(table.to_pandas(), coded, names, catalog, words)

    def _finish(self, frame, coded, names, catalog, words):
        codes = {name: frame.pop(CODES + name).to_numpy(object) for name in coded}
        if names is not None:
            frame = frame[names]
        codes = {name: found for name, found in codes.items() if (found != "").any()}
        result = SasFile(frame, self.about["labels"], self.about["formats"], codes)
        return finish(self.source, result, catalog, self.about["file_encoding"], words)

    def pieces(self, rows: int, catalog=None, words=None):
        """The same as ``read``, a part at a time."""
        with pq.ParquetFile(self.path) as file:
            for batch in file.iter_batches(batch_size=rows):
                yield self._finish(batch.to_pandas(), self.about["coded"], None, catalog, words)

    def on_disk(self, name: str, columns=None):
        """All rows with dates instead of numbers, like ``read``, and without having them in memory."""
        from . import large

        names = find_names(self.about["labels"], columns, self.source.name) if columns is not None else None
        names = names or list(self.about["labels"])
        formats = {key: kind for key, kind in self.about["formats"].items() if kind and key in names}
        with pq.ParquetFile(self.path) as file:
            kinds, left = {}, []
            for key in names:
                stored = file.schema_arrow.field(key).type
                ends = _ends(file, key) if key in formats and pa.types.is_floating(stored) else None
                kinds[key] = moment_type(formats.get(key), *ends) if ends else None
                if kinds[key] is None and is_moment(formats.get(key)) and ends:
                    left.append(key)
            if left:
                listed = ", ".join(f"{key} ({formats[key]})" for key in left)
                warnings.warn(
                    f"These columns in {self.source.name} hold values that don't fit their date or time format, so "
                    f"they were kept as numbers: {listed}",
                    stacklevel=4,
                )
            fields = [pa.field(key, kinds[key] or file.schema_arrow.field(key).type) for key in names]
            schema = pa.schema(fields)

            def parts():
                for batch in file.iter_batches(batch_size=ROWS_IN_GROUP, columns=names):
                    made = [
                        moments(batch[key], formats[key], kinds[key]) if kinds[key] else batch[key] for key in names
                    ]
                    yield pa.record_batch(made, schema=schema)

            labels = {key: self.about["labels"][key] for key in names}
            return large.write(parts(), name, schema, labels, formats)

    def _schema(self, file, names):
        schema = file.schema_arrow
        if names is None:
            return schema
        return pa.schema([schema.field(name) for name in names], schema.metadata)


def _ends(file, name) -> tuple:
    """The smallest and largest value of a column. None for both if it has only missing ones."""
    least = most = None
    for batch in file.iter_batches(batch_size=1_000_000, columns=[name]):
        found = pc.min_max(batch[name]).as_py()
        if found["min"] is not None:
            least = found["min"] if least is None else min(least, found["min"])
            most = found["max"] if most is None else max(most, found["max"])
    return least, most


def _state(source: Path) -> list:
    """Changes when the file does. Equal, not newer, because an older version may be put back."""
    found = source.stat()
    return [source.name, found.st_size, found.st_mtime_ns]


def _write(source: Path, new: Path, encoding, coded: set) -> dict:
    before, done, rows = _state(source), 0, FIRST
    writer = None
    try:
        while True:
            piece, file_encoding = read_stored(source, encoding=encoding, rows=rows, skip=done)
            if more := set(piece.codes) - coded:
                raise _MoreCodes(more)
            for name in sorted(coded):
                piece.frame[CODES + name] = piece.codes.get(name, "")
            if writer is None:
                schema = _schema(piece)
                about = {
                    "version": VERSION,
                    "source": before,
                    "encoding": encoding,
                    "file_encoding": file_encoding,
                    "labels": piece.labels,
                    "formats": piece.formats,
                    "coded": sorted(coded),
                }
                writer = pq.ParquetWriter(new, schema, compression="zstd")
            table = pa.Table.from_pandas(piece.frame, preserve_index=False).cast(schema)
            writer.write_table(table, row_group_size=ROWS_IN_GROUP)
            done += len(piece.frame)
            if len(piece.frame) < rows:
                break
            rows = max(1000, min(5_000_000, PIECE * len(piece.frame) // max(1, table.nbytes)))
        if _state(source) != before:
            raise DataError(f"{source.name} changed while it was being copied. Try again when it's finished.")
        about["rows"] = done
        writer.add_key_value_metadata({KEY: json.dumps(about).encode()})
        return about
    finally:
        if writer is not None:
            writer.close()


def _schema(piece: SasFile) -> pa.Schema:
    """Fixed from the start, because a piece with only missing values doesn't show its type."""
    found = pa.Schema.from_pandas(piece.frame, preserve_index=False)
    fields = []
    for field in found:
        kind = field.type if pa.types.is_floating(field.type) else pa.large_string()
        label = piece.labels.get(field.name)
        fields.append(pa.field(field.name, kind, metadata={"label": label} if label else None))
    return pa.schema(fields, metadata=found.metadata)
