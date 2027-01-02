# Practice: convert your first program

**About 20 minutes.** Here's a small SAS program to convert by yourself. Look back at the lessons whenever you like.

A team sends this list every month. It shows personal and student accounts to watch:

```sas
libname course "/data/course";

data watch;
  set course.accounts(keep=acct_id region segment score balance);
  where segment in ('PERSONAL', 'STUDENT') and score < 620;
  rename acct_id = account;
run;

proc print data=watch(obs=10);
run;

data withdrawals;
  set course.payments;
  where type = 'W' and amount > 500;
  keep acct_id amount;
run;
```

Before you start, read the program and ask yourself two things. What does it keep that Python would leave out? And which text could be blank?

**Exercise P1.1** Make the table `watch`, with the same rows and columns as SAS would.

```python exercise P1.1
import numpy as np
from statsforge_sas import lib

answer = ...
```

```hint P1.1
There are four parts: read the columns, choose the segments, choose the scores, and rename a column. Remember what SAS thinks of a missing score.
```

```python solution P1.1
import numpy as np
from statsforge_sas import lib

columns = ["ACCT_ID", "REGION", "SEGMENT", "SCORE", "BALANCE"]
accounts = lib("course")["accounts"].read(columns=columns).replace("", np.nan)
chosen = accounts["SEGMENT"].isin(["PERSONAL", "STUDENT"])
low = (accounts["SCORE"] < 620) | accounts["SCORE"].isna()
answer = accounts[chosen & low].rename(columns={"ACCT_ID": "ACCOUNT"})
```

```python wrong P1.1: Nearly. SAS counts a missing score as below 620, so it keeps those accounts too.
import numpy as np
from statsforge_sas import lib

columns = ["ACCT_ID", "REGION", "SEGMENT", "SCORE", "BALANCE"]
accounts = lib("course")["accounts"].read(columns=columns).replace("", np.nan)
chosen = accounts["SEGMENT"].isin(["PERSONAL", "STUDENT"])
answer = accounts[chosen & (accounts["SCORE"] < 620)].rename(columns={"ACCT_ID": "ACCOUNT"})
```

```python wrong P1.1: Nearly. A missing score was added for every segment. Put parentheses around the two conditions for the score.
import numpy as np
from statsforge_sas import lib

columns = ["ACCT_ID", "REGION", "SEGMENT", "SCORE", "BALANCE"]
accounts = lib("course")["accounts"].read(columns=columns).replace("", np.nan)
chosen = accounts["SEGMENT"].isin(["PERSONAL", "STUDENT"])
answer = accounts[(chosen & (accounts["SCORE"] < 620)) | accounts["SCORE"].isna()].rename(
    columns={"ACCT_ID": "ACCOUNT"}
)
```

**Exercise P1.2** Make the table `withdrawals`. This time, the comparison is `>`. Does a missing amount matter?

```python exercise P1.2
answer = ...
```

```hint P1.2
SAS counts a missing value as smaller than any number, so "amount > 500" leaves it out, just as Python does.
```

```python solution P1.2
from statsforge_sas import lib

payments = lib("course")["payments"].read()
large = payments[(payments["TYPE"] == "W") & (payments["AMOUNT"] > 500)]
answer = large[["ACCT_ID", "AMOUNT"]]
```

```python wrong P1.2: Those are the deposits. A withdrawal has the type W.
from statsforge_sas import lib

payments = lib("course")["payments"].read()
answer = payments[(payments["TYPE"] == "D") & (payments["AMOUNT"] > 500)][["ACCT_ID", "AMOUNT"]]
```

**Exercise P1.3** SAS would write in its log how many rows `watch` has. Python won't, so give the number of rows that had a missing score in `watch`.

```python exercise P1.3
answer = ...
```

```hint P1.3
Give your table from the first exercise a name. Then ask its column SCORE how many values are missing.
```

```python solution P1.3
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
chosen = accounts[accounts["SEGMENT"].isin(["PERSONAL", "STUDENT"])]
answer = chosen["SCORE"].isna().sum()
```

## You've finished the Novice level

You can read SAS files, choose rows and columns, and find out why something failed. That's enough to follow most of the [conversion guide](https://github.com/millsks/statsforge/blob/main/docs/guides/convert-sas-programs.md), which shows common SAS code beside Python.

To see what one of your own programs uses, and how hard it looks to convert, [scan it](https://github.com/millsks/statsforge/blob/main/docs/guides/scan-sas-programs.md).
