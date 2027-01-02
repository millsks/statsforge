import json
import os
import warnings
from dataclasses import dataclass, replace
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from . import records, room
from .copies import CantSave, Copies
from .database import DataError
from .files import DATASET, OTHER_FILES, TRANSPORT, SasFile, find_names, finish, read_sas_file, read_stored


@dataclass(frozen=True)
class Dataset:
    name: str
    path: Path
    catalog: Path | None = None
    copies: Copies = Copies(None)
    library: str = ""

    @property
    def _is_parquet(self) -> bool:
        return self.path.suffix.lower() == ".parquet"

    def _remember(self, rows: int | None = None):
        """The gateway doesn't see SAS files, so the session says that it read this one."""
        if self.path.parent == _practice():  # someone who learns isn't being watched
            return
        about = self.path.stat()
        records.report_read(f"{self.library}.{self.name}", f"file-dates:{about.st_size}:{about.st_mtime_ns}", rows)

    def _read(self, labels: bool, encoding: str | None, special_missing: bool = False, **options) -> pd.DataFrame:
        found = self._find(labels, encoding, **options)
        self._remember()
        if found.codes and not special_missing:
            used = {name: sorted(set(codes) - {""}) for name, codes in found.codes.items()}
            listed = ", ".join(f"{name} (.{', .'.join(codes)})" for name, codes in used.items())
            warnings.warn(
                f"{self.path.name} has special missing values, which became ordinary missing values: {listed}. "
                "To keep them in columns of their own, use read(special_missing=True).",
                stacklevel=3,
            )
        frame = found.frame
        for name, codes in found.codes.items() if special_missing else ():
            if (extra := f"{name}_missing") in frame:
                raise DataError(f"{self.path.name} already has a column called {extra}.")
            frame.insert(frame.columns.get_loc(name) + 1, extra, codes)
        return frame

    def _find(self, labels: bool, encoding: str | None, **options) -> SasFile:
        catalog = self.catalog if labels and self.path.suffix.lower() == DATASET else None
        from .formats import team_formats  # it needs compare, which needs this file

        words = team_formats() if labels else None
        copy = self.copies.find(self.path, encoding)
        if copy and not copy.current:
            try:
                copy = self.copies.make(self.path, copy.about["encoding"])
            except CantSave:  # readers can't write to the team folder
                encoding, copy = copy.about["encoding"], None
        if copy:
            return copy.read(catalog=catalog, words=words, **options)
        return read_sas_file(self.path, catalog=catalog, encoding=encoding, words=words, **options)

    def head(self, rows: int = 5, labels: bool = True, encoding: str | None = None) -> pd.DataFrame:
        if self._is_parquet:
            self._remember()
            return pd.read_parquet(self.path).head(rows)
        if rows < 1:
            return self._read(labels, encoding, rows=1).head(0)
        return self._read(labels, encoding, rows=rows)

    def read(
        self,
        columns: list[str] | None = None,
        labels: bool = True,
        encoding: str | None = None,
        original: bool = False,
        special_missing: bool = False,
    ) -> pd.DataFrame:
        """Read the data.

        labels: replace coded values with their labels, from the library's format catalog or the team's own formats.
            Use False for the stored values.
        encoding: the text's real encoding, for a file that is marked with the wrong one.
        original: read the SAS file itself, even if ``convert`` made a copy.
        special_missing: keep which special missing value each one was. For a column ``score``, that adds a column
            ``score_missing`` that holds ``A`` for .A, or ``_`` for ._, and is empty otherwise.
        """
        self._warn_if_large(columns)
        if self._is_parquet:
            self._remember()
            return pd.read_parquet(self.path, columns=columns)
        source = replace(self, copies=Copies(None)) if original else self
        return source._read(labels, encoding, special_missing, columns=columns)

    def _warn_if_large(self, columns):
        """Before a read that could end the notebook. A file that is small for this session isn't looked at."""
        free = room.free_memory()
        if free is None or self.path.stat().st_size < free / 50:
            return
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            first = next(iter(self._first_rows(columns)), None)
        if first is not None and len(first):
            each = first.memory_usage(index=False, deep=True).sum() / len(first)
            # A transport file doesn't say how many rows it has. Nothing in it is compressed.
            need = each * self.rows if self.rows is not None else self.path.stat().st_size
            room.warn_if_large(f"Reading {self.name}", 1.5 * need, 3)  # some of it is there twice for a moment

    def _first_rows(self, columns):
        for piece in self.pieces(5_000) if self._is_parquet else [self._find(False, None, rows=5_000).frame]:
            names = None if columns is None else find_names(piece.columns, columns, self.path.name)
            yield piece if names is None else piece[names]

    def convert(self, encoding: str | None = None) -> int:
        """Keep a copy in the team folder that is much faster to read. Returns the number of rows.

        Everyone on the team then uses the copy, and nothing else changes. When the SAS file changes, the next read
        makes a new one. If the copy is already up to date, this does nothing.
        """
        if self._is_parquet:
            raise DataError(f"{self.path.name} is already Parquet, so it's fast to read.")
        copy = self.copies.find(self.path)
        if copy and copy.current and copy.about["encoding"] == encoding:
            return copy.rows
        return self.copies.make(self.path, encoding).rows

    def remove_copy(self) -> bool:
        """Delete the copy that ``convert`` made. Returns False if there was none. The SAS file stays."""
        return self.copies.remove(self.path)

    def on_disk(self, columns: list[str] | None = None, encoding: str | None = None, original: bool = False):
        """The data in files on the session's disk, for a table that is too large for memory.

        It has the stored values, because labels could differ from one part to the next. Show them with ``formats=``.
        Special missing values become ordinary ones. The other options are those of ``read``.
        """
        from . import large
        from .datastep import _find

        self._remember()
        if self._is_parquet:
            table = large.DiskTable(self.path, self.name, ours=False)
            if columns is None:
                return table
            return large.write(table.batches(columns=_find(table, columns)), self.name)
        copy = None if original else self.copies.find(self.path, encoding)
        if not (copy and copy.current):  # the same kind of copy, only for this session
            copy = Copies(large._place()).make(self.path, encoding)
        try:
            return copy.on_disk(self.name, columns)
        finally:
            if copy.path.parent == large._place():
                copy.path.unlink(missing_ok=True)

    @property
    def rows(self) -> int | None:
        """How many rows there are, without reading them. None if the file doesn't say."""
        if self._is_parquet:
            return pq.read_metadata(self.path).num_rows
        copy = self.copies.find(self.path)
        return copy.rows if copy and copy.current else read_sas_file(self.path, names_only=True).rows

    def pieces(self, rows: int = 10_000):
        """The rows a part at a time, for a table that is too large to read at once. Later parts are larger."""
        self._remember()
        if self._is_parquet:
            with pq.ParquetFile(self.path) as file:
                if not file.metadata.num_rows:
                    yield file.read().to_pandas()
                for batch in file.iter_batches(batch_size=rows):
                    yield batch.to_pandas()
            return
        from .formats import team_formats

        catalog, words = self.catalog if self.path.suffix.lower() == DATASET else None, team_formats()
        copy = self.copies.find(self.path)
        if copy and copy.current and copy.rows:
            yield from (piece.frame for piece in copy.pieces(rows, catalog, words))
            return
        done, encoding = 0, copy.about["encoding"] if copy else None
        while True:
            piece, file_encoding = read_stored(self.path, rows=rows, skip=done, encoding=encoding)
            count = len(piece.frame)
            if count or not done:
                yield finish(self.path, piece, catalog, file_encoding, words).frame
            done += count
            if count < rows:
                return
            rows = min(rows * 2, 200_000)

    @property
    def labels(self) -> dict[str, str | None]:
        """Column names and their SAS labels."""
        if self._is_parquet:
            return {name: None for name in self.head(0).columns}
        copy = self.copies.find(self.path)
        return copy.labels if copy and copy.current else read_sas_file(self.path, names_only=True).labels

    @property
    def formats(self) -> dict[str, str]:
        """Column names and their SAS formats, for columns that have one. Use them with ``format_table``."""
        if self._is_parquet:
            return {}
        copy = self.copies.find(self.path)
        found = copy.about["formats"] if copy and copy.current else read_sas_file(self.path, names_only=True).formats
        return {name: kind for name, kind in found.items() if kind}


class Library:
    """A read-only folder of datasets. Names ignore case, as in SAS."""

    def __init__(self, name: str, path: str | Path):
        self.name, self.path = name, Path(path)

    def _files(self) -> dict[str, Path]:
        found: dict[str, Path] = {}
        for file in sorted(self.path.iterdir()):
            if file.suffix.lower() in {DATASET, TRANSPORT, ".parquet"}:
                key = file.stem.lower()
                if key in found:
                    raise ValueError(f"{found[key].name} and {file.name} share the name {key!r}")
                found[key] = file
        return found

    def __iter__(self):
        return iter(self._files())

    def __getitem__(self, name: str) -> Dataset:
        files = self._files()
        if name.lower() not in files:
            for file in self.path.iterdir():
                if file.stem.lower() == name.lower() and file.suffix.lower() in OTHER_FILES:
                    raise DataError(f"{file.name} is {OTHER_FILES[file.suffix.lower()]}.")
            raise KeyError(f"No dataset {name!r} in library {self.name!r}. Found: {', '.join(files) or 'none'}")
        catalog = next((f for f in self.path.iterdir() if f.name.lower() == "formats.sas7bcat"), None)
        return Dataset(name.lower(), files[name.lower()], catalog, Copies.of(self.name), self.name)

    def __repr__(self):
        return f"Library({self.name!r}: {', '.join(self) or 'empty'})"


def _practice() -> Path:
    from .course.progress import folder  # it needs nothing else from there

    return folder() / "data"


def configured() -> dict[str, dict]:
    """The team's libraries, and the made-up data of the course if someone has started it."""
    found = json.loads(os.environ.get("STATSFORGE_LIBRARIES", "{}"))
    if "course" not in found and _practice().is_dir():
        found["course"] = {"kind": "sas", "path": str(_practice())}
    return found


def libraries() -> list[str]:
    """Names of the libraries this session's team can use."""
    return sorted(configured())


def lib(name: str):
    found = configured()
    if name not in found:
        raise KeyError(f"No library {name!r} for this team. Found: {', '.join(sorted(found)) or 'none'}")
    settings = found[name]
    if settings["kind"] in ("postgres", "s3"):
        from .database import DatabaseLibrary, ObjectLibrary

        return DatabaseLibrary(name) if settings["kind"] == "postgres" else ObjectLibrary(name)
    if settings["kind"] == "sas":
        return Library(name, settings["path"])
    raise NotImplementedError(f"Library kind {settings['kind']!r} isn't supported.")
