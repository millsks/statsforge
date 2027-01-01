# Work with tables that are larger than memory

A session has a fixed amount of memory, 4 GB unless your team has more. SAS works through tables on disk, so a program that always worked there can be too large for an ordinary read here. These tools work from disk too.

## When an ordinary read is too large

`read()` warns you before it runs out of memory:

```
LargeData: Reading trades needs about 6.1 GB of memory, and this session has 3.2 GB left. If that runs out, you lose
everything in this notebook. Read fewer columns, or use .on_disk() to work with it from disk.
```

Try these in order:

1. **Read fewer columns,** such as `read(columns=["region", "amount"])`. For a database table, also filter with `where=`.
2. **Let the database add it up** with [`totals`](database.md#totals). Only the result travels.
3. **Work from disk,** as shown below.

## Work from disk

`on_disk()` reads a table in parts and keeps it in files on the session's own disk:

```python
from statsforge_sas import lib

trades = lib("warehouse")["trades"].on_disk()
trades
```

```
trades: 24,000,000 rows and 8 columns on disk, 612 MB
```

It works for SAS files, database tables and object storage. Database tables also take `columns`, `where` and `limit`. You can look at it with `trades.head()`, take one column with `trades["amount"]`, and read what fits with `trades.read(columns=[...])`.

### Sort, join and summarize

```python
from statsforge_sas import datastep as ds
from statsforge_sas import large

customers = lib("warehouse")["customers"].on_disk()

# PROC SORT, with SAS's order: missing values first
ordered = ds.sort(trades, by=["region", "amount"], descending=["amount"])

# A join, and a summary of it
both = large.sql(
    "SELECT t.*, c.segment FROM t LEFT JOIN c USING (customer)",
    t=trades,
    c=customers,
)
summary = both.sql("SELECT segment, count(*) AS n, sum(amount) AS total FROM data GROUP BY segment")
summary.read()
```

Each result is a table on disk too. [DuckDB](https://duckdb.org) does the work. It uses the memory that the session has left, and continues on disk when that gets short.

- **The names in the query** are the ones you give, like `t` and `c` here. With `table.sql(...)`, the table is called `data`.
- **SQL isn't SAS.** In SQL, missing values sort last unless you write `NULLS FIRST`, and `amount < 100` leaves out missing amounts. [Convert SAS programs](convert-sas-programs.md) lists such differences.
- **`MERGE` is a `FULL JOIN`,** and with `if in_trades;` it is the `LEFT JOIN` above. The rows are the same unless more than one table repeats the same key. `ds.merge` follows SAS there too, but works only in memory.

### Procedures

These take a table on disk the way they take any other:

```python
from statsforge_sas import procedures as proc

proc.means(trades, var=["amount", "balance"], class_="region")
proc.reg(trades, y="risk", x=["amount", "balance"])
```

| Procedure | What is in memory |
| --- | --- |
| `reg` | A small part of the rows at a time. There are no charts, and no output with a prediction for each row. |
| `means`, `freq`, `univariate` | The columns to group by, and one other column at a time |
| `logistic` | All rows of the columns in the model |

The results are the same as in memory.

### Everything else

```python
for piece in trades.pieces():  # ordinary pandas tables, one after the other
    ...

trades.duckdb()  # a DuckDB relation
trades.polars()  # a lazy Polars table, for collect(engine="streaming")
trades.batches()  # Arrow batches

made = large.save(piece[piece["amount"] > 100] for piece in trades.pieces())
lib("warehouse")["large_trades"].save(made)
```

`large.save` keeps pandas tables, pieces, DuckDB relations and lazy Polars tables on disk. A library can save a table on disk like any other.

## Good to know

- **SAS files show stored values,** not labels from a format, because the labels could differ from one part to the next. Show them with `formats=` in a procedure. Dates are dates, as with `read()`.
- **The files go away** when you delete the variable or the notebook ends. Save what you want to keep to a library or a folder.
- **The disk has a limit too.** If a table doesn't fit, you get a message, and nothing else is lost.
- **Your own DuckDB or Polars code** can use the disk as well. `large.connect()` is a DuckDB connection with limits that fit the session. A plain `duckdb.connect()` writes to your home folder, which is slower and smaller.
- **A big read from a database** passes through the data gateway, which sends at most 2 GB at once, after compression. An administrator can raise `data.max_transfer_mb`.

How long it took in a test, with 12 million rows, 2 processors and 700 MB of memory left:

| | Time |
| --- | --- |
| Sort by two columns | 12 s |
| Join with a million customers | 8 s |
| Summarize the result | 0.2 s |
| Regression on two columns | 7 s |

The whole table would have needed 1.6 GB.

## For administrators

On Kubernetes, each session gets a folder on its node's disk, `/scratch`, that is deleted with the session:

```toml
[kubernetes]
scratch_size = "20Gi"  # the usual
```

**Kubernetes stops a session that uses more than this.** Statsforge stops at 90% of it, but other programs of that person may not. The nodes need enough disk for all sessions that do this at the same time. Nothing reserves it, so watch the nodes' disk space, and set it lower if it is scarce.
