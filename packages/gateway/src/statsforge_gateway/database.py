"""The database work. Names are checked and quoted, values are always parameters, and there is no raw SQL.

Two roles serve everyone. Reads always use the read role, and only an approved save uses the
read/write role. Both can reach every team's schema, so SQL written by a user must never run
here: PostgreSQL offers too many ways to step outside a schema from inside a query.
"""

import re
from contextlib import contextmanager
from itertools import batched

import psycopg
import pyarrow as pa
from psycopg import sql
from psycopg.types.numeric import FloatLoader
from psycopg_pool import ConnectionPool

BATCH = 20_000
NEW_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
OPERATORS = {"=": "=", "!=": "<>", "<": "<", "<=": "<=", ">": ">", ">=": ">=", "like": "LIKE"}

_ARROW = {
    "int2": pa.int64(),
    "int4": pa.int64(),
    "int8": pa.int64(),
    "float4": pa.float64(),
    "float8": pa.float64(),
    "numeric": pa.float64(),  # SAS and pandas use floating point rather than exact decimals
    "bool": pa.bool_(),
    "date": pa.date32(),
    "timestamp": pa.timestamp("us"),
    "timestamptz": pa.timestamp("us", tz="UTC"),
}

NUMBERS = {"int2", "int4", "int8", "float4", "float8", "numeric"}
TEXT = {"text", "varchar", "bpchar"}
ORDERED = NUMBERS | TEXT | {"date", "timestamp", "timestamptz"}
# What each total is called, its SQL, and the column types it works on. None means every type.
TOTALS = {
    "count": ("count({})", None),
    "sum": ("sum({})", NUMBERS),
    "mean": ("avg({})::float8", NUMBERS),
    "std": ("stddev_samp({})::float8", NUMBERS),
    "min": ("min({})", ORDERED),
    "max": ("max({})", ORDERED),
}


class RequestError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _postgres_type(kind: pa.DataType) -> str:
    if pa.types.is_dictionary(kind):
        kind = kind.value_type
    for test, name in (
        (pa.types.is_boolean, "boolean"),
        (pa.types.is_integer, "bigint"),
        (pa.types.is_floating, "double precision"),
        (pa.types.is_date, "date"),
        (pa.types.is_null, "text"),
    ):
        if test(kind):
            return name
    if pa.types.is_string(kind) or pa.types.is_large_string(kind) or pa.types.is_string_view(kind):
        return "text"
    if pa.types.is_timestamp(kind):
        return "timestamptz" if kind.tz else "timestamp"
    raise RequestError(400, f"Columns of type {kind} can't be saved.")


class Database:
    def __init__(self, read_url, write_url=None, max_connections: int = 10, statement_seconds: int = 300):
        """Each address is text, or a function that returns it with the latest password for a new connection."""
        self._statement_ms = statement_seconds * 1000

        def pool(url):
            check = ConnectionPool.check_connection
            return ConnectionPool(url, min_size=0, max_size=max_connections, timeout=30, open=True, check=check)

        self._readers = pool(read_url)
        self._writers = pool(write_url) if write_url else None

    def close(self):
        self._readers.close()
        if self._writers:
            self._writers.close()

    @contextmanager
    def _transaction(self, caller, write: bool):
        pool = self._writers if write else self._readers
        if pool is None:
            raise RequestError(403, "This Statsforge installation can only read from the database.")
        try:
            with pool.connection() as connection, connection.transaction():
                connection.adapters.register_loader("numeric", FloatLoader)
                connection.execute(f"SET TRANSACTION {'READ WRITE' if write else 'READ ONLY'}")
                # The database sees one role, so this is how its own logs show who was behind it.
                label = re.sub(r"[^ -~]", "?", f"statsforge {caller.team} {caller.username}")[:63]
                connection.execute(
                    "SELECT set_config('application_name', %s, true), set_config('statement_timeout', %s, true), "
                    "set_config('search_path', 'pg_catalog', true)",
                    [label, str(self._statement_ms)],
                )
                yield connection
        except psycopg.errors.QueryCanceled:
            raise RequestError(408, "That took too long and was stopped.") from None
        except psycopg.errors.DependentObjectsStillExist:
            raise RequestError(409, "Other database objects depend on that table, so it can't be replaced.") from None
        except psycopg.errors.DuplicateTable, psycopg.errors.UniqueViolation:
            raise RequestError(409, "That conflicts with data that already exists.") from None
        except psycopg.errors.InsufficientPrivilege:
            raise RequestError(403, "The Statsforge database role doesn't have permission for that.") from None
        except (psycopg.DataError, psycopg.IntegrityError, psycopg.errors.UndefinedFunction) as error:
            raise RequestError(400, error.diag.message_primary or "The data doesn't fit that table.") from None
        except psycopg.Error as error:
            raise RequestError(503, f"The database couldn't do that ({type(error).__name__}).") from error

    def tables(self, caller, schema: str) -> list[str]:
        with self._transaction(caller, write=False) as connection:
            return self._tables(connection, schema)

    def _tables(self, connection, schema):
        rows = connection.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f') ORDER BY 1",
            [schema],
        )
        return [name for (name,) in rows]

    def _resolve(self, connection, schema, table) -> str:
        """Find a table, ignoring case as SAS does."""
        matches = [name for name in self._tables(connection, schema) if name.lower() == table.lower()]
        if table in matches:
            return table
        if len(matches) > 1:
            raise RequestError(409, f"Several tables match {table!r}. Use the exact upper and lower case.")
        if not matches:
            raise RequestError(404, f"No table {table!r} in this library.")
        return matches[0]

    def _columns(self, connection, schema, table) -> list[tuple[str, str, str | None]]:
        rows = connection.execute(
            "SELECT a.attname, t.typname, col_description(a.attrelid, a.attnum) FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_type t ON t.oid = a.atttypid "
            "WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum",
            [schema, table],
        )
        return list(rows)

    def describe(self, caller, schema: str, table: str) -> list[dict]:
        with self._transaction(caller, write=False) as connection:
            found = self._columns(connection, schema, self._resolve(connection, schema, table))
            return [{"name": name, "type": kind, "label": label} for name, kind, label in found]

    def read(self, caller, schema: str, table: str, request: dict, sink, max_bytes: int) -> int:
        """Write the rows to ``sink`` as an Arrow stream and return how many there were."""
        with self._transaction(caller, write=False) as connection:
            table = self._resolve(connection, schema, table)
            available = {name: kind for name, kind, _ in self._columns(connection, schema, table)}
            totals = isinstance(request, dict) and bool({"by", "stats"} & set(request))
            build = _build_totals if totals else _build_select
            statement, values, fields = build(schema, table, available, request)
            total = 0
            # PostgreSQL uses only one processor for a server-side cursor, which is too slow for totals.
            with (
                connection.cursor(name=None if totals else "rows") as cursor,
                pa.ipc.new_stream(sink, fields, options=pa.ipc.IpcWriteOptions(compression="zstd")) as writer,
            ):
                if totals:
                    found = cursor.stream(statement, values)
                else:
                    found = cursor.execute(statement, values)
                for rows in batched(found, BATCH, strict=False):
                    columns = [
                        pa.array(column, type=field.type)
                        for column, field in zip(zip(*rows, strict=True), fields, strict=True)
                    ]
                    writer.write_batch(pa.record_batch(columns, schema=fields))
                    total += len(rows)
                    if sink.tell() > max_bytes:
                        raise RequestError(413, "That result is too large. Choose fewer columns or add a filter.")
            return total

    def write(self, caller, schema: str, table: str, mode: str, source) -> int:
        """Save an Arrow stream. The whole change succeeds or nothing changes."""
        try:
            reader = pa.ipc.open_stream(source)
        except pa.ArrowInvalid:
            raise RequestError(400, "The data isn't an Arrow stream.") from None
        names = reader.schema.names
        if not names or len(set(names)) != len(names):
            raise RequestError(400, "Column names must be present and unique.")
        if any(not name or "\0" in name or len(name.encode()) > 63 for name in names):
            raise RequestError(400, "Column names must be 1 to 63 bytes long.")
        kinds = [_postgres_type(field.type) for field in reader.schema]

        with self._transaction(caller, write=True) as connection:
            existing = [name for name in self._tables(connection, schema) if name.lower() == table.lower()]
            if mode == "append":
                table = self._resolve(connection, schema, table)
                available = {name for name, _, _ in self._columns(connection, schema, table)}
                if set(names) != available:
                    different = ", ".join(sorted(set(names) ^ available))
                    raise RequestError(400, f"The columns don't match the table. Check: {different}")
            else:
                if not NEW_NAME.fullmatch(table):
                    raise RequestError(400, "Use lowercase letters, numbers and underscores for a table name.")
                if existing and mode == "create":
                    raise RequestError(409, f"{existing[0]!r} already exists. Use mode='replace' or 'append'.")
                if existing and existing != [table]:
                    raise RequestError(409, f"{existing[0]!r} already exists with different upper and lower case.")
                if existing:
                    connection.execute(sql.SQL("DROP TABLE {}").format(sql.Identifier(schema, table)))
                definitions = sql.SQL(", ").join(
                    sql.SQL("{} {}").format(sql.Identifier(name), sql.SQL(kind))
                    for name, kind in zip(names, kinds, strict=True)
                )
                connection.execute(sql.SQL("CREATE TABLE {} ({})").format(sql.Identifier(schema, table), definitions))

            total = 0
            columns = sql.SQL(", ").join(map(sql.Identifier, names))
            copy_in = sql.SQL("COPY {} ({}) FROM STDIN").format(sql.Identifier(schema, table), columns)
            with connection.cursor() as cursor, cursor.copy(copy_in) as copy:
                for batch in reader:
                    for row in zip(*(column.to_pylist() for column in batch.columns), strict=True):
                        copy.write_row(row)
                    total += batch.num_rows
            return total


def _build_select(schema, table, available, request):
    _only(request, {"columns", "where", "limit"}, "A read takes columns, where and limit.")
    names = request.get("columns") or list(available)
    if not isinstance(names, list) or not names:
        raise RequestError(400, "columns must be a list of names.")
    selected = [_value(available, name) for name in names]
    statement = sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(selected), _name(schema, table))
    conditions, values = _conditions(available, request)
    limit, more = _limit(request)
    fields = pa.schema([pa.field(name, _ARROW.get(available[name], pa.string())) for name in names])
    return statement + conditions + limit, values + more, fields


def _build_totals(schema, table, available, request):
    """One row for each group. ``by`` lists columns, and ``stats`` lists pairs of a column and a total."""
    _only(request, {"by", "stats", "where", "limit"}, "Totals take by, stats, where and limit.")
    by, stats = request.get("by") or [], request.get("stats") or []
    if not isinstance(by, list) or not isinstance(stats, list):
        raise RequestError(400, "by and stats must be lists.")

    selected = [_comparable(available, name) for name in by]
    fields = [pa.field(name, _ARROW.get(available[name], pa.string())) for name in by]
    selected.append(sql.SQL("count(*)"))
    fields.append(pa.field("rows", pa.int64()))
    for item in stats:
        if not isinstance(item, list) or len(item) != 2 or not isinstance(item[1], str) or item[1] not in TOTALS:
            raise RequestError(400, f"Each total is a column and one of {', '.join(TOTALS)}.")
        name, total = item
        value, (function, kinds) = _comparable(available, name), TOTALS[total]
        kind = available[name]
        if kinds is not None and kind not in kinds:
            raise RequestError(400, f"{total} doesn't work on {name!r}, which has the type {kind}.")
        if total == "sum" and kind == "float4":
            value = sql.SQL("{}::float8").format(value)  # or PostgreSQL rounds the sum to about six digits
        if total == "sum" and kind == "int8":
            function += "::int8"  # exact, or an error if it doesn't fit
        selected.append(sql.SQL(function).format(value))
        result = {"count": pa.int64(), "mean": pa.float64(), "std": pa.float64()}
        fields.append(pa.field(f"{name}_{total}", result.get(total) or _ARROW.get(kind, pa.string())))
    names = [field.name for field in fields]
    if twice := next((name for name in names if names.count(name) > 1), None):
        raise RequestError(400, f"The result would have two columns called {twice!r}.")

    statement = sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(selected), _name(schema, table))
    conditions, values = _conditions(available, request)
    statement += conditions
    if by:
        places = [str(place) for place in range(1, len(by) + 1)]
        statement += sql.SQL(" GROUP BY " + ", ".join(places))
        statement += sql.SQL(" ORDER BY " + ", ".join(f"{place} NULLS FIRST" for place in places))
    limit, more = _limit(request)
    return statement + limit, values + more, pa.schema(fields)


def _only(request, allowed, message):
    if not isinstance(request, dict) or set(request) - allowed:
        raise RequestError(400, message)


def _name(*parts):
    """A quoted name. psycopg reads % as the start of a parameter, so it has to be doubled."""
    return sql.SQL(sql.Identifier(*parts).as_string().replace("%", "%%"))


def _column(available, name):
    if not isinstance(name, str) or name not in available:
        raise RequestError(400, f"No column {name!r} in this table.")
    return _name(name)


def _value(available, name):
    column = _column(available, name)
    return column if available[name] in _ARROW else sql.SQL("{}::text").format(column)


def _comparable(available, name):
    """A column the way Python and SAS see it: NaN is missing, and text sorts by its characters' codes."""
    value = _value(available, name)
    if available[name] in ("float4", "float8", "numeric"):
        return sql.SQL("NULLIF({}, 'NaN')").format(value)
    return value if available[name] in _ARROW else sql.SQL('{} COLLATE "C"').format(value)


def _conditions(available, request):
    conditions, values = [], []
    for condition in request.get("where") or []:
        if not isinstance(condition, list) or len(condition) != 3:
            raise RequestError(400, "Each filter is a column, an operator and a value.")
        name, operator, value = condition
        column = _column(available, name)
        if operator == "in" and isinstance(value, list):
            conditions.append(sql.SQL("{} = ANY(%s)").format(column))
        elif operator in ("=", "!=") and value is None:
            conditions.append(sql.SQL("{} IS {}NULL").format(column, sql.SQL("" if operator == "=" else "NOT ")))
            continue
        elif operator in OPERATORS and isinstance(value, (str, int, float, bool)):
            conditions.append(sql.SQL("{} {} %s").format(column, sql.SQL(OPERATORS[operator])))
        else:
            raise RequestError(400, f"Filters can use {', '.join([*OPERATORS, 'in'])} with simple values.")
        values.append(value)
    if not conditions:
        return sql.SQL(""), []
    return sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions), values


def _limit(request):
    limit = request.get("limit")
    if limit is None:
        return sql.SQL(""), []
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise RequestError(400, "limit must be a whole number.")
    return sql.SQL(" LIMIT %s"), [limit]
