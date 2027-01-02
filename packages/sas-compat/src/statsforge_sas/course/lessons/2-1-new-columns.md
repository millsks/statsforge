# New columns, IF/THEN and missing values

**About 20 minutes.** You'll calculate columns, choose values with conditions, and keep missing values from slipping into the wrong group.

```python
import numpy as np
from statsforge_sas import datastep as ds
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
payments = lib("course")["payments"].read().replace("", np.nan)
```

## Calculate a column

```sas
data fees;
  set payments;
  fee = amount * 0.01;
run;
```

```python
fees = payments.assign(FEE=payments["AMOUNT"] * 0.01)
fees.head()
```

`payments["AMOUNT"] * 0.01` works on the whole column at once. There's no loop over the rows, as a DATA step has. `assign` gives a new table with the column added, and leaves `payments` alone.

You'll also see this shorter way. It changes the table itself, like a DATA step with the same name in DATA and SET:

```python
changed = payments.copy()
changed["FEE"] = changed["AMOUNT"] * 0.01
```

## IF and ELSE

With two outcomes, use `np.where`. It takes the condition, then the value if it's true, then the value if it isn't:

```sas
if type = 'W' then direction = 'Out';
else direction = 'In';
```

```python
direction = np.where(payments["TYPE"] == "W", "Out", "In")
payments.assign(DIRECTION=direction).head()
```

## IF, ELSE IF and ELSE

With more outcomes, use `np.select`. It takes a list of conditions and a list of values. The first condition that's true decides, as in SAS:

```sas
if missing(balance) then size = 'Unknown';
else if balance < 1000 then size = 'Small';
else if balance < 10000 then size = 'Medium';
else size = 'Large';
```

```python
balance = accounts["BALANCE"]
size = np.select(
    [balance.isna(), balance < 1000, balance < 10000],
    ["Unknown", "Small", "Medium"],
    default="Large",
)
accounts.assign(SIZE=size)[["ACCT_ID", "BALANCE", "SIZE"]].head()
```

**Test for missing values first, every time.** Without that line, SAS would call a missing balance `Small`, because it's smaller than any number. Python would call it `Large`, because no comparison is true and the default is left. Both are wrong, and neither tells you.

## Your turn

**Exercise 5.1** Add a column `FEE` to `payments` that is 2% of the amount. Keep all other columns.

```python exercise 5.1
answer = ...
```

```hint 5.1
assign takes the new column's name without quotes, then = and the calculation.
```

```python solution 5.1
import numpy as np
from statsforge_sas import lib

payments = lib("course")["payments"].read().replace("", np.nan)
answer = payments.assign(FEE=payments["AMOUNT"] * 0.02)
```

```python wrong 5.1: That's 20%. Two percent is 0.02.
import numpy as np
from statsforge_sas import lib

payments = lib("course")["payments"].read().replace("", np.nan)
answer = payments.assign(FEE=payments["AMOUNT"] * 0.2)
```

**Exercise 5.2** Give each account a `BAND`: `Unknown` without a score, `Low` below 600, `Medium` below 700, and `High` otherwise. Keep the columns `ACCT_ID`, `SCORE` and `BAND`.

```python exercise 5.2
answer = ...
```

```hint 5.2
Copy the cell with np.select above. Change the column, the limits and the words, and then choose three columns.
```

```python solution 5.2
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
score = accounts["SCORE"]
band = np.select([score.isna(), score < 600, score < 700], ["Unknown", "Low", "Medium"], default="High")
answer = accounts.assign(BAND=band)[["ACCT_ID", "SCORE", "BAND"]]
```

```python wrong 5.2: Accounts without a score are High in your table. Test for a missing score first.
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
score = accounts["SCORE"]
band = np.select([score < 600, score < 700], ["Low", "Medium"], default="High")
answer = accounts.assign(BAND=band)[["ACCT_ID", "SCORE", "BAND"]]
```

```python wrong 5.2: Accounts without a score are Low in your table, as SAS would have it without a test for missing. Give them Unknown.
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
score = accounts["SCORE"]
band = np.select([score.isna() | (score < 600), score < 700], ["Low", "Medium"], default="High")
answer = accounts.assign(BAND=band)[["ACCT_ID", "SCORE", "BAND"]]
```

**Exercise 5.3** Make a table with `PAY_ID` and `NET`. `NET` is the amount for a deposit, and the amount with a minus sign for a withdrawal. Where the amount is missing, `NET` is 0. In SAS, that's `net = sum(0, ifn(type = 'W', -amount, amount));`.

```python exercise 5.3
answer = ...
```

```hint 5.3
np.where chooses between -amount and amount. Put the result in a column, and then use .fillna(0) on that column.
```

```python solution 5.3
import numpy as np
from statsforge_sas import lib

payments = lib("course")["payments"].read()
signed = payments.assign(NET=np.where(payments["TYPE"] == "W", -payments["AMOUNT"], payments["AMOUNT"]))
signed["NET"] = signed["NET"].fillna(0)
answer = signed[["PAY_ID", "NET"]]
```

```python wrong 5.3: NET is still missing where the amount is. SAS's SUM function would give 0. Add .fillna(0).
import numpy as np
from statsforge_sas import lib

payments = lib("course")["payments"].read()
signed = payments.assign(NET=np.where(payments["TYPE"] == "W", -payments["AMOUNT"], payments["AMOUNT"]))
answer = signed[["PAY_ID", "NET"]]
```

```python wrong 5.3: The deposits have the minus sign in your table. It belongs to the withdrawals, with the type W.
import numpy as np
from statsforge_sas import lib

payments = lib("course")["payments"].read()
signed = payments.assign(NET=np.where(payments["TYPE"] == "W", payments["AMOUNT"], -payments["AMOUNT"]))
signed["NET"] = signed["NET"].fillna(0)
answer = signed[["PAY_ID", "NET"]]
```

## Go deeper (optional)

**Adding across a row.** In SAS, `q1 + q2` is missing if either is, and `sum(q1, q2)` leaves missing values out. Python's `+` does the first. For the second, `ds.row_sum` follows SAS, and is missing only if everything is:

```python
import pandas as pd

quarters = pd.DataFrame({"Q1": [10.0, 10.0, np.nan], "Q2": [5.0, np.nan, np.nan]})
quarters.assign(PLUS=quarters["Q1"] + quarters["Q2"], SUM=ds.row_sum(quarters["Q1"], quarters["Q2"]))
```

pandas has a `sum` of its own, which gives 0 for the last row.

**Rounding.** SAS rounds halves away from zero, and Python rounds them to the even number. So 2.5 becomes 3 in SAS and 2 in Python. Use `ds.round_to` where the last digit matters:

```python
halves = pd.Series([0.5, 1.5, 2.5])
pd.DataFrame({"SAS": ds.round_to(halves), "PYTHON": halves.round()})
```

**Text functions** come after `.str`, such as `accounts["SEGMENT"].str.lower()`. The [conversion guide](https://github.com/millsks/statsforge/blob/main/docs/guides/convert-sas-programs.md#functions) lists SUBSTR, SCAN, CATX and others beside their match.

**RETAIN, LAG and arrays** have helpers too, in [Convert DATA steps](https://github.com/millsks/statsforge/blob/main/docs/guides/data-step.md).

**Next:** dates and formats.
