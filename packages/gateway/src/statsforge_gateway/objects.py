"""Parquet in S3-compatible object storage, with one folder for each library.

Table names are only ever matched against what is in the library's folder, never turned into a path. So no name can
lead out of it. Only this process has the storage account's key.
"""

import logging
import os
import tempfile
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from functools import reduce

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.fs as fs
import pyarrow.parquet as pq
from psycopg import sql

from .history import of_bytes, of_files
from .rules import RequestError, View

# Newer S3 clients add checksums that other companies' storage may not know. Requests are already signed.
os.environ.setdefault("AWS_REQUEST_CHECKSUM_CALCULATION", "when_required")
os.environ.setdefault("AWS_RESPONSE_CHECKSUM_VALIDATION", "when_required")

log = logging.getLogger("statsforge.gateway")
BATCH = 20_000
END = ".parquet"
CATALOG_SECONDS = 30  # for one request, which then has the rest the next time
MOST_KNOWN = 50_000  # tables whose columns are remembered
COMPARE = {"=": pc.equal, "!=": pc.not_equal, "<": pc.less, "<=": pc.less_equal, ">": pc.greater}
COMPARE[">="] = pc.greater_equal
UNFIT = (pa.ArrowInvalid, pa.ArrowNotImplementedError, pa.ArrowTypeError, pa.ArrowKeyError, ValueError, TypeError)


class ObjectStorage:
    def __init__(self, options: dict, key, new_name, seconds: int = 300):
        """``key`` returns the current access key and secret key. ``new_name`` is the pattern for new tables."""
        self._options, self._key, self._new_name, self._seconds = options, key, new_name, seconds
        self._client, self._made_with = None, None
        self._described: dict[tuple, list] = {}
        # S3 has no dependable way to say "only if it isn't there yet", so saves to one table take turns.
        self._saving = defaultdict(threading.Lock)

    def files(self) -> fs.FileSystem:
        key = self._key()
        if key != self._made_with:
            scheme, _, address = self._options["endpoint"].partition("://")
            self._client = fs.S3FileSystem(
                access_key=key[0],
                secret_key=key[1],
                endpoint_override=address,
                scheme=scheme,
                region=self._options.get("region", "us-east-1"),
                tls_ca_file_path=self._options.get("ca_file") or None,
                connect_timeout=10,
                request_timeout=60,
                allow_delayed_open=True,  # small files go in one request
            )
            self._made_with = key
        return self._client

    @contextmanager
    def _storage(self):
        try:
            yield self.files()
        except FileNotFoundError:
            raise RequestError(404, "That table isn't there any more.") from None
        except pa.ArrowInvalid as error:
            log.warning("Unreadable data in object storage: %s", error)
            raise RequestError(400, "That table's files aren't readable Parquet.") from None
        except OSError as error:
            log.error("Object storage: %s", error)
            if "ACCESS_DENIED" in str(error):
                raise RequestError(403, "The Statsforge storage account doesn't have permission for that.") from None
            raise RequestError(503, "The object storage isn't answering, or refused the request.") from None

    def check(self, folders):
        """Log libraries that can't be listed, so a wrong bucket or key doesn't wait for someone to need it."""
        for folder in sorted(set(folders)):
            try:
                with self._storage() as storage:
                    storage.get_file_info(fs.FileSelector(folder))
            except RequestError as error:
                # A folder that doesn't exist yet appears with the first save. A bucket has to be there.
                bucket = folder.partition("/")[0]
                if error.status != 404 or not self._exists(bucket):
                    log.error("The object storage library at %s doesn't work: %s", folder, error)

    def _exists(self, path):
        try:
            with self._storage() as storage:
                return storage.get_file_info(path).type != fs.FileType.NotFound
        except RequestError:
            return False

    def _tables(self, storage, folder) -> dict[str, list]:
        found = {}
        for item in storage.get_file_info(fs.FileSelector(folder, allow_not_found=True)):
            if item.type == fs.FileType.File and item.base_name.endswith(END):
                name = item.base_name.removesuffix(END)
            elif item.type == fs.FileType.Directory:
                name = item.base_name
            else:
                continue
            if name and name[0] not in "._":
                found.setdefault(name, []).append(item)
        return found

    def tables(self, caller, folder: str) -> list[str]:
        with self._storage() as storage:
            return sorted(self._tables(storage, folder))

    def _open(self, storage, folder, table) -> ds.Dataset:
        """Find a table, ignoring case as SAS does. It is one file, or a folder of files as Spark writes them."""
        found = self._tables(storage, folder)
        matches = [name for name in found if name.lower() == table.lower()]
        name = table if table in matches else matches[0] if len(matches) == 1 else None
        if len(matches) > 1 and name is None:
            raise RequestError(409, f"Several tables match {table!r}. Use the exact upper and lower case.")
        if name is None:
            raise RequestError(404, f"No table {table!r} in this library.")
        if len(found[name]) > 1:
            raise RequestError(409, f"{name!r} is both a file and a folder, so it isn't clear which one to read.")
        (item,) = found[name]
        if item.type == fs.FileType.File:
            return ds.dataset([item.path], format="parquet", filesystem=storage)
        inside = storage.get_file_info(fs.FileSelector(item.path, recursive=True))
        paths = [
            file.path
            for file in inside
            if file.type == fs.FileType.File
            and file.path.endswith(END)
            and not any(part[0] in "._" for part in file.path.removeprefix(item.path).strip("/").split("/"))
        ]
        if not paths:
            raise RequestError(404, f"The folder {name!r} has no Parquet files.")
        # Folders such as region=EAST become a column.
        hive = ds.partitioning(flavor="hive")
        return ds.dataset(
            sorted(paths), format="parquet", filesystem=storage, partitioning=hive, partition_base_dir=item.path
        )

    def describe(self, caller, folder: str, table: str) -> View:
        with self._storage() as storage:
            schema = self._open(storage, folder, table).schema
        columns = []
        for field in schema:
            label = (field.metadata or {}).get(b"label")
            columns.append((field.name, str(field.type), label.decode() if label else None))
        return View(sql.SQL(""), columns)

    def catalog(self, caller, folder: str) -> tuple[list[dict], bool]:
        """Every table with its columns. Each means opening a file, so there is a time limit, and answers are kept."""
        until, found = time.monotonic() + CATALOG_SECONDS, []
        with self._storage() as storage:
            tables = self._tables(storage, folder)
        for table, items in sorted(tables.items()):
            # A folder doesn't say when its files changed, so it is looked at again after an hour.
            hour = 0 if all(item.type == fs.FileType.File for item in items) else int(time.time() // 3600)
            key = hour, tuple((item.path, item.size, item.mtime_ns) for item in items)
            if key not in self._described:
                if time.monotonic() > until:
                    return found, False
                try:
                    columns = self.describe(caller, folder, table).columns
                except RequestError as error:
                    if error.status not in (400, 404, 409):
                        raise
                    columns = []  # it isn't Parquet, for example. Its name is in the list of tables too.
                if len(self._described) > MOST_KNOWN:
                    self._described.clear()
                self._described[key] = columns
            found.append({"table": table, "label": None, "columns": self._described[key], "limits": ()})
        return found, True

    def read(self, caller, folder: str, table: str, request: dict, sink, max_bytes: int) -> tuple[int, View, str]:
        if isinstance(request, dict) and {"by", "stats"} & set(request):
            raise RequestError(400, "Totals only work on database tables. Read the columns you need and use DuckDB.")
        if not isinstance(request, dict) or set(request) - {"columns", "where", "limit"}:
            raise RequestError(400, "A read takes columns, where and limit.")
        limit = request.get("limit")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
            raise RequestError(400, "limit must be a whole number.")
        until = time.monotonic() + self._seconds
        with self._storage() as storage:
            data = self._open(storage, folder, table)
            items = storage.get_file_info(data.files)
            fingerprint = of_files((item.path, item.size, item.mtime_ns) for item in items)
            names = request.get("columns") or data.schema.names
            if not isinstance(names, list):
                raise RequestError(400, "columns must be a list of names.")
            fields = [_field(data.schema, name) for name in names]
            # As with the database, exact decimals become floating point, as in SAS and pandas.
            columns = [_plain(field) for field in fields]
            wanted = pa.schema(
                [pa.field(f.name, pa.float64() if pa.types.is_decimal(f.type) else f.type) for f in fields]
            )
            where, missing = _where(data.schema, request.get("where") or [])
            columns += [_plain(data.schema.field(name)) for name, _ in missing]
            try:
                rows = data.scanner(
                    columns={str(place): column for place, column in enumerate(columns)},
                    filter=where,
                    batch_size=BATCH if limit is None else min(BATCH, max(limit, 1)),
                    # The gateway's memory is shared, so it reads only a little ahead.
                    batch_readahead=4,
                    fragment_readahead=2,
                )
            except UNFIT:
                raise RequestError(400, "A filter doesn't fit the type of its column.") from None
            total = 0
            with pa.ipc.new_stream(sink, wanted, options=pa.ipc.IpcWriteOptions(compression="zstd")) as writer:
                for batch in rows.to_batches() if limit != 0 else ():
                    for place, (_, keep) in enumerate(missing, start=len(fields)):
                        gone = pc.is_null(batch.column(str(place)), nan_is_null=True)
                        batch = batch.filter(gone if keep else pc.invert(gone))
                    if limit is not None:
                        batch = batch.slice(0, limit - total)
                    if batch.num_rows:
                        writer.write_batch(pa.record_batch(batch.columns[: len(fields)], schema=wanted))
                    total += batch.num_rows
                    if sink.tell() > max_bytes:
                        raise RequestError(413, "That result is too large. Choose fewer columns or add a filter.")
                    if time.monotonic() > until:
                        raise RequestError(408, "That took too long and was stopped.")
                    if total == limit:
                        break
        return total, View(sql.SQL(""), []), fingerprint

    def write(self, caller, folder: str, table: str, mode: str, source) -> tuple[int, str]:
        """Save an Arrow stream as one Parquet file. Readers see the old file or the new one, never part of one."""
        if mode == "append":
            raise RequestError(400, "Tables in object storage can't be added to. Use a new name, or mode='replace'.")
        if not self._new_name.fullmatch(table):
            raise RequestError(400, "Use lowercase letters, numbers and underscores for a table name.")
        with tempfile.TemporaryFile() as file:
            try:
                reader = pa.ipc.open_stream(source)
                names = reader.schema.names
                if not names or len(set(names)) != len(names) or not all(names):
                    raise RequestError(400, "Column names must be present and unique.")
                total = 0
                with pq.ParquetWriter(file, reader.schema) as writer:
                    for batch in reader:
                        writer.write_batch(batch)
                        total += batch.num_rows
            except UNFIT as error:
                log.info("Couldn't write Parquet: %s", error)
                raise RequestError(400, "That data can't be saved as Parquet.") from None
            file.seek(0)
            with self._saving[f"{folder}/{table}"], self._storage() as storage:
                self._check_place(storage, folder, table, mode)
                with storage.open_output_stream(f"{folder}/{table}{END}") as upload:
                    while chunk := file.read(8 << 20):
                        upload.write(chunk)
        return total, of_bytes(source)

    def _check_place(self, storage, folder, table, mode):
        for name, items in self._tables(storage, folder).items():
            if name.lower() != table.lower():
                continue
            if any(item.type == fs.FileType.Directory for item in items):
                raise RequestError(409, f"{name!r} is a folder of files, so it can't be replaced from here.")
            if mode == "create":
                raise RequestError(409, f"{name!r} already exists. Use mode='replace'.")
            if name != table:
                raise RequestError(409, f"{name!r} already exists with different upper and lower case.")
        # A list can be a moment behind on some storage. Asking for the file itself isn't.
        if mode == "create" and storage.get_file_info(f"{folder}/{table}{END}").type != fs.FileType.NotFound:
            raise RequestError(409, f"{table!r} already exists. Use mode='replace'.")


def _field(schema, name) -> pa.Field:
    if not isinstance(name, str) or name not in schema.names:
        raise RequestError(400, f"No column {name!r} in this table.")
    if schema.names.count(name) > 1:
        raise RequestError(400, f"This table has several columns called {name!r}.")
    return schema.field(name)


def _plain(field) -> pc.Expression:
    """A column that can be compared: numbers instead of exact decimals, and text instead of codes for it."""
    column = ds.field(field.name)
    if pa.types.is_decimal(field.type):
        return column.cast(pa.float64())
    return column


def _where(schema, conditions):
    """The filter, and for floating-point columns whether to keep rows where they are missing.

    PyArrow skips parts of a file by their lowest and highest values, which leave out NaN. So the filter alone can
    get NaN wrong either way, and those columns are checked again afterwards.
    """
    found, missing = [], []
    if not isinstance(conditions, list):
        raise RequestError(400, "where must be a list of filters.")
    for condition in conditions:
        if not isinstance(condition, list) or len(condition) != 3:
            raise RequestError(400, "Each filter is a column, an operator and a value.")
        name, operator, value = condition
        field = _field(schema, name)
        column, kind = _plain(field), field.type
        if pa.types.is_dictionary(kind):
            column, kind = column.cast(kind.value_type), kind.value_type
        elif pa.types.is_decimal(kind):
            kind = pa.float64()
        if pa.types.is_floating(kind):
            missing.append((name, value is None and operator == "="))
        try:
            if value is None and operator in ("=", "!="):
                if not pa.types.is_floating(kind):
                    found.append(column.is_null() if operator == "=" else column.is_valid())
            elif operator == "in" and isinstance(value, list):
                values = [_value(item, kind) for item in value if item is not None]
                if values:
                    found.append(reduce(lambda a, b: a | b, (column == item for item in values)))
                else:
                    found.append(pc.scalar(False))
            elif operator == "like" and isinstance(value, str):
                found.append(pc.match_like(column, value))
            elif operator in COMPARE and isinstance(value, (str, int, float, bool)):
                found.append(COMPARE[operator](column, _value(value, kind)))
            else:
                raise RequestError(400, f"Filters can use {', '.join([*COMPARE, 'like', 'in'])} with simple values.")
        except UNFIT:
            raise RequestError(400, f"{value!r} doesn't fit the column {name!r}, which has the type {kind}.") from None
    return (reduce(lambda a, b: a & b, found) if found else None), missing


def _value(value, kind) -> pa.Scalar:
    if isinstance(value, bool) != pa.types.is_boolean(kind):
        raise ValueError
    if not isinstance(value, str):
        return pa.scalar(value)
    if pa.types.is_timestamp(kind) and kind.tz:
        try:
            return pa.scalar(value).cast(kind)
        except pa.ArrowInvalid:  # without a time zone it means UTC, as in the database
            return pc.assume_timezone(pa.scalar(value).cast(pa.timestamp(kind.unit)), "UTC").cast(kind)
    return pa.scalar(value).cast(kind)
