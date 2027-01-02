# Reports

**About 20 minutes.** You'll build a report with totals and a chart, and save it as Excel and HTML. The same few lines also make PDF, PowerPoint and Word.

```python
import numpy as np
from statsforge_sas import lib
from statsforge_sas.report import Report

loans = lib("course")["loans"].read().replace("", np.nan)
```

## PROC TABULATE and ODS

```sas
ods excel file="loans.xlsx";

proc tabulate data=loans;
  class region segment;
  var loan;
  table region all, segment*loan*sum all*loan*sum;
run;

ods excel close;
```

```python
report = Report("Loans by region")
report.summary(
    loans,
    rows="REGION",
    columns="SEGMENT",
    values={"LOAN": "sum"},
    formats={"LOAN": "dollar14."},
    labels={"REGION": "Region", "SEGMENT": "Customer", "LOAN": "Amount"},
)
report
```

- **`rows` and `columns`** are the groups down the side and across the top.
- **`values`** says what to work out. Give a list for several, such as `{"LOAN": ["n", "sum", "mean"]}`.
- **Totals** come by themselves. `total=False` leaves them out, and `subtotals=True` adds a line after each group.
- **The numbers stay numbers.** The format only decides how they look.

Look at the first row. **Loans without a region are shown, as `Missing`.** PROC TABULATE leaves those rows out unless you add the option `missing`, and its totals are then too small. For SAS's numbers, use `missing=None`.

## Save it

The end of the file's name decides what it becomes:

```python
report.save("loans.xlsx")
report.save("loans.html")
```

Both files are beside this notebook. `.pdf`, `.pptx` and `.docx` work the same way.

## Add a chart

```sas
proc sgplot data=loans;
  vbar segment / response=loan stat=mean;
run;
```

```python
report = Report("Loans")
report.chart(loans, "column", x="SEGMENT", y="LOAN", statistic="mean", title="Average loan")
report
```

In Excel and PowerPoint, this is a chart of their own, which people can change. In the other formats it's a picture, with its numbers in a table.

## Several parts

A report can hold as many tables, charts and paragraphs as you like, in the order that you add them. In Excel, each one with a title gets its own sheet:

```python
report = Report("Loans, January 2026", footnotes=["Made-up data"])
report.text("Business customers are late most often, although their loans are the smallest on average.")
report.summary(loans, rows="SEGMENT", values={"LOAN": "sum", "LATE": "mean"}, count="Loans", title="By customer")
report.chart(loans, "bar", x="SEGMENT", y="LATE", statistic="mean", title="Share with a late payment")
report
```

## Your turn

The check compares the numbers and the headings of your report, and not its title.

**Exercise 11.1** Make a report with one table. Down the side are the segments. Show the number of loans under the heading `Loans`, and the sum and the mean of `LOAN`.

```python exercise 11.1
answer = Report("Loans by segment")
...
```

```hint 11.1
Call answer.summary with rows, values and count. For two statistics, values needs a list.
```

```python solution 11.1
import numpy as np
from statsforge_sas import lib
from statsforge_sas.report import Report

loans = lib("course")["loans"].read().replace("", np.nan)
answer = Report("Loans by segment")
answer.summary(loans, rows="SEGMENT", values={"LOAN": ["sum", "mean"]}, count="Loans")
```

```python wrong 11.1: The number of loans isn't there. Add count="Loans".
import numpy as np
from statsforge_sas import lib
from statsforge_sas.report import Report

loans = lib("course")["loans"].read().replace("", np.nan)
answer = Report("Loans by segment")
answer.summary(loans, rows="SEGMENT", values={"LOAN": ["sum", "mean"]})
```

**Exercise 11.2** Make the table that PROC TABULATE would give with `class region;` and `var loan;`: the sum of `LOAN` for each region and in total, without the loans that have no region.

```python exercise 11.2
answer = Report("Loans by region, as in SAS")
...
```

```hint 11.2
One option of summary says what to call the missing group. With None, those rows are left out, also from the total.
```

```python solution 11.2
import numpy as np
from statsforge_sas import lib
from statsforge_sas.report import Report

loans = lib("course")["loans"].read().replace("", np.nan)
answer = Report("Loans by region, as in SAS")
answer.summary(loans, rows="REGION", values={"LOAN": "sum"}, missing=None)
```

```python wrong 11.2: The loans without a region are still there, and in the total. Add missing=None.
import numpy as np
from statsforge_sas import lib
from statsforge_sas.report import Report

loans = lib("course")["loans"].read().replace("", np.nan)
answer = Report("Loans by region, as in SAS")
answer.summary(loans, rows="REGION", values={"LOAN": "sum"})
```

**Exercise 11.3** Make a report with one column chart: the average interest rate, `RATE`, for each segment.

```python exercise 11.3
answer = Report("Rates")
...
```

```hint 11.3
It's the chart above with another column. Without statistic="mean", a chart adds the values up, and a sum of rates means nothing.
```

```python solution 11.3
import numpy as np
from statsforge_sas import lib
from statsforge_sas.report import Report

loans = lib("course")["loans"].read().replace("", np.nan)
answer = Report("Rates")
answer.chart(loans, "column", x="SEGMENT", y="RATE", statistic="mean")
```

```python wrong 11.3: Your chart adds up the rates, which means nothing. Add statistic="mean".
import numpy as np
from statsforge_sas import lib
from statsforge_sas.report import Report

loans = lib("course")["loans"].read().replace("", np.nan)
answer = Report("Rates")
answer.chart(loans, "column", x="SEGMENT", y="RATE")
```

## Go deeper (optional)

**A mean of means is rarely right.** The last line of a summary is worked out from all the rows, and not from the lines above it. If you average the averages yourself, small groups count as much as large ones.

**Formats decide the groups, as in SAS.** Group dates by quarter with `formats={"PAID": "yyq6."}`, or scores by a format of your own from lesson 6.

**Your company's look.** `save_style` keeps a color, a logo, a footnote and a PowerPoint template for your whole team. [Make reports](https://github.com/millsks/statsforge/blob/main/docs/guides/reports.md) shows how.

**Results of procedures go in too.** `report.add(proc.means(...))` puts a result from lesson 9 in your report, with its tables.

**Share a report** with people who don't open notebooks by [publishing a page](https://github.com/millsks/statsforge/blob/main/docs/guides/published-pages.md), or let them choose what it shows with [a form](https://github.com/millsks/statsforge/blob/main/docs/guides/forms.md).

**Next:** regressions.
