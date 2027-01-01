"""The database work. Names are checked and quoted, and there is no raw SQL. Values are parameters, or are quoted by
the PostgreSQL library for a large read.

Two roles serve everyone. Reads always use the read role, and only an approved save uses the
read/write role. Both can reach every team's schema, so SQL written by a user must never run
here: PostgreSQL offers too many ways to step outside a schema from inside a query.
"""

import logging
import re
from contextlib import contextmanager, suppress
from itertools import batched

import psycopg
import pyarrow as pa
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.types.numeric import FloatLoader
from psycopg_pool import ConnectionPool, PoolTimeout

from .access import Caller
from .fingerprints import Rows
from .history import Fingerprint
from .large_reads import BUSY, LargeReads
from .rules import TEXT, RequestError, View, quoted, view

log = logging.getLogger("statsforge.gateway")
BATCH = 20_000
FEW = 10_000  # rows. For more, a connection of its own is worth it.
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
    def __init__(self, read_url, write_url=None, max_connections: int = 10, statement_seconds: int = 300, rules=()):
        """Each address is text, or a function that returns it with the latest password for a new connection."""
        self._statement_ms = statement_seconds * 1000
        self._rules = tuple(rules)

        def in_utf8(url):
            """Arrow's texts are always UTF-8. PostgreSQL translates them if a database keeps them in another way."""
            return lambda: make_conninfo(url() if callable(url) else url, client_encoding="UTF8")

        read_url, write_url = in_utf8(read_url), write_url and in_utf8(write_url)

        def pool(url):
            check = ConnectionPool.check_connection
            return ConnectionPool(url, min_size=0, max_size=max_connections, timeout=30, open=True, check=check)

        self._readers = pool(read_url)
        self._large = LargeReads(read_url, max_connections)
        self._writers = pool(write_url) if write_url else None

    def close(self):
        self._readers.close()
        self._large.close()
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
                connection.execute(*self._settings(caller))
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
        except PoolTimeout:
            raise RequestError(503, BUSY) from None
        except psycopg.Error as error:
            raise RequestError(503, f"The database couldn't do that ({type(error).__name__}).") from error

    def _settings(self, caller) -> tuple[str, list]:
        """For one transaction. The database sees one role, so this is how its own logs show who was behind it."""
        label = re.sub(r"[^ -~]", "?", f"statsforge {caller.team} {caller.username}")[:63]
        return (
            "SELECT set_config('application_name', %s, true), set_config('statement_timeout', %s, true), "
            "set_config('search_path', 'pg_catalog', true)",
            [label, str(self._statement_ms)],
        )

    def use_rules(self, rules):
        self._rules = tuple(rules)

    def check_rules(self):
        """Log rules that protect nothing, or that would refuse everyone, so a typing mistake doesn't go unseen."""
        for rule in self._rules:
            # Someone the rule limits, with every claim that shows rows.
            someone = Caller("statsforge", "", False, frozenset(rule.rows) - frozenset(rule.unless))
            with self._transaction(someone, write=False) as connection:
                tables = self._tables(connection, rule.schema)
            names = [""] if rule.everywhere else rule.tables
            for name in names:
                covered = [table for table in tables if rule.everywhere or table.lower() == name.lower()]
                if not covered:
                    log.error("Data rule %r covers no table called %r in %s", rule.name, name, rule.schema)
                used = False
                for table in covered:
                    try:
                        with self._transaction(someone, write=False) as connection:
                            seen = view(
                                [rule], someone, rule.schema, table, self._columns(connection, rule.schema, table)
                            )
                            connection.execute(sql.SQL("SELECT 1 FROM {} LIMIT 0").format(seen.source), seen.values)
                        used = used or bool(seen.rules)
                    except RequestError as error:
                        used = True
                        log.error("Data rule %r doesn't work on %s.%s: %s", rule.name, rule.schema, table, error)
                if covered and not used:
                    log.error("Data rule %r matches no column in %s", rule.name, rule.schema)

    def sizes(self, schemas: list[str]) -> dict[str, int]:
        """How much room the tables of each schema take, with their indexes. An empty schema isn't in the answer."""
        with self._transaction(Caller("statsforge", "", False), write=False) as connection:
            rows = connection.execute(
                "SELECT n.nspname, sum(pg_total_relation_size(c.oid))::bigint FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'm') "
                "GROUP BY 1",
                [schemas],
            )
            return dict(rows.fetchall())

    def tables(self, caller, schema: str) -> list[str]:
        with self._transaction(caller, write=False) as connection:
            return self._tables(connection, schema)

    def _tables(self, connection, schema):
        # The parts of a partitioned table are left out. A rule for the whole table wouldn't cover them.
        rows = connection.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
            "AND NOT c.relispartition ORDER BY 1",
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

    def catalog(self, caller, schema: str) -> tuple[list[dict], bool]:
        """Every table with the columns that this person may see, and whether that is all of them."""
        with self._transaction(caller, write=False) as connection:
            rows = connection.execute(
                "SELECT c.relname, obj_description(c.oid, 'pg_class'), a.attname, t.typname, "
                "col_description(a.attrelid, a.attnum) FROM pg_attribute a "
                "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN pg_type t ON t.oid = a.atttypid WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
                "AND NOT c.relispartition AND a.attnum > 0 AND NOT a.attisdropped ORDER BY c.relname, a.attnum",
                [schema],
            ).fetchall()
        tables = {}
        for table, label, *column in rows:
            tables.setdefault((table, label), []).append(tuple(column))
        found = []
        for (table, label), columns in tables.items():
            with suppress(RequestError):  # they can't use any of it
                seen = view(self._rules, caller, schema, table, columns)
                found.append({"table": table, "label": label, "columns": seen.columns, "limits": seen.limits})
        return found, True

    def _view(self, connection, caller, schema, table) -> View:
        return view(self._rules, caller, schema, table, self._columns(connection, schema, table))

    def describe(self, caller, schema: str, table: str) -> View:
        with self._transaction(caller, write=False) as connection:
            return self._view(connection, caller, schema, self._resolve(connection, schema, table))

    def read(self, caller, schema: str, table: str, request: dict, sink, max_bytes: int) -> tuple[int, View, str]:
        """Write the rows to ``sink`` as an Arrow stream. Returns how many, what they came from and a fingerprint."""
        with self._transaction(caller, write=False) as connection:
            seen = self._view(connection, caller, schema, self._resolve(connection, schema, table))
            totals = isinstance(request, dict) and bool({"by", "stats"} & set(request))
            build = _build_totals if totals else _build_select
            statement, values, fields = build(seen, request)
            limit = request.get("limit")
            if totals or (limit is not None and limit <= FEW):
                return self._read_few(connection, statement, values, fields, totals, sink, max_bytes, seen)
            # The names are checked and the columns listed, so nothing else can come from a table that changes now.
            write = psycopg.ClientCursor(connection).mogrify
            prepared = write(*self._settings(caller)), write(statement, values)
        with self._large.rows(prepared[:1], prepared[1], fields) as batches:
            return self._send(batches, fields, sink, max_bytes, seen)

    def _read_few(self, connection, statement, values, fields, totals, sink, max_bytes, seen):
        """Without a second connection, which is faster for what people look at."""
        # PostgreSQL uses only one processor for a server-side cursor, which is too slow for totals.
        with connection.cursor(name=None if totals else "rows") as cursor:
            found = cursor.stream(statement, values) if totals else cursor.execute(statement, values)
            batches = (
                pa.record_batch(
                    [
                        pa.array(column, type=field.type)
                        for column, field in zip(zip(*rows, strict=True), fields, strict=True)
                    ],
                    schema=fields,
                )
                for rows in batched(found, BATCH, strict=False)
            )
            return self._send(batches, fields, sink, max_bytes, seen)

    @staticmethod
    def _send(batches, fields, sink, max_bytes, seen) -> tuple[int, View, str]:
        total, fingerprint = 0, Rows()
        with pa.ipc.new_stream(sink, fields, options=pa.ipc.IpcWriteOptions(compression="zstd")) as writer:
            for batch in batches:
                writer.write_batch(batch)
                total += batch.num_rows
                fingerprint.add(batch)
                if sink.tell() > max_bytes:
                    raise RequestError(413, "That result is too large. Choose fewer columns or add a filter.")
        return total, seen, str(fingerprint)

    def write(self, caller, schema: str, table: str, mode: str, source) -> tuple[int, str]:
        """Save an Arrow stream. It succeeds as a whole or changes nothing. Returns how many rows, and a fingerprint."""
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
            # Someone who sees part of a table could replace it with only that part. Errors from adding rows would
            # also say something about the hidden ones.
            if mode != "create" and any(self._view(connection, caller, schema, name).rules for name in existing):
                raise RequestError(403, "You can see only part of this table, so you can't change it. Use a new name.")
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

            total, fingerprint = 0, Fingerprint()
            columns = sql.SQL(", ").join(map(sql.Identifier, names))
            copy_in = sql.SQL("COPY {} ({}) FROM STDIN").format(sql.Identifier(schema, table), columns)
            with connection.cursor() as cursor, cursor.copy(copy_in) as copy:
                for batch in reader:
                    rows = list(zip(*(column.to_pylist() for column in batch.columns), strict=True))
                    for row in rows:
                        copy.write_row(row)
                    fingerprint.add(rows)
                    total += batch.num_rows
            return total, str(fingerprint)


def _build_select(seen: View, request):
    _only(request, {"columns", "where", "limit"}, "A read takes columns, where and limit.")
    available = seen.types
    names = request.get("columns") or list(available)
    if not isinstance(names, list) or not names:
        raise RequestError(400, "columns must be a list of names.")
    selected = [_number(available, name) for name in names]
    statement = sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(selected), seen.source)
    conditions, values = _conditions(available, request)
    limit, more = _limit(request)
    fields = pa.schema([pa.field(name, _ARROW.get(available[name], pa.string())) for name in names])
    return statement + conditions + limit, seen.values + values + more, fields


def _build_totals(seen: View, request):
    """One row for each group. ``by`` lists columns, and ``stats`` lists pairs of a column and a total."""
    _only(request, {"by", "stats", "where", "limit"}, "Totals take by, stats, where and limit.")
    available = seen.types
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

    statement = sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(selected), seen.source)
    conditions, values = _conditions(available, request)
    statement += conditions
    if by:
        places = [str(place) for place in range(1, len(by) + 1)]
        statement += sql.SQL(" GROUP BY " + ", ".join(places))
        statement += sql.SQL(" ORDER BY " + ", ".join(f"{place} NULLS FIRST" for place in places))
    limit, more = _limit(request)
    return statement + limit, seen.values + values + more, pa.schema(fields)


def _only(request, allowed, message):
    if not isinstance(request, dict) or set(request) - allowed:
        raise RequestError(400, message)


def _column(available, name):
    if not isinstance(name, str) or name not in available:
        raise RequestError(400, f"No column {name!r} in this table.")
    return quoted(name)


def _value(available, name):
    column = _column(available, name)
    return column if available[name] in _ARROW else sql.SQL("{}::text").format(column)


def _number(available, name):
    """Each kind of number the way Python gets it. A float4 such as 0.1 stays 0.1, and isn't 0.10000000149."""
    cast = {"numeric": "{}::float8", "float4": "{}::text::float8"}.get(available.get(name), "{}")
    return sql.SQL(cast).format(_value(available, name))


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
