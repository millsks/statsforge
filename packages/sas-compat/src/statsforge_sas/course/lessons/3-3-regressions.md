# Regressions: REG and LOGISTIC

**About 25 minutes.** You'll fit both models, get numbers out of them, and avoid the mistake that turns every sign around. This lesson is about the code. It assumes that you know the statistics.

```python
import numpy as np
from statsforge_sas import lib
from statsforge_sas import procedures as proc

loans = lib("course")["loans"].read().replace("", np.nan)
```

Each row is a loan, with its amount, its interest rate, the customer's score, and whether a payment was late.

## PROC REG

```sas
proc reg data=loans;
  model rate = score loan / vif clb;
  output out=fitted predicted=predicted residual=residual;
run;
```

```python
model = proc.reg(loans, "RATE", ["SCORE", "LOAN"], vif=True, clb=True)
model
```

You get the tables and the charts that SAS gives. Three things to know:

- **Rows with a missing value aren't used,** as in SAS. The first table says how many.
- **`model.tables` holds the numbers,** under the names of ODS OUTPUT.
- **`model.output` holds your rows** with `predicted`, `residual` and others.

```python
model.tables["ParameterEstimates"]
```

To take out one number, choose the row and then the column:

```python
estimates = model.tables["ParameterEstimates"].set_index("parameter")["estimate"]
estimates["SCORE"]
```

`set_index` makes the names of the parameters the names of the rows. So you can ask for one by name, and don't depend on its place.

```python
model.output[["LOAN_ID", "RATE", "predicted", "residual"]].head()
```

## PROC LOGISTIC

```sas
proc logistic data=loans;
  class segment (ref='PERSONAL') / param=ref;
  model late(event='1') = score segment;
run;
```

```python
risk = proc.logistic(loans, "LATE", ["SCORE", "SEGMENT"], event=1, class_={"SEGMENT": "PERSONAL"}, param="ref")
risk
```

- **`event=1` is required.** In SAS, you can leave it out. It then predicts the first value, which is 0 here: the loans that were *not* late. Every sign turns around, and the program runs without an error.
- **`class_`** names the columns that hold groups, and the group to compare with.
- **`param="ref"`** compares each group with that one. Without it you get `effect`, as in SAS. The estimates then look different, and the odds ratios and predictions are the same.

```python
risk.tables["OddsRatios"]
```

The odds ratio for a score is for one point, so it's close to 1. Ask for 10 points with `units={"SCORE": 10}`.

## Your turn

**Exercise 12.1** Explain `RATE` by `SCORE` alone. What is the estimate for `SCORE`? Give one number.

```python exercise 12.1
answer = ...
```

```hint 12.1
Fit the model with one column, and take the number out of the table ParameterEstimates, as shown above.
```

```python solution 12.1
from statsforge_sas import lib
from statsforge_sas import procedures as proc

loans = lib("course")["loans"].read()
model = proc.reg(loans, "RATE", "SCORE")
answer = model.tables["ParameterEstimates"].set_index("parameter")["estimate"]["SCORE"]
```

```python wrong 12.1: That's from the model with LOAN in it too. Use SCORE alone.
from statsforge_sas import lib
from statsforge_sas import procedures as proc

loans = lib("course")["loans"].read()
model = proc.reg(loans, "RATE", ["SCORE", "LOAN"])
answer = model.tables["ParameterEstimates"].set_index("parameter")["estimate"]["SCORE"]
```

```python wrong 12.1: That's the intercept. Ask for SCORE by its name.
from statsforge_sas import lib
from statsforge_sas import procedures as proc

loans = lib("course")["loans"].read()
answer = proc.reg(loans, "RATE", "SCORE").tables["ParameterEstimates"]["estimate"][0]
```

**Exercise 12.2** Predict a late payment from the score alone. Make a table with the five loans that are most likely to be late, and the columns `LOAN_ID` and `predicted`.

```python exercise 12.2
answer = ...
```

```hint 12.2
The model's output has a column called predicted. Sort by it from high to low with sort_values("predicted", ascending=False), and keep the first five.
```

```python solution 12.2
from statsforge_sas import lib
from statsforge_sas import procedures as proc

loans = lib("course")["loans"].read()
risk = proc.logistic(loans, "LATE", "SCORE", event=1)
answer = risk.output.sort_values("predicted", ascending=False).head(5)[["LOAN_ID", "predicted"]]
```

```python wrong 12.2: Those are the loans that are most likely to be on time. Use event=1, which means late.
from statsforge_sas import lib
from statsforge_sas import procedures as proc

loans = lib("course")["loans"].read()
risk = proc.logistic(loans, "LATE", "SCORE", event=0)
answer = risk.output.sort_values("predicted", ascending=False).head(5)[["LOAN_ID", "predicted"]]
```

```python wrong 12.2: Those are the least likely. Sort from high to low with ascending=False.
from statsforge_sas import lib
from statsforge_sas import procedures as proc

loans = lib("course")["loans"].read()
risk = proc.logistic(loans, "LATE", "SCORE", event=1)
answer = risk.output.sort_values("predicted").head(5)[["LOAN_ID", "predicted"]]
```

**Exercise 12.3** From the model with `SCORE` and `SEGMENT`: how many times higher are the odds of a late payment for `BUSINESS` than for `PERSONAL`? Give the odds ratio.

```python exercise 12.3
answer = ...
```

```hint 12.3
The table OddsRatios has a column effect. Its value for this row is "SEGMENT BUSINESS vs PERSONAL".
```

```python solution 12.3
from statsforge_sas import lib
from statsforge_sas import procedures as proc

loans = lib("course")["loans"].read()
risk = proc.logistic(loans, "LATE", ["SCORE", "SEGMENT"], event=1, class_={"SEGMENT": "PERSONAL"}, param="ref")
answer = risk.tables["OddsRatios"].set_index("effect")["estimate"]["SEGMENT BUSINESS vs PERSONAL"]
```

```python wrong 12.3: That's the estimate, which is the logarithm of the odds ratio. Take it from the table OddsRatios.
from statsforge_sas import lib
from statsforge_sas import procedures as proc

loans = lib("course")["loans"].read()
risk = proc.logistic(loans, "LATE", ["SCORE", "SEGMENT"], event=1, class_={"SEGMENT": "PERSONAL"}, param="ref")
table = risk.tables["ParameterEstimates"]
answer = table[table["level"] == "BUSINESS"]["estimate"].iloc[0]
```

## Go deeper (optional)

**Columns that repeat each other.** If one column can be worked out from others, PROC REG sets its estimate to 0 and writes a note. Here, it stops and names the column. Leave it out and run again.

**Groups in PROC REG.** It has no CLASS statement in SAS, and none here. For groups in a linear model, SAS users take PROC GLM. In Python, that's statsmodels, which is in the data science pack.

**A group that always has the same outcome** breaks a logistic model. SAS warns about separation and still prints estimates, which mean nothing. Here, it stops and explains.

**Checked against what?** The procedures were compared with results that SAS and NIST publish, and not with SAS on your data. Before you rely on a model, [compare it with SAS's own output](https://github.com/millsks/statsforge/blob/main/docs/guides/compare-with-sas.md).

**Next:** a whole program, and how to prove that it's right.
