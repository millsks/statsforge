# Choose rows and columns

**About 20 minutes.** You'll do what WHERE, KEEP, DROP and RENAME do, and meet the first difference that can change a result without an error.

```python
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
```

## WHERE

```sas
data large;
  set accounts;
  where balance > 20000;
run;
```

```python
large = accounts[accounts["BALANCE"] > 20000]
len(large)
```

Read it from the inside. `accounts["BALANCE"] > 20000` asks every row, and gives a column of True and False:

```python
accounts["BALANCE"] > 20000
```

Put in square brackets after `accounts`, it keeps the rows that are True.

## Several conditions

Python uses signs here, and **each condition needs its own parentheses**:

| SAS | Python |
| --- | --- |
| `and` | `&` |
| `or` | `|` |
| `not` | `~` |
| `=` | `==` |
| `ne` or `^=` | `!=` |

```sas
where region = 'EAST' and balance > 1000;
```

```python
accounts[(accounts["REGION"] == "EAST") & (accounts["BALANCE"] > 1000)]
```

One `=` gives something a name. Two of them compare.

These have a shorter way too:

| SAS | Python |
| --- | --- |
| `segment in ('PERSONAL', 'STUDENT')` | `accounts["SEGMENT"].isin(["PERSONAL", "STUDENT"])` |
| `balance between 100 and 500` | `accounts["BALANCE"].between(100, 500)` |
| `region contains 'ST'` | `accounts["REGION"].str.contains("ST", na=False)` |
| `missing(score)` | `accounts["SCORE"].isna()` |

## KEEP, DROP and RENAME

```sas
data short;
  set accounts(keep=acct_id balance rename=(balance=amount));
run;
```

```python
short = accounts[["ACCT_ID", "BALANCE"]].rename(columns={"BALANCE": "AMOUNT"})
short.head()
```

The two pairs of brackets aren't a mistake. The outer pair chooses, and the inner pair is a list of names. With one name and one pair, you get a single column and not a table.

To leave columns out, use `drop`:

```python
accounts.drop(columns=["OPENED", "SCORE"]).head()
```

**None of this changes `accounts`.** Each step gives a new table, as a DATA step does. Give it a name to keep it.

## Your turn

**Exercise 3.1** Keep the accounts in `WEST` with a balance above 2000, and only the columns `ACCT_ID` and `BALANCE`.

```python exercise 3.1
answer = ...
```

```hint 3.1
Do it in two steps if you like. First choose the rows with two conditions in parentheses and & between them. Then choose the columns with a list.
```

```python solution 3.1
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
west = accounts[(accounts["REGION"] == "WEST") & (accounts["BALANCE"] > 2000)]
answer = west[["ACCT_ID", "BALANCE"]]
```

```python wrong 3.1: You have every account in WEST. Add the condition for the balance.
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = accounts[accounts["REGION"] == "WEST"][["ACCT_ID", "BALANCE"]]
```

```python wrong 3.1: That keeps rows that meet either condition. Use & for both.
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = accounts[(accounts["REGION"] == "WEST") | (accounts["BALANCE"] > 2000)][["ACCT_ID", "BALANCE"]]
```

**Exercise 3.2** Keep the `PERSONAL` and `STUDENT` accounts, without the column `OPENED`. Call `BALANCE` `AMOUNT`.

```python exercise 3.2
answer = ...
```

```hint 3.2
isin() chooses the rows. drop() and rename() can follow each other, each with a dot in front.
```

```python solution 3.2
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
chosen = accounts[accounts["SEGMENT"].isin(["PERSONAL", "STUDENT"])]
answer = chosen.drop(columns="OPENED").rename(columns={"BALANCE": "AMOUNT"})
```

**Exercise 3.3** This one is a trap. In SAS, `where score < 600` also keeps rows with a missing score, because SAS counts a missing value as smaller than any number. Python leaves them out. Keep the same rows that SAS would.

```python exercise 3.3
answer = ...
```

```hint 3.3
Use two conditions with | between them: the score is below 600, or the score is missing.
```

```python solution 3.3
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
answer = accounts[(accounts["SCORE"] < 600) | accounts["SCORE"].isna()]
```

```python wrong 3.3: You have the scores below 600, but SAS would also keep the missing ones. Add them with | and isna().
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
answer = accounts[accounts["SCORE"] < 600]
```

## Go deeper (optional)

**Missing values and comparisons.** In Python, a missing value is never equal to, above or below anything. `!=` is the exception, and is always True for it:

```python
print((accounts["REGION"] == "EAST").sum(), "in EAST")
print((accounts["REGION"] != "EAST").sum(), "not in EAST, and that counts the missing ones")
```

`where region ne 'EAST'` in SAS keeps the missing ones too, so this one agrees. Comparisons with `<` and `<=` are the ones to watch. To have SAS's rule every time, Statsforge has a helper:

```python
from statsforge_sas import datastep as ds

len(accounts[ds.holds(accounts["SCORE"], "<", 600)])
```

**If you write `and` where `&` belongs,** Python says `The truth value of a Series is ambiguous`. It means that you asked one yes-or-no question about a whole column.

**Spaces at the end count.** SAS ignores them when it compares text, so `'EAST '` equals `'EAST'`. Python doesn't. Statsforge removes them when it reads a SAS file. For text from elsewhere, use `.str.strip()`.

**Next:** what to do when something goes wrong.
