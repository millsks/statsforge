# Make reports

Describe a report once, then save it as Excel or HTML. PDF, Word, PowerPoint and charts are planned, in [issue 46](https://github.com/millsks/statsforge/issues/46).

```python
from statsforge_sas.report import Report

report = Report("Customer activity, 2026", "Made-up data", footnotes=["Amounts include deposits and payments."])
report.summary(
    table,
    rows=["region", "segment"],
    values={"amount": ["sum", "mean"], "flagged": "sum"},
    subtotals=True,
    title="By region",
    formats={"amount": "dollar14.2"},
    labels={"region": "Region", "segment": "Customer type", ("amount", "mean"): "Average"},
)
report
```

The last line shows the report in the notebook. To save it:

```python
report.save("activity.xlsx")
report.save("activity.html")
```

[A complete example](../../examples/reports/customer_report.py) rebuilds one of the example SAS programs.

## Add up groups

`summary` does what PROC REPORT and PROC TABULATE are mostly used for.

| Option | What it does |
| --- | --- |
| `rows` | Groups down the side |
| `columns` | Groups across the top |
| `values` | What to work out for each column: `sum`, `mean`, `median`, `min`, `max`, `std`, `n` or `percent` |
| `count` | A heading for a column with the number of rows |
| `subtotals` | A line after each group |
| `total` | A last line for everything, and a last column if you use `columns`. On unless you turn it off. |
| `missing` | What to call the group whose value is missing. `None` leaves those rows out. |

- **Totals come from the data, not from other totals.** A mean on the last line is the mean of all rows.
- **`percent` is a share of the whole table's sum.**
- **Formats decide the groups, as in SAS.** With `formats={"opened": "yyq6."}`, dates are grouped by quarter. [Value formats](formats.md#put-words-in-place-of-values) work too, and groups keep the order of the values.
- **Missing groups are shown.** SAS leaves those rows out unless you ask for them, which is easy to overlook. Use `missing=None` for the same totals as SAS.

## Show rows as they are

```python
report.table(table, ["region", "opened", "amount"], formats={"opened": "date9."}, totals="amount")
```

`totals` adds a last line for those columns. `report.text("...")` adds a paragraph.

## What you get in Excel

- **Real numbers and dates,** which people can add up, sort and filter. Formats become Excel's own.
- **One sheet for each table with a title.** To put several on one sheet, give them the same `sheet="Details"`.
- **Ready to print:** headings repeat on each page, and a wide table is turned sideways and fitted to the page.
- **Text stays text.** A value such as `=1+1` never becomes a formula, so data can't run anything in someone's workbook.

Some things look different, or go in as text:

| In your data | In Excel |
| --- | --- |
| Formats that Excel doesn't have, such as quarters | Text |
| Whole numbers of 16 digits or more, such as card numbers | Text, because Excel would change the last digits |
| Dates before March 1900 | Text |
| `DATE9.` | `31Jan2026`, not `31JAN2026` |
| Negative dollars | `-$5.00`. SAS and HTML show `$-5.00`. |

## Use your team's style

```python
from statsforge_sas.report import Style, save_style

save_style(
    Style(
        color="#1f3440",
        font="Calibri",
        logo="our-logo.png",
        logo_text="Name of the company",
        footnotes=["For internal use only."],
    )
)
```

This saves the style and a copy of the logo in the team folder, and every new report uses it. Use `Report(..., style=Style(...))` for one report that looks different. `logo_text` is read aloud to people who can't see the logo.

Text on the color is black or white, whichever is easier to read.

## Accessibility

HTML reports have real headings for rows and columns, a title, and a description for the logo. An automatic check with axe found no problems. Nobody has tried them with a screen reader yet.

## Before you replace a SAS report

The numbers follow SAS's documented rules, but [compare them with the original](compare-with-sas.md) before anyone relies on them. The layout won't be identical.
