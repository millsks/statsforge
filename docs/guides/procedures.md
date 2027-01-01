# Use SAS-style procedures

Five procedures give the results that SAS users know, with SAS's rules, names and layout.

| SAS | Python |
| --- | --- |
| PROC MEANS, SUMMARY | `proc.means` |
| PROC FREQ | `proc.freq` |
| PROC UNIVARIATE | `proc.univariate` |
| PROC REG | `proc.reg` |
| PROC LOGISTIC | `proc.logistic` |

Tests compare each one with [results that SAS and NIST publish](#how-they-were-checked). Nobody has compared them with SAS on real data yet, so [check your own](compare-with-sas.md) before you rely on them.

You can also run the first three [from a form](analyze.md), which shows the Python it writes.

## Every procedure works the same way

```python
from statsforge_sas import procedures as proc

result = proc.means(table, var="amount", class_="region", maxdec=2)
result
```

- **The last line shows the tables in a notebook.** Charts come with them.
- **`result.tables` holds the numbers** as pandas tables, with every digit, under the names that ODS OUTPUT uses:

  ```python
  averages = result.tables["Summary"][["region", "mean"]]
  ```

- **`result.output` holds your rows with new columns,** such as `predicted`, for the two models.
- **A result goes straight into a [report](reports.md):**

  ```python
  from statsforge_sas.report import Report

  report = Report("Customer analysis")
  report.add(result)
  report.save("analysis.xlsx")
  ```

- **`formats` and `labels`** work as they do in reports. A format decides the groups, as in SAS.
- **`class_` ends with a line** because `class` is a word that Python keeps for itself.

The rows with a missing group or value are left out, as in SAS, and the result says how many.

## PROC MEANS

```sas
proc means data=table n mean std median p90 clm maxdec=2;
  class region segment;
  var amount;
run;
```

```python
proc.means(
    table,
    var="amount",
    class_=["region", "segment"],
    statistics=["n", "mean", "std", "median", "p90", "clm"],
    maxdec=2,
)
```

- **Percentiles use SAS's own method,** PCTLDEF=5. pandas uses another one.
- **Without `var`,** it takes every number column.
- **`missing=True`** counts a missing group, like the MISSING option.

## PROC FREQ

```sas
proc freq data=table;
  tables region * segment / chisq nocol nopercent;
run;
```

```python
proc.freq(table, "region * segment", chisq=True, show=["frequency", "row_percent"])
```

- **One column** gives counts and running totals: `proc.freq(table, "region", order="freq")`.
- **`chisq=True`** gives the same tests as SAS, with Fisher's exact test for a table of two by two. It warns when groups are too small for the chi-square test.
- **`weight`** names a column of counts, for data that was counted before.
- **For three columns,** filter the rows and call it for each value of the third.

## PROC UNIVARIATE

```sas
proc univariate data=table normal;
  var amount;
  histogram amount / normal;
run;
```

```python
proc.univariate(table, "amount", normal=True)
```

It adds a histogram, a box plot and a quantile plot. `mu0=100` tests whether the values are centered on 100. For normality it has Shapiro-Wilk and Anderson-Darling, but not Kolmogorov-Smirnov or Cramér-von Mises.

## PROC REG

```sas
proc reg data=table;
  model amount = score month / vif clb;
  output out=fitted predicted=predicted residual=residual;
run;
```

```python
model = proc.reg(table, "amount", ["score", "month"], vif=True, clb=True)
fitted = model.output
```

The charts are the fit diagnostics that SAS draws, and the residuals by each regressor. With one regressor, there is also a line with its limits.

If one column can be worked out from the others, it stops and names that column. SAS sets its estimate to 0 instead, and says so in the output.

## PROC LOGISTIC

```sas
proc logistic data=table;
  class segment (ref='PERSONAL') / param=ref;
  model flagged(event='1') = score segment;
run;
```

```python
risk = proc.logistic(table, "flagged", ["score", "segment"], event=1, class_={"segment": "PERSONAL"}, param="ref")
likely = risk.output.sort_values("predicted", ascending=False).head(10)
```

- **You always say which outcome to predict,** with `event`. SAS takes the first one unless told, so with 0 and 1 it predicts 0. That turns every sign around.
- **`param` is `"effect"` unless you change it,** as in SAS. The estimates look different with `"ref"`, but the odds ratios and predictions are the same.
- **`units={"score": 100}`** gives the odds ratio for 100 points, not for 1.
- **If a group always has the same outcome,** it stops and explains. SAS warns about separation and prints estimates that mean nothing.
- **The figure `c` can differ from SAS in the last digits.** SAS rounds the predictions before it compares them.

## Histograms and box plots in a report

```python
report.chart(table, "histogram", x="amount", title="Amounts")
report.chart(table, "box", x="region", y="amount", title="Amounts by region")
```

These are pictures in every format, because Excel and PowerPoint can't draw them everywhere. Their numbers are on the sheet **Chart data** in Excel.

## What isn't there yet

- Interactions, such as `treatment * sex`. Multiply the columns first.
- More than two outcomes in `logistic`, and choosing columns automatically with SELECTION=.
- Weights, except in `freq`.
- PROC GLM, CORR, TTEST and others. statsmodels and SciPy have them. If you need one, [say so](https://github.com/millsks/statsforge/issues).

## Tables that are larger than memory

The procedures also take a table on disk, from `on_disk()`. [Work with tables that are larger than memory](large-tables.md) says what each one keeps in memory.

## How they were checked

| Procedure | Compared with |
| --- | --- |
| `means`, `univariate` | SAS's published output for [test scores](https://www.sfu.ca/sasdoc/sashtml/proc/zar-out1.htm), and [NIST's certified results](https://www.itl.nist.gov/div898/strd/) |
| `freq` | Two examples in the [SAS documentation](https://support.sas.com/documentation/cdl/en/statug/68162/HTML/default/statug_freq_gettingstarted01.htm) |
| `reg` | The [height and weight example](https://support.sas.com/documentation/cdl/en/statug/63962/HTML/default/statug_reg_sect003.htm) from SAS, and NIST's Longley data, which is made to be hard |
| `logistic` | The [neuralgia example](https://support.sas.com/documentation/cdl/en/statug/63962/HTML/default/statug_logistic_sect060.htm) from SAS, with both kinds of `param` |

They match to every digit that SAS publishes, and to at least eight of NIST's.
