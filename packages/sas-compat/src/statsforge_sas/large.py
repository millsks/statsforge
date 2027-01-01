"""Tables that are larger than the session's memory. They stay on its disk, and the work goes through them in parts.

>>> from statsforge_sas import large, lib
>>> trades = lib("warehouse")["trades"].on_disk()
>>> customers = lib("warehouse")["customers"].on_disk()
>>> both = large.sql("SELECT * FROM t JOIN c USING (customer) ORDER BY region", t=trades, c=customers)

Each result is a table on disk too. ``procedures.means``, ``freq``, ``univariate`` and ``reg`` take one as they are, and
so does ``datastep.sort``.
"""

import atexit
import os
import re
import shutil
import tempfile
import threading
import uuid
import weakref
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from . import room
from .database import DataError

GROUP = 200_000  # the most rows that are together in memory and in a file
PART = 32 << 20  # bytes of them, roughly, so that it's fewer rows for a wide table
OURS = re.compile(r"statsforge-large-(\d+)-\w+")
LEAST = 192 << 20  # bytes that DuckDB needs for each processor that it uses
_lock = threading.Lock()
_folder = None
_connection = None


class DiskTable:
    """A table on the session's disk. Delete the variable, or end the session, and the files go too."""

    def __init__(self, path, name: str, labels: dict | None = None, formats: dict | None = None, ours: bool = True):
        self.path, self.name = Path(path), name
        self.labels, self.formats = dict(labels or {}), dict(formats or {})
        about = pq.read_metadata(self.path)
        self.rows, self.schema = about.num_rows, pq.read_schema(self.path)
        self._end = weakref.finalize(self, _remove, self.path) if ours else None

    @property
    def columns(self) -> list[str]:
        return self.schema.names

    def __len__(self) -> int:
        return self.rows

    def __iter__(self):
        return iter(self.columns)

    def __repr__(self):
        size = room.size(self.path.stat().st_size)
        return f"{self.name}: {self.rows:,} rows and {len(self.columns)} columns on disk, {size}"

    def __getattr__(self, name):
        raise AttributeError(
            f"A table on disk has no {name!r}. Use .sql(), .pieces(), .duckdb() or .polars(), or .read(columns=[...]) "
            "for the columns that fit in memory."
        )

    def __getitem__(self, name) -> pd.Series | DiskTable:
        """One column, in memory."""
        if not isinstance(name, str):
            raise TypeError('Name one column, such as table["amount"], or use .read(columns=[...]).')
        return self._read([name])[name]

    def holds_numbers(self, name: str) -> bool:
        kind = self.schema.field(name).type
        return pa.types.is_integer(kind) or pa.types.is_floating(kind) or pa.types.is_decimal(kind)

    def read(self, columns: list[str] | None = None) -> pd.DataFrame:
        """An ordinary pandas table of these columns, or of all of them."""
        from .datastep import _find

        names = self.columns if columns is None else _find(self, columns)
        room.warn_if_large(f"Reading {self.name}", self._need(names), 2)
        return self._read(names)

    def _read(self, names):
        return pq.read_table(self.path, columns=names).to_pandas()

    def _need(self, names) -> float:
        """Arrow's table and the one for pandas are in memory at the same time."""
        with pq.ParquetFile(self.path) as file:
            first = next(file.iter_batches(batch_size=10_000, columns=list(names)), None)
        return 2 * first.nbytes / max(1, first.num_rows) * self.rows if first else 0

    def head(self, rows: int = 5) -> pd.DataFrame:
        with pq.ParquetFile(self.path) as file:
            first = next(file.iter_batches(batch_size=max(1, rows)), None)
        return (first or pa.RecordBatch.from_pylist([], self.schema)).slice(0, rows).to_pandas()

    def batches(self, rows: int | None = None, columns: list[str] | None = None):
        """Arrow batches, one after the other."""
        rows = rows or _together(self.schema if columns is None else [self.schema.field(name) for name in columns])
        with pq.ParquetFile(self.path) as file:
            yield from file.iter_batches(batch_size=rows, columns=columns)

    def pieces(self, rows: int | None = None, columns: list[str] | None = None):
        """Ordinary pandas tables, one after the other."""
        for batch in self.batches(rows, columns):
            yield batch.to_pandas()

    def sql(self, query: str) -> DiskTable:
        """Ask a question about this table, which is called ``data`` in it. The answer is on disk too."""
        return sql(query, data=self)

    def duckdb(self):
        """This table in DuckDB. All of them share one connection, so you can join them."""
        self._stay()
        return connect().read_parquet(str(self.path))

    def polars(self):
        """A lazy table. ``collect(engine="streaming")`` works through it in parts."""
        try:
            import polars
        except ImportError:
            raise ImportError("This needs Polars. Add it to your project with `pixi add polars`.") from None
        self._stay()
        return polars.scan_parquet(self.path)

    def _stay(self):
        """Something else reads the file now, maybe for longer than this variable exists."""
        if self._end:
            self._end.detach()


def save(data, name: str = "Result") -> DiskTable:
    """Keep something on disk: a pandas table, a DuckDB relation, a lazy Polars table, or pandas tables one by one."""
    if isinstance(data, DiskTable):
        return data
    if isinstance(data, pd.DataFrame):
        return write([pa.Table.from_pandas(data, preserve_index=False)], name)
    if hasattr(data, "sink_parquet"):
        path = _new()
        data.sink_parquet(path)
        return DiskTable(path, name)
    if hasattr(data, "fetch_record_batch"):  # a DuckDB relation, and the name of this changed in 2026
        rows = _together([pa.field(name, _rough(kind)) for name, kind in zip(data.columns, data.types, strict=True)])
        reader = (getattr(data, "to_arrow_reader", None) or data.fetch_record_batch)(rows)
        # DuckDB adds up whole numbers as long decimals. Everything else here has ordinary numbers, as SAS does.
        kinds = [field.with_type(pa.float64()) if pa.types.is_decimal(field.type) else field for field in reader.schema]
        return write(reader, name, pa.schema(kinds))
    return write((pa.Table.from_pandas(piece, preserve_index=False) for piece in data), name)


def write(tables, name: str, schema: pa.Schema | None = None, labels=None, formats=None) -> DiskTable:
    """Arrow tables or batches, one after the other. The first one decides the types unless ``schema`` does."""
    path, writer = _new(), None
    try:
        before = _used()
        for data in tables:
            if isinstance(data, pa.RecordBatch):
                data = pa.Table.from_batches([data])
            if writer is None:
                schema = schema or data.schema
                writer = pq.ParquetWriter(path, schema, compression="zstd", compression_level=1)
            if data.schema != schema:
                data = _fit(data, schema, name)
            if data.nbytes > room.free_disk(before + path.stat().st_size):
                raise DataError(
                    f"{name} doesn't fit on this session's disk, which has "
                    f"{room.size(room.free_disk(before + path.stat().st_size))} left. Choose fewer columns or rows, or "
                    "delete tables that you don't need any more."
                )
            writer.write_table(data, row_group_size=_together(schema))
        if writer is None:
            if schema is None:
                raise ValueError("There are no rows, and nothing says which columns there are.")
            writer = pq.ParquetWriter(path, schema)
        writer.close()
        return DiskTable(path, name, labels, formats)
    except BaseException:
        if writer is not None:
            writer.close()
        _remove(path)
        raise


def _together(fields) -> int:
    """How many rows to have in memory at a time. Nobody knows how long a text is, so this guesses."""
    width = sum(field.type.bit_width / 8 if pa.types.is_primitive(field.type) else 40 for field in fields)
    return int(max(1000, min(GROUP, PART / max(1, width))))


def _rough(kind) -> pa.DataType:
    return pa.string() if str(kind).startswith(("VARCHAR", "BLOB", "STRUCT", "MAP")) else pa.float64()


def _fit(data: pa.Table, schema: pa.Schema, name: str) -> pa.Table:
    if data.schema.names != schema.names:
        raise DataError(f"The parts of {name} don't all have the same columns.")
    try:
        return data.cast(schema)
    except pa.ArrowInvalid, pa.ArrowNotImplementedError, pa.ArrowTypeError:
        both = zip(data.schema, schema, strict=True)
        other = next(one.name for one, first in both if one.type != first.type)
        raise DataError(f"The parts of {name} have different kinds of values in {other}.") from None


def sql(query: str, **tables) -> DiskTable:
    """Ask DuckDB, and keep the answer on disk. It sorts, joins and summarizes tables that don't fit in memory.

    Each table gets the name that you give it here: ``large.sql("SELECT * FROM t WHERE amount > 100", t=trades)``.
    Missing values sort last in SQL. Write ``NULLS FIRST`` for the order that SAS uses, or use ``datastep.sort``.
    """
    database = connect()
    from duckdb import OutOfMemoryException

    with database.cursor() as connection:  # a cursor has views of its own, so nobody's names get in the way
        for name, data in tables.items():
            if isinstance(data, DiskTable):
                data = connection.read_parquet(str(data.path))
            connection.register(name, data)
        kinds = [statement.type.name for statement in connection.extract_statements(query)]
        if kinds not in (["SELECT"], ["SELECT_STATEMENT"]):
            raise ValueError("Give one query that has rows as its answer. It starts with SELECT or WITH.")
        try:
            return save(connection.sql(query))
        except (OutOfMemoryException, OSError) as error:
            if "Out of Memory" not in str(error):
                raise
            raise MemoryError(
                f"DuckDB needs more than the {room.size(room.free_memory() or 0)} that this session has left. Close "
                "other notebooks, or delete variables that you don't need. If it still doesn't fit, your team needs a "
                "larger mem_limit."
            ) from None


def connect():
    """DuckDB, with limits that fit this session. It uses the session's disk when memory gets short."""
    global _connection
    try:
        import duckdb
    except ImportError:
        raise ImportError("This needs DuckDB. Add it to your project with `pixi add python-duckdb`.") from None
    with _lock:
        if _connection is None:
            _connection = duckdb.connect()
            _connection.execute(f"SET temp_directory = '{str(_place() / 'duckdb').replace(chr(39), chr(39) * 2)}'")
    pa.default_memory_pool().release_unused()  # what earlier work is done with, so that it counts as free
    free = room.free_memory() or 2 << 30
    # Not all, because pandas, Arrow and the notebook need some too, and DuckDB doesn't count everything that it uses.
    memory = max(64 << 20, min(max(LEAST, int(free * 0.6)), int(free * 0.9)))
    for name, value in {
        "memory_limit": f"{memory >> 20}MiB",
        "threads": max(1, min(room.cores(), memory // LEAST)),
        "max_temp_directory_size": f"{max(1, room.free_disk(_used()) // 2 >> 20)}MiB",
    }.items():
        _connection.execute(f"SET {name} = '{value}'")
    return _connection


def _place() -> Path:
    """This program's own folder. Those of programs that were ended from outside are removed."""
    global _folder
    if _folder is None or not _folder.exists():
        place = room.scratch()
        place.mkdir(parents=True, exist_ok=True)
        for old in place.iterdir():
            if (found := OURS.fullmatch(old.name)) and not _runs(int(found[1])):
                shutil.rmtree(old, ignore_errors=True)
        _folder = Path(tempfile.mkdtemp(prefix=f"statsforge-large-{os.getpid()}-", dir=place))
        atexit.register(shutil.rmtree, _folder, ignore_errors=True)
    return _folder


def _runs(pid: int) -> bool:
    try:
        import psutil
    except ImportError:
        return True
    return psutil.pid_exists(pid)


def _new() -> Path:
    path = _place() / f"{uuid.uuid4().hex}.parquet"
    path.touch()
    return path


def _used() -> int:
    """Everything of ours on this disk, including what other notebooks of this session wrote."""
    total = 0
    for folder in room.scratch().glob("statsforge-large-*"):
        for file in folder.rglob("*"):
            try:
                total += file.stat().st_size
            except OSError:
                continue
    return total


def _remove(path: Path):
    path.unlink(missing_ok=True)
