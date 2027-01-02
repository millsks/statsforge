# When something goes wrong

**About 20 minutes.** You'll learn to read Python's errors, and what to check because Python has no log.

```python
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
```

## Read the last line first

In SAS, you look for `ERROR:` in the log. Python stops at the first error and shows a **traceback**. It can be long, but the last line says what happened. Run this, which is meant to fail:

```python raises
accounts["Balance"].sum()
```

The last line is `KeyError: 'Balance'`. There is no column with that name, because it's written `BALANCE`. Further up, an arrow points to the line in your cell. Everything between is inside other people's code, and you can skip it.

Unlike SAS, **Python runs nothing after an error.** The rest of the cell didn't happen.

## The errors you'll see most

| Last line starts with | It usually means |
| --- | --- |
| `KeyError` | No column, table or library has that name. Check upper and lower case. |
| `NameError` | You used a name that Python doesn't know. Did you run the cell that makes it? |
| `SyntaxError` | A bracket, a quote or a colon is missing, often on the line before |
| `TypeError` | The kinds don't go together, such as text and a number |
| `ValueError` | The kind is right, but not the value |
| `AttributeError` | What comes after the dot doesn't exist for this thing |

A `NameError` after a break usually means that your session stopped. Run the notebook from the top.

```python raises
accounts[accounts["BALANCE"] > "1000"]
```

Here, the quotes make `"1000"` text. SAS would turn it into a number and write a note. Python never guesses.

## Python is quiet when SAS would write a note

This is the bigger change. The SAS log tells you how many rows each step read and wrote, and where missing values appeared. Python says nothing, so **you ask**:

| Instead of this note | Run this |
| --- | --- |
| `There were 60 observations read` | `len(accounts)` |
| `Missing values were generated` | `accounts.isna().sum()` |
| `The data set has 6 variables` | `accounts.shape` |
| `Character values have been converted` | `accounts.dtypes` |

```python
accounts.isna().sum()
```

When you choose or join rows, print the number before and after. It takes a moment, and finds most mistakes:

```python
east = accounts[accounts["REGION"] == "EAST"]
print(f"{len(accounts)} rows, then {len(east)}")
```

The `f` before the quotes lets you put values in curly brackets inside the text.

## Your turn

Each of these fails. Copy the line after `answer =`, run it, read the last line of the error, and correct it.

**Exercise 4.1** `accounts["BALANCE"].avrage()` should give the average balance.

```python exercise 4.1
answer = ...
```

```hint 4.1
An AttributeError means that what comes after the dot doesn't exist. SAS and Python use the same word for an average: mean.
```

```python solution 4.1
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = accounts["BALANCE"].mean()
```

```python wrong 4.1: That's the median, the value in the middle. The average is mean().
from statsforge_sas import lib

answer = lib("course")["accounts"].read()["BALANCE"].median()
```

**Exercise 4.2** `len(accounts[accounts["SCORE"] >= "700"])` should count the accounts with a score of 700 or more.

```python exercise 4.2
answer = ...
```

```hint 4.2
A number has no quotes.
```

```python solution 4.2
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = len(accounts[accounts["SCORE"] >= 700])
```

**Exercise 4.3** `accounts[accounts["REGION"] = "NORTH"]` should give the accounts in `NORTH`.

```python exercise 4.3
answer = ...
```

```hint 4.3
One = gives something a name. Comparing takes two.
```

```python solution 4.3
import numpy as np
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
answer = accounts[accounts["REGION"] == "NORTH"]
```

**Exercise 4.4** This one gives no error, so nobody would notice. How many payments have no amount?

```python exercise 4.4
payments = lib("course")["payments"].read()
answer = ...
```

```hint 4.4
isna() says True for each missing value, and sum() counts them.
```

```python solution 4.4
from statsforge_sas import lib

payments = lib("course")["payments"].read()
answer = payments["AMOUNT"].isna().sum()
```

```python wrong 4.4: That's how many payments do have an amount. count() leaves out missing values.
from statsforge_sas import lib

answer = lib("course")["payments"].read()["AMOUNT"].count()
```

## Go deeper (optional)

**Stop on purpose.** `assert` ends the cell if something isn't true. Use it where you'd check the log:

```python
assert accounts["ACCT_ID"].is_unique, "An account is in the table twice"
```

It says nothing if all is well. In a scheduled job, it stops the job and sends the alert, which is better than a wrong report.

**Missing values vanish from totals,** as in PROC MEANS. `sum()`, `mean()` and `count()` leave them out. But `+` doesn't: 5 plus a missing value is missing, as in a DATA step.

**Ask for help in the notebook.** Put a question mark after a name and run the cell, such as `accounts.head?`. Click inside the parentheses and press **Shift+Tab** for a short version.

**If the kernel dies,** it most often ran out of memory. Read fewer columns, or ask for a table on disk with `on_disk()`.

**Next:** a practice program, without step-by-step help.
