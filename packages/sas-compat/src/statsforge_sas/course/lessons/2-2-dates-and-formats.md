# Dates and formats

**About 20 minutes.** You'll choose rows by date, count months as SAS does, and put words in place of values.

```python
import numpy as np
import pandas as pd
from statsforge_sas import datastep as ds
from statsforge_sas import formats as fm
from statsforge_sas import lib

accounts = lib("course")["accounts"].read().replace("", np.nan)
payments = lib("course")["payments"].read().replace("", np.nan)
```

## Dates are dates

SAS keeps a date as a number of days since January 1, 1960, and a format shows it. Python has a type for dates. `pd.to_datetime` gives the column that type, so that you can calculate with it:

```python
payments["PAID"] = pd.to_datetime(payments["PAID"])
payments.dtypes
```

Do this once, right after reading. To choose by date, write the date as year, month and day:

```sas
where paid >= '01MAR2026'd;
```

```python
march = payments[payments["PAID"] >= "2026-03-01"]
len(march)
```

## Parts of a date

| SAS | Python |
| --- | --- |
| `year(paid)` | `payments["PAID"].dt.year` |
| `month(paid)` | `payments["PAID"].dt.month` |
| `day(paid)` | `payments["PAID"].dt.day` |
| `paid + 30` | `payments["PAID"] + pd.Timedelta(days=30)` |
| `later - earlier` | `(later - earlier).dt.days` |

Adding a plain 30 fails, because Python doesn't know whether you mean days or seconds.

## INTNX and INTCK

`ds.intnx` moves a date, and `ds.intck` counts between two. They follow SAS's rules:

```python
pd.DataFrame(
    {
        "PAID": payments["PAID"],
        "NEXT_MONTH": ds.intnx("month", payments["PAID"], 1),
        "SAME_DAY": ds.intnx("month", payments["PAID"], 1, "same"),
    }
).tail(3)
```

Without `"same"`, you get the first day of the month, as in SAS. With it, the last days of March become April 30, because April is shorter.

## Show values with a format

`fm.put` does what PUT does, and gives text:

```python
fm.put(payments["PAID"], "date9.").head(3)
```

```python
fm.put(accounts["BALANCE"], "dollar12.2").head(3)
```

**Format last.** In SAS, a format only changes how a value looks. Here, `put` makes text, and you can't add up text. Keep the numbers in your table, and format what you show.

## Words in place of values

This is a VALUE statement from PROC FORMAT:

```sas
proc format;
  value score_band
    . = 'Unknown'
    low -< 600 = 'Below 600'
    600 - high = '600 and above';
run;
```

```python
score_band = fm.value_format(
    "score_band",
    {
        ".": "Unknown",
        "low -< 600": "Below 600",
        "600 - high": "600 and above",
    },
)
score_band(accounts["SCORE"]).value_counts()
```

`-<` leaves out the end of the range, as in SAS.

## Your turn

**Exercise 6.1** Keep the payments that were made in February 2026, with all columns.

```python exercise 6.1
answer = ...
```

```hint 6.1
Use two conditions: on or after February 1, and before March 1. Or ask for the month with .dt.month. All the payments are from 2026.
```

```python solution 6.1
import pandas as pd
from statsforge_sas import lib

payments = lib("course")["payments"].read()
payments["PAID"] = pd.to_datetime(payments["PAID"])
answer = payments[(payments["PAID"] >= "2026-02-01") & (payments["PAID"] < "2026-03-01")]
```

```python wrong 6.1: Your table has March 1 in it too. Use < and not <= for the end.
import pandas as pd
from statsforge_sas import lib

payments = lib("course")["payments"].read()
payments["PAID"] = pd.to_datetime(payments["PAID"])
answer = payments[payments["PAID"].between("2026-02-01", "2026-03-01")]
```

**Exercise 6.2** How many months had each account been open on January 31, 2026? Count as `intck('month', opened, '31JAN2026'd)` does. Make a table with `ACCT_ID` and `MONTHS`.

```python exercise 6.2
answer = ...
```

```hint 6.2
ds.intck takes the interval, the earlier dates and the later date. The later one can be a single date, such as pd.Timestamp("2026-01-31").
```

```python solution 6.2
import pandas as pd
from statsforge_sas import datastep as ds
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
months = ds.intck("month", pd.to_datetime(accounts["OPENED"]), pd.Timestamp("2026-01-31"))
answer = accounts.assign(MONTHS=months)[["ACCT_ID", "MONTHS"]]
```

```python wrong 6.2: That counts blocks of 30 days. INTCK counts how many times a new month began.
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
days = (pd.Timestamp("2026-01-31") - pd.to_datetime(accounts["OPENED"])).dt.days
answer = accounts.assign(MONTHS=days // 30)[["ACCT_ID", "MONTHS"]]
```

**Exercise 6.3** Make a format that calls a balance below 1000 `Small`, from 1000 up to but not including 10000 `Medium`, and from there `Large`. Use it to make a table with `ACCT_ID` and `SIZE`.

```python exercise 6.3
answer = ...
```

```hint 6.3
Three ranges: "low -< 1000", "1000 -< 10000" and "10000 - high". Call the format with the column, the way score_band is called above.
```

```python solution 6.3
from statsforge_sas import formats as fm
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
size = fm.value_format("size", {"low -< 1000": "Small", "1000 -< 10000": "Medium", "10000 - high": "Large"})
answer = accounts.assign(SIZE=size(accounts["BALANCE"]))[["ACCT_ID", "SIZE"]]
```

## Go deeper (optional)

**INTCK counts borders, not time.** From January 31 to February 1 is one month for INTCK, although it's one day:

```python
ds.intck("month", pd.Series(pd.to_datetime(["2026-01-31"])), pd.Timestamp("2026-02-01"))
```

If you need completed months, such as an age, say so in your code and don't rely on INTCK.

**A date that arrives as a number** had no date format in SAS. Change it with `ds.from_sas_date`. Without that, `pd.to_datetime` counts from 1970 and not from 1960, and gives a wrong date without an error.

**Dates in text** need their layout, like an informat. `pd.to_datetime(text, format="%m/%d/%Y")` reads `01/31/2026`. A date that doesn't exist is an error, where SAS would write a note and give a missing value. Add `errors="coerce"` for a missing value.

**Share a format** with your team with `fm.save_format(score_band)`. Everyone can then use it by name, and SAS files that name it show its words.

**Next:** sort, join, and FIRST. and LAST.
