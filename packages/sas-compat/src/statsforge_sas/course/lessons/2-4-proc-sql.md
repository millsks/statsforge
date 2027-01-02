# PROC SQL, almost unchanged

**About 20 minutes.** You'll run SQL on your tables, and learn the few places where SAS's SQL and everybody else's disagree.

```python
import duckdb
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
payments = lib("course")["payments"].read().replace("", np.nan)
```

If the first line fails, your session's pack doesn't have DuckDB. The data science pack does.

## Run SQL

```sas
proc sql;
  select segment, count(*) as n, avg(balance) as average
  from accounts
  group by segment
  order by segment;
quit;
```

```python
duckdb.sql("""
    select SEGMENT, count(*) as N, avg(BALANCE) as AVERAGE
    from accounts
    group by SEGMENT
    order by SEGMENT
""").df()
```

- **Three quotes** hold text over several lines.
- **DuckDB finds your tables by their Python names.** `accounts` in the SQL is the table that you read above.
- **`.df()`** turns the result into a table like any other.
- Inside SQL, upper and lower case don't matter for names. They still do in text, such as `'EAST'`.

## Join

```sas
create table totals as
select a.region, sum(p.amount) as total
from payments as p
     inner join accounts as a
     on p.acct_id = a.acct_id
group by a.region;
```

```python
totals = duckdb.sql("""
    select a.REGION, sum(p.AMOUNT) as TOTAL
    from payments as p
         inner join accounts as a
         on p.ACCT_ID = a.ACCT_ID
    group by a.REGION
""").df()
totals
```

There is no `create table`. The name before `=` does that.

## What to change

| PROC SQL | Here | Why |
| --- | --- | --- |
| `where score < 600` | `where SCORE < 600 or SCORE is null` | SAS counts a missing score as smaller. SQL leaves it out. |
| `where score = .` | `where SCORE is null` | |
| `calculated total` | `TOTAL` | A new column can be used by its name |
| `order by score` | `order by SCORE nulls first` | SAS puts missing values first |
| `'01FEB2026'd` | `date '2026-02-01'` | |
| `format=dollar12.2` | Leave it out | Format when you show the table |

The first row is the one that changes results without an error.

## Your turn

**Exercise 8.1** For each segment, count the payments and add up their amounts. Use SQL, and call the columns `SEGMENT`, `N` and `TOTAL`. Count only payments that have an account.

```python exercise 8.1
# Put your SQL between the quotes of duckdb.sql(""" """).df()
answer = ...
```

```hint 8.1
Start from the join above. Select a.SEGMENT, count(*) as N and sum(p.AMOUNT) as TOTAL, and group by a.SEGMENT.
```

```python solution 8.1
import duckdb
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
payments = lib("course")["payments"].read()
answer = duckdb.sql("""
    select a.SEGMENT, count(*) as N, sum(p.AMOUNT) as TOTAL
    from payments as p
         inner join accounts as a
         on p.ACCT_ID = a.ACCT_ID
    group by a.SEGMENT
""").df()
```

```python wrong 8.1: N is too small. count(p.AMOUNT) leaves out payments without an amount. Use count(*).
import duckdb
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
payments = lib("course")["payments"].read()
answer = duckdb.sql("""
    select a.SEGMENT, count(p.AMOUNT) as N, sum(p.AMOUNT) as TOTAL
    from payments as p
         inner join accounts as a
         on p.ACCT_ID = a.ACCT_ID
    group by a.SEGMENT
""").df()
```

**Exercise 8.2** Convert this, so that it gives the rows that SAS would give:

```sas
select acct_id, score from accounts where score < 560;
```

```python exercise 8.2
# Put your SQL between the quotes of duckdb.sql(""" """).df()
answer = ...
```

```hint 8.2
Look at the first row of the table above.
```

```python solution 8.2
import duckdb
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = duckdb.sql("select ACCT_ID, SCORE from accounts where SCORE < 560 or SCORE is null").df()
```

```python wrong 8.2: SAS would also give the accounts without a score. Add "or SCORE is null".
import duckdb
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = duckdb.sql("select ACCT_ID, SCORE from accounts where SCORE < 560").df()
```

**Exercise 8.3** Which accounts have 9 payments or more? Make a table with `ACCT_ID` and `N`. `having` works as in SAS.

```python exercise 8.3
# Put your SQL between the quotes of duckdb.sql(""" """).df()
answer = ...
```

```hint 8.3
Group payments by ACCT_ID, and put the condition on count(*) after the word having.
```

```python solution 8.3
import duckdb
from statsforge_sas import lib

payments = lib("course")["payments"].read()
answer = duckdb.sql("select ACCT_ID, count(*) as N from payments group by ACCT_ID having count(*) >= 9").df()
```

```python wrong 8.3: You left out the accounts with exactly 9. Use >= and not >.
import duckdb
from statsforge_sas import lib

payments = lib("course")["payments"].read()
answer = duckdb.sql("select ACCT_ID, count(*) as N from payments group by ACCT_ID having count(*) > 9").df()
```

## Go deeper (optional)

**Missing never equals missing in SQL.** PROC SQL joins a missing key to another missing key. Other SQL doesn't. `merge` in Python does, as SAS does. So the same join can give different rows in DuckDB and in pandas. If you want SAS's way in SQL, write `on a.CODE is not distinct from b.CODE`.

**Totals beside each row.** SAS lets you select a column and a total together, and says in the log that it remerged them. Other SQL refuses. Say what you mean with `over`:

```python
duckdb.sql("""
    select ACCT_ID, SEGMENT, BALANCE, sum(BALANCE) over (partition by SEGMENT) as SEGMENT_TOTAL
    from accounts
    order by ACCT_ID
    limit 5
""").df()
```

**Large tables in a database** don't have to come to your session. `lib("warehouse")["alerts"].totals(by="region", stats={"amount": "sum"})` adds up in the database and sends only the totals.

**SQL or pandas?** Use whichever you read more easily. Joins with several tables are often clearer in SQL, and step-by-step changes in pandas. You can mix them in one notebook.

**Next:** summaries, with MEANS and FREQ.
