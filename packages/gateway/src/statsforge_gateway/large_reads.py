"""Fetches rows as Arrow, without a Python object for each value.

ADBC is the Arrow project's own way to read databases. It works on whole columns in C, beside the gateway's other work,
so several reads can use several processors. It can't take parameters here. So the PostgreSQL library writes the values
into the statement, with its own quoting, and nothing else ever does.
"""

import re
import threading
import time
from contextlib import contextmanager, suppress

import adbc_driver_postgresql.dbapi as adbc
import pyarrow as pa
import pyarrow.compute as pc

from .rules import RequestError

PATIENCE = 30  # seconds that someone waits for their turn
REST = 600  # seconds that a connection is kept for the next read
DAYS = -719_162, 2_932_896  # the years 1 to 9999, as days and microseconds since 1970
MOMENTS = DAYS[0] * 86_400_000_000, (DAYS[1] + 1) * 86_400_000_000 - 1
SAID = re.compile(r"ERROR:\s+(.*)")
BUSY = "The data gateway is busy, so your turn didn't come. Try again soon."


class LargeReads:
    def __init__(self, address, most: int):
        """``address`` is text, or a function that returns it with the latest password."""
        self._address, self._idle, self._lock = address, [], threading.Lock()
        self._turns = threading.BoundedSemaphore(most)

    def close(self):
        with self._lock:
            idle, self._idle = self._idle, []
        for connection, _ in idle:
            _close(connection)

    @contextmanager
    def rows(self, first: list[str], statement: str, fields: pa.Schema):
        """The batches of a read, in a transaction that only reads. ``first`` runs before it, in the same one."""
        if not self._turns.acquire(timeout=PATIENCE):
            raise RequestError(503, BUSY)
        connection = None
        try:
            with _problems():
                connection = self._begin(first)
                with connection.cursor() as cursor:
                    cursor.execute(statement)
                    with cursor.fetch_record_batch() as reader:
                        yield (_fit(batch, fields) for batch in reader)
                connection.rollback()
            with self._lock:
                self._idle.append((connection, time.monotonic()))
            connection = None
        finally:
            if connection:  # it may still be in the middle of something
                _close(connection)
            self._turns.release()

    def _begin(self, first: list[str]):
        """A connection from an earlier read may have been cut in the meantime. A new one then gets the work."""
        while True:
            with self._lock:
                connection, since = self._idle.pop() if self._idle else (None, 0)
            if connection is None:
                break
            if time.monotonic() - since < REST:
                with suppress(adbc.Error):
                    return _start(connection, first)
            _close(connection)
        connection = adbc.connect(self._address() if callable(self._address) else self._address)
        try:
            return _start(connection, first)
        except BaseException:
            _close(connection)
            raise


def _start(connection, first):
    with connection.cursor() as cursor:
        for statement in ("SET TRANSACTION READ ONLY", *first):
            cursor.execute(statement)
    return connection


def _close(connection):
    with suppress(adbc.Error, RuntimeError):
        connection.close()


@contextmanager
def _problems():
    """Errors from ADBC have the whole statement in them, and that isn't for everyone."""
    try:
        yield
    except (adbc.Error, pa.ArrowException, OSError) as error:
        state = getattr(error, "sqlstate", None) or ""
        said = SAID.search(str(error))
        if state == "57014" or "statement timeout" in str(error):
            raise RequestError(408, "That took too long and was stopped.") from None
        if state == "42501":
            raise RequestError(403, "The Statsforge database role doesn't have permission for that.") from None
        # One that comes in the middle of the rows has no code. Without a message from the server, it is gone.
        if state[:2] in ("22", "23") or state == "42883" or (isinstance(error, OSError) and not state and said):
            raise RequestError(400, said[1] if said else "The data doesn't fit that table.") from None
        raise RequestError(503, f"The database couldn't do that ({state or type(error).__name__}).") from error


def _fit(batch: pa.RecordBatch, fields: pa.Schema) -> pa.RecordBatch:
    columns = []
    for column, field in zip(batch.columns, fields, strict=True):
        if pa.types.is_date32(column.type):
            _check(column.view(pa.int32()), DAYS, field.name)
        elif pa.types.is_timestamp(column.type):
            _check(column.view(pa.int64()), MOMENTS, field.name)
        columns.append(column if column.type == field.type else column.cast(field.type))
    return pa.record_batch(columns, schema=fields)


def _check(numbers, limits, name):
    """PostgreSQL has dates that Python and SAS don't, such as infinity."""
    found = pc.min_max(numbers)
    least, most = found["min"].as_py(), found["max"].as_py()
    if least is not None and (least < limits[0] or most > limits[1]):
        raise RequestError(400, f"{name!r} has a date outside the years 1 to 9999, so it can't be read.")
