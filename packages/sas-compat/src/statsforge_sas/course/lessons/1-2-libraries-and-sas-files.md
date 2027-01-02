# Libraries and SAS files

**About 15 minutes.** You'll find out which tables you have, read only what you need, and use the labels that SAS stored.

## LIBNAME

In SAS, each program says where its libraries are:

```sas
libname course "/data/course";

proc datasets library=course;
quit;
```

In Statsforge, an administrator has set up your team's libraries. You only need their names:

```python
from statsforge_sas import lib, libraries

libraries()
```

`course` is for these lessons, and only you see it. The others belong to your team. To list the tables in one:

```python
list(lib("course"))
```

## Look before you read

You can ask about a table without reading all of it:

```python
table = lib("course")["accounts"]
table.head(3)
```

```python
table.labels
```

`labels` is a **dictionary**. It links names to values, a bit like a format. Ask for one by its name:

```python
table.labels["SCORE"]
```

## Read only some columns

SAS has `keep=` for this:

```sas
data balances;
  set course.accounts(keep=acct_id segment balance);
run;
```

```python
balances = lib("course")["accounts"].read(columns=["ACCT_ID", "SEGMENT", "BALANCE"])
balances.head()
```

The square brackets inside make a **list**: several things in order, with commas between them. You'll use lists wherever SAS takes names with spaces between them.

For a large table, this is faster and uses less memory.

## Save a table

Your own results aren't SAS files. Save them as Parquet, which keeps the types of the columns and is small and fast:

```python
balances.to_parquet("balances.parquet")
```

The file is now beside this notebook. To share a table with your team, save it in your team's database, for example with `lib("warehouse")["balances"] = balances`. Your administrator can tell you its name.

Statsforge never changes the original SAS files.

## Your turn

**Exercise 2.1** Make a list of the tables in the library `course`.

```python exercise 2.1
answer = ...
```

```hint 2.1
list(...) around the library does it. You ran it above.
```

```python solution 2.1
from statsforge_sas import lib

answer = list(lib("course"))
```

```python wrong 2.1: Those are the libraries. This asks for the tables in one of them.
from statsforge_sas import libraries

answer = libraries()
```

**Exercise 2.2** Read only the account number and the amount from `payments`.

```python exercise 2.2
answer = ...
```

```hint 2.2
The names of the columns are ACCT_ID and AMOUNT. Put them in a list, and give it to read() as columns.
```

```python solution 2.2
from statsforge_sas import lib

answer = lib("course")["payments"].read(columns=["ACCT_ID", "AMOUNT"])
```

```python wrong 2.2: PAY_ID is the payment's number. The account number is ACCT_ID.
from statsforge_sas import lib

answer = lib("course")["payments"].read(columns=["PAY_ID", "AMOUNT"])
```

**Exercise 2.3** What does the column `TYPE` in `payments` mean? Get its label.

```python exercise 2.3
answer = ...
```

```hint 2.3
lib("course")["payments"] has labels too. Ask for the one called TYPE.
```

```python solution 2.3
from statsforge_sas import lib

answer = lib("course")["payments"].labels["TYPE"]
```

## Go deeper (optional)

**Blank text isn't missing yet.** In SAS, blank text is a missing value. When a SAS file is read, it arrives as empty text, which Python counts as a value:

```python
accounts = table.read()
accounts["REGION"].isna().sum()
```

That says no region is missing, but some are blank. Change them right after reading:

```python
import numpy as np

accounts = accounts.replace("", np.nan)
accounts["REGION"].isna().sum()
```

`np.nan` is Python's missing value, like `.` in SAS. Make this a habit for SAS files. The next lessons do it each time.

**Dates are dates.** SAS stores a date as the number of days since 1960 and needs a format to show it. Here, a column with a date format arrives as real dates.

**Formats come along.** If a library has a format catalog, or your team saved a format, `read()` shows the words, such as `Eastern` for `E`. Use `read(labels=False)` for the stored codes.

**A large SAS file is slow every time,** because of how SAS stores it. `table.convert()` keeps a fast copy for your whole team, and updates it when the SAS file changes.

**Next:** choose rows and columns.
