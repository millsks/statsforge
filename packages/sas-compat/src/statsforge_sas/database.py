"""Database tables and object storage as named libraries, through the Statsforge data gateway.

The gateway checks your team on every request. No password or storage key exists in a session.
"""

import os
import tempfile
import time
import warnings
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from datetime import time as time_of_day
from decimal import Decimal
from urllib.parse import quote

import numpy as np
import pandas as pd
import pyarrow as pa
import requests
from urllib3.exceptions import NewConnectionError

from . import records, room
from .sources import authority


class DataError(Exception):
    """The gateway refused or couldn't do something. The message says why."""


class LimitedData(UserWarning):
    """The table holds more than you are allowed to see."""


def _filters(where) -> list[list]:
    """As the gateway reads them. Dates and NumPy's numbers come from a form or a table, and JSON has neither."""

    def plain(value):
        if isinstance(value, list | tuple | set | np.ndarray | pd.Series):
            return [plain(one) for one in value]
        if isinstance(value, date | time_of_day | np.datetime64):
            return (pd.Timestamp(value) if isinstance(value, np.datetime64) else value).isoformat()
        if isinstance(value, Decimal):
            return str(value)
        return value.item() if isinstance(value, np.generic) else value

    return [[plain(one) for one in item] for item in where or []]


LIMITS = {
    "rows": "some rows are left out",
    "columns": "some columns are left out",
    "values": "some values are masked",
}


JOBS_WAIT = 300
HUB_AWAY = "The hub isn't answering"  # what the gateway says before it has done anything


def _never_arrived(error: requests.ConnectionError) -> bool:
    reason = getattr(error.args[0] if error.args else None, "reason", None)
    return isinstance(error, requests.ConnectTimeout) or isinstance(reason, NewConnectionError)


class DatabaseLibrary:
    def __init__(self, name: str):
        self.name = name

    def _call(self, method: str, table: str | None = None, what: str = "tables", **options):
        base = os.environ.get("STATSFORGE_DATA_URL")
        if not base:
            raise DataError("No data gateway is configured for this session.")
        url = f"{base}/v1/libraries/{quote(self.name, safe='')}/{what}"
        if table is not None:
            url += f"/{quote(table, safe='')}"
        headers = {"Authorization": f"token {os.environ.get('JUPYTERHUB_API_TOKEN', '')}"}
        headers["X-Statsforge-Program"] = records.program()  # so that a result is linked with what it was made from
        # Nobody is there to run a job's code again, so it waits while Statsforge restarts.
        patience = time.monotonic() + (JOBS_WAIT if os.environ.get("STATSFORGE_JOB") else 0)
        while True:
            if hasattr(options.get("data"), "seek"):
                options["data"].seek(0)
            try:
                response = requests.request(
                    method, url, headers=headers, timeout=(10, 900), verify=authority(), **options
                )
            except requests.ConnectionError as error:
                # A save that was cut off may have worked, and doing it again could add the rows twice.
                if time.monotonic() > patience or (method == "PUT" and not _never_arrived(error)):
                    raise DataError("The data gateway isn't answering.") from None
            else:
                if time.monotonic() > patience or response.status_code != 503 or HUB_AWAY not in response.text:
                    break
            time.sleep(3)
        if not response.ok:
            try:
                message = response.json()["message"]
            except ValueError, KeyError:
                message = f"The data gateway answered {response.status_code}."
            raise (KeyError if response.status_code == 404 else DataError)(message)
        return response

    def catalog(self) -> dict:
        """Every table with its columns and descriptions, for ``statsforge_sas.catalog``."""
        return self._call("GET", what="catalog").json()

    def __iter__(self):
        return iter(self._call("GET").json()["tables"])

    def __getitem__(self, name: str) -> DatabaseTable:
        return DatabaseTable(name, self)

    def __setitem__(self, name: str, frame: pd.DataFrame):
        self[name].save(frame)

    def __repr__(self):
        return f"{type(self).__name__}({self.name!r})"


class ObjectLibrary(DatabaseLibrary):
    """Parquet in object storage. The gateway holds the key to it, so this works like a database library."""


@dataclass(frozen=True)
class DatabaseTable:
    name: str
    library: DatabaseLibrary

    def head(self, rows: int = 5) -> pd.DataFrame:
        return self.read(limit=rows)

    def read(self, columns: list[str] | None = None, where: list[tuple] | None = None, limit: int | None = None):
        """Read rows. The database applies the filters, such as ``where=[("region", "=", "EAST")]``."""
        return self._ask({"columns": columns, "where": _filters(where), "limit": limit})

    def totals(
        self,
        by: str | list[str] | None = None,
        stats: dict[str, str | list[str]] | None = None,
        where: list[tuple] | None = None,
        limit: int | None = None,
    ) -> pd.DataFrame:
        """Count and summarize in the database, so only the totals travel.

        >>> table.totals(by="region", stats={"amount": ["sum", "mean"]})

        The result has one row for each group, with the columns region, rows, amount_sum and amount_mean.
        Totals are count, sum, mean, std, min and max. They leave out missing values, as in SAS and pandas.
        Rows with a missing ``by`` value are kept, as their own group. Leave out ``by`` for one overall row.
        """
        pairs = [
            [column, total]
            for column, totals in (stats or {}).items()
            for total in ([totals] if isinstance(totals, str) else totals)
        ]
        groups = [by] if isinstance(by, str) else list(by or [])
        return self._ask({"by": groups, "stats": pairs, "where": _filters(where), "limit": limit})

    def on_disk(self, columns: list[str] | None = None, where: list[tuple] | None = None, limit: int | None = None):
        """The rows in files on the session's disk, for a table that is too large for memory."""
        from . import large

        request = {"columns": columns, "where": _filters(where), "limit": limit}
        with self._rows(request) as (reader, _):
            return large.write(reader, self.name, reader.schema)

    def _ask(self, request: dict) -> pd.DataFrame:
        with self._rows(request) as (reader, count):
            found, warned = [], False
            for batch in reader:
                found.append(batch)
                if not warned and count and batch.num_rows:
                    # Arrow's table and the one for pandas are in memory at the same time.
                    room.warn_if_large(f"Reading {self.name}", 2 * batch.nbytes / batch.num_rows * count, 3)
                    warned = True
            return pa.Table.from_batches(found, reader.schema).to_pandas()

    @contextmanager
    def _rows(self, request: dict):
        with self.library._call("POST", self.name, json=request, stream=True) as response:
            limits = [
                LIMITS[name] for name in response.headers.get("X-Statsforge-Limits", "").split(",") if name in LIMITS
            ]
            if limits:
                message = f"Your access shows only part of {self.name!r}: {', '.join(limits)}. Totals are affected too."
                warnings.warn(message, LimitedData, stacklevel=5)
            response.raw.decode_content = True
            records.describe()
            yield pa.ipc.open_stream(response.raw), int(response.headers.get("X-Statsforge-Rows", 0))

    def save(self, frame: pd.DataFrame, mode: str = "create") -> int:
        """Save rows and return how many. ``mode`` is create, append or replace. Takes a table on disk too."""
        from .large import DiskTable

        large = isinstance(frame, DiskTable)
        table = None if large else pa.Table.from_pandas(frame, preserve_index=False)
        with tempfile.TemporaryFile() as body:
            if large:
                options = pa.ipc.IpcWriteOptions(compression="zstd")
                with pa.ipc.new_stream(body, frame.schema, options=options) as writer:
                    for batch in frame.batches(20_000):
                        writer.write_batch(batch)
            else:
                with pa.ipc.new_stream(body, table.schema) as writer:
                    writer.write_table(table, max_chunksize=20_000)
            body.seek(0)
            records.describe()
            return self.library._call("PUT", self.name, params={"mode": mode}, data=body).json()["rows"]

    @property
    def columns(self) -> list[dict]:
        """The name, type and label of each column."""
        return self.library._call("GET", self.name).json()["columns"]

    @property
    def labels(self) -> dict[str, str | None]:
        """Column names and their database comments."""
        return {column["name"]: column["label"] for column in self.columns}
