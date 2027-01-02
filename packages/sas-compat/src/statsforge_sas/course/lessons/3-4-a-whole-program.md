# Convert a whole program, and prove it

**About 25 minutes.** Converting is half of the work. The other half is showing that the new program gives the same results, in a way that someone else can check.

```python
import numpy as np
from statsforge_sas import compare, lib
```

Here's the program. It runs every month and saves its result in `sas_risk`:

```sas
data risky;
  set course.loans(keep=loan_id region score loan late);
  where score < 600;
run;

proc means data=risky nway noprint;
  class region;
  var loan late;
  output out=course.sas_risk(drop=_type_ _freq_)
    n(loan)=loans sum(loan)=total mean(late)=late_rate;
run;
```

**About that result:** there's no SAS behind this course. The table `sas_risk` was worked out separately, by SAS's rules, and stands in for what SAS would have saved. With your own programs, use real output from SAS, made from the same input.

```python
expected = lib("course")["sas_risk"].read()
expected
```

## Step 1: a first try

This looks right, and runs without an error:

```python
loans = lib("course")["loans"].read(columns=["LOAN_ID", "REGION", "SCORE", "LOAN", "LATE"])
risky = loans[loans["SCORE"] < 600]
first_try = (
    risky.groupby("REGION")
    .agg(LOANS=("LOAN", "count"), TOTAL=("LOAN", "sum"), LATE_RATE=("LATE", "mean"))
    .reset_index()
)
first_try
```

With several columns, `agg` takes pairs: the column, and what to work out.

## Step 2: compare

PROC COMPARE has a counterpart. `key` says which column identifies a row, so that the order doesn't matter:

```python
result = compare(first_try, expected, key="REGION")
result
```

It doesn't match, and it's good that you checked. Read what it says. Three of the four regions have too few loans, and there's a region without a name that SAS doesn't have.

Two questions usually lead to the cause:

1. **Are there too many rows or too few?** Then look at WHERE, IF and the joins.
2. **Is the number of rows right, but the values aren't?** Then look at the calculations.

```python
loans[["SCORE", "REGION"]].replace("", np.nan).isna().sum()
```

There are loans without a score, and loans without a region. You've met both problems in earlier lessons.

## Your turn

**Exercise 13.1** Correct the program, so that it gives what SAS gives. The columns are `REGION`, `LOANS`, `TOTAL` and `LATE_RATE`.

```python exercise 13.1
answer = ...
```

```hint 13.1
Two things: SAS counts a missing score as below 600. And blank text is missing in SAS, so PROC MEANS leaves those rows out of its groups.
```

```python solution 13.1
import numpy as np
from statsforge_sas import lib

loans = lib("course")["loans"].read().replace("", np.nan)
risky = loans[(loans["SCORE"] < 600) | loans["SCORE"].isna()]
groups = risky.groupby("REGION")
answer = groups.agg(LOANS=("LOAN", "count"), TOTAL=("LOAN", "sum"), LATE_RATE=("LATE", "mean")).reset_index()
```

```python wrong 13.1: Halfway. The missing scores are in now, but blank regions are still a group. Add .replace("", np.nan) after reading.
from statsforge_sas import lib

loans = lib("course")["loans"].read()
risky = loans[(loans["SCORE"] < 600) | loans["SCORE"].isna()]
groups = risky.groupby("REGION")
answer = groups.agg(LOANS=("LOAN", "count"), TOTAL=("LOAN", "sum"), LATE_RATE=("LATE", "mean")).reset_index()
```

```python wrong 13.1: Halfway. The blank regions are gone, but SAS also keeps the loans without a score.
import numpy as np
from statsforge_sas import lib

loans = lib("course")["loans"].read().replace("", np.nan)
groups = loans[loans["SCORE"] < 600].groupby("REGION")
answer = groups.agg(LOANS=("LOAN", "count"), TOTAL=("LOAN", "sum"), LATE_RATE=("LATE", "mean")).reset_index()
```

**Exercise 13.2** Compare your corrected table with `expected`, and give `.matches`, which is True if everything agrees.

```python exercise 13.2
answer = ...
```

```hint 13.2
compare(your table, expected, key="REGION") gives a result. Put .matches after it.
```

```python solution 13.2
import numpy as np
from statsforge_sas import compare, lib

loans = lib("course")["loans"].read().replace("", np.nan)
risky = loans[(loans["SCORE"] < 600) | loans["SCORE"].isna()]
groups = risky.groupby("REGION")
table = groups.agg(LOANS=("LOAN", "count"), TOTAL=("LOAN", "sum"), LATE_RATE=("LATE", "mean")).reset_index()
answer = compare(table, lib("course")["sas_risk"].read(), key="REGION").matches
```

```python wrong 13.2: It says False, so the tables differ. Did you compare the first try, and not your corrected table?
answer = False
```

## Step 3: keep the evidence

A reviewer wants to see that it was compared, with what and when. This saves the first comparison, which didn't match. Once yours does, give it a name and save it the same way:

```python
result.report("risk-check.html")
```

It lists the settings and the versions of the software. If you compare with a file, it also has a fingerprint, so nobody can doubt later which file it was.

## Go deeper (optional)

**One month proves little.** Compare several cycles, and choose ones with odd data: a month end, a correction, a region without loans. Statsforge can [follow a program](https://github.com/millsks/statsforge/blob/main/docs/guides/retire-sas-programs.md) until enough comparisons in a row match and someone else approves the switch.

**Tolerance is a claim.** `compare` accepts only the tiny differences that come from how computers calculate. If you set `tolerance=`, be ready to say why, such as a SAS program that rounds its result. Never raise it until the differences go away.

**Let Statsforge start.** For your own programs, [`statsforge draft`](https://github.com/millsks/statsforge/blob/main/docs/guides/draft-python.md) writes a first version. It marks what it can't convert, and never guesses. You now know enough to finish it.

**Work in steps.** Save the tables in the middle of the SAS program too, and compare each one. A difference is much easier to find in a step than in the final table.

**Next:** a practice program with everything from this level.
