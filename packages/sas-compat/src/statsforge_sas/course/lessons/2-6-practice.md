# Practice: a monthly report

**About 30 minutes.** This program is closer to real work. It joins two tables, works out signed amounts, adds them up by region and month, and keeps each account's latest payment.

```sas
proc sort data=course.payments out=pay;
  by acct_id paid pay_id;
run;

data movements;
  merge pay(in=p) course.accounts(keep=acct_id region);
  by acct_id;
  if p;
  month = month(paid);
  if type = 'W' then net = -amount;
  else net = amount;
run;

proc means data=movements nway missing noprint;
  class region month;
  var net;
  output out=totals(drop=_type_ _freq_) n=n sum=total;
run;

data latest;
  set movements;
  by acct_id;
  if last.acct_id;
  keep acct_id paid net;
run;
```

Before you write anything, read it once and note three things: which rows the merge keeps, what happens to a missing amount, and what the option `missing` does.

```python
import numpy as np
import pandas as pd
from statsforge_sas import datastep as ds
from statsforge_sas import lib
```

**Exercise P2.1** Make `movements`, with the columns `PAY_ID`, `ACCT_ID`, `PAID`, `REGION`, `MONTH` and `NET`. You'll use it in the other two, so give it a name of its own as well.

```python exercise P2.1
movements = ...
answer = movements
```

```hint P2.1
Read both tables, and change blank text and dates right away. Merge with how="left". Add MONTH and NET with assign, and choose the columns at the end.
```

```python solution P2.1
import numpy as np
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "REGION"]).replace("", np.nan)
payments = lib("course")["payments"].read()
payments["PAID"] = pd.to_datetime(payments["PAID"])
joined = payments.merge(accounts, on="ACCT_ID", how="left", validate="many_to_one")
movements = joined.assign(
    MONTH=joined["PAID"].dt.month,
    NET=np.where(joined["TYPE"] == "W", -joined["AMOUNT"], joined["AMOUNT"]),
)[["PAY_ID", "ACCT_ID", "PAID", "REGION", "MONTH", "NET"]]
answer = movements
```

```python wrong P2.1: Two payments are missing, because they have no account. "if p;" keeps them, so use how="left".
import numpy as np
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "REGION"]).replace("", np.nan)
payments = lib("course")["payments"].read()
payments["PAID"] = pd.to_datetime(payments["PAID"])
joined = payments.merge(accounts, on="ACCT_ID")
answer = joined.assign(
    MONTH=joined["PAID"].dt.month,
    NET=np.where(joined["TYPE"] == "W", -joined["AMOUNT"], joined["AMOUNT"]),
)[["PAY_ID", "ACCT_ID", "PAID", "REGION", "MONTH", "NET"]]
```

```python wrong P2.1: Your regions have empty text where SAS has a missing value. Add .replace("", np.nan) after reading the accounts.
import numpy as np
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "REGION"])
payments = lib("course")["payments"].read()
payments["PAID"] = pd.to_datetime(payments["PAID"])
joined = payments.merge(accounts, on="ACCT_ID", how="left")
answer = joined.assign(
    MONTH=joined["PAID"].dt.month,
    NET=np.where(joined["TYPE"] == "W", -joined["AMOUNT"], joined["AMOUNT"]),
)[["PAY_ID", "ACCT_ID", "PAID", "REGION", "MONTH", "NET"]]
```

**Exercise P2.2** Make `totals`, with the columns `REGION`, `MONTH`, `N` and `TOTAL`. Think about what `n=` counts in PROC MEANS.

```python exercise P2.2
answer = ...
```

```hint P2.2
Group by a list of two columns. The option missing is dropna=False. n= counts amounts that aren't missing, and that's "count".
```

```python solution P2.2
import numpy as np
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "REGION"]).replace("", np.nan)
payments = lib("course")["payments"].read()
joined = payments.merge(accounts, on="ACCT_ID", how="left")
movements = joined.assign(
    MONTH=pd.to_datetime(joined["PAID"]).dt.month,
    NET=np.where(joined["TYPE"] == "W", -joined["AMOUNT"], joined["AMOUNT"]),
)
groups = movements.groupby(["REGION", "MONTH"], dropna=False)["NET"]
answer = groups.agg(N="count", TOTAL="sum").reset_index()
```

```python wrong P2.2: The payments without a region are gone. The program says "missing", so add dropna=False.
import numpy as np
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "REGION"]).replace("", np.nan)
payments = lib("course")["payments"].read()
joined = payments.merge(accounts, on="ACCT_ID", how="left")
movements = joined.assign(
    MONTH=pd.to_datetime(joined["PAID"]).dt.month,
    NET=np.where(joined["TYPE"] == "W", -joined["AMOUNT"], joined["AMOUNT"]),
)
answer = movements.groupby(["REGION", "MONTH"])["NET"].agg(N="count", TOTAL="sum").reset_index()
```

```python wrong P2.2: N counts every row. In PROC MEANS, n= leaves out missing amounts. Use "count" and not "size".
import numpy as np
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read(columns=["ACCT_ID", "REGION"]).replace("", np.nan)
payments = lib("course")["payments"].read()
joined = payments.merge(accounts, on="ACCT_ID", how="left")
movements = joined.assign(
    MONTH=pd.to_datetime(joined["PAID"]).dt.month,
    NET=np.where(joined["TYPE"] == "W", -joined["AMOUNT"], joined["AMOUNT"]),
)
answer = movements.groupby(["REGION", "MONTH"], dropna=False)["NET"].agg(N="size", TOTAL="sum").reset_index()
```

**Exercise P2.3** Make `latest`, with the columns `ACCT_ID`, `PAID` and `NET`. Which order does the program sort in, and why does it need `pay_id`?

```python exercise P2.3
answer = ...
```

```hint P2.3
Sort movements with ds.sort by ACCT_ID, PAID and PAY_ID. Then keep the rows where last.ACCT_ID is True.
```

```python solution P2.3
import numpy as np
from statsforge_sas import datastep as ds
from statsforge_sas import lib

payments = lib("course")["payments"].read()
signed = payments.assign(NET=np.where(payments["TYPE"] == "W", -payments["AMOUNT"], payments["AMOUNT"]))
ordered = ds.sort(signed, ["ACCT_ID", "PAID", "PAY_ID"])
answer = ordered[ds.first_last(ordered, by="ACCT_ID")["last.ACCT_ID"]][["ACCT_ID", "PAID", "NET"]]
```

```python wrong P2.3: NET has the wrong sign somewhere. Withdrawals have a minus sign in movements.
from statsforge_sas import datastep as ds
from statsforge_sas import lib

payments = lib("course")["payments"].read()
ordered = ds.sort(payments.assign(NET=payments["AMOUNT"]), ["ACCT_ID", "PAID", "PAY_ID"])
answer = ordered[ds.first_last(ordered, by="ACCT_ID")["last.ACCT_ID"]][["ACCT_ID", "PAID", "NET"]]
```

## You've finished the Intermediate level

You can now convert most everyday SAS programs: read, choose, calculate, join, summarize. What's left is less common, or goes around the program: macros, reports, models, projects and schedules.

**Try it on real work.** [Scan your own programs](https://github.com/millsks/statsforge/blob/main/docs/guides/scan-sas-programs.md) and pick one that's marked easy. Statsforge can [write a first draft](https://github.com/millsks/statsforge/blob/main/docs/guides/draft-python.md), which you can now read and finish. Then [compare the results](https://github.com/millsks/statsforge/blob/main/docs/guides/compare-with-sas.md) with SAS's before anyone relies on them.
