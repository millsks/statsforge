# Make reports

Describe a report once, then save it as Excel, HTML, PDF, PowerPoint or Word.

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
report.save("activity.pdf")
report.save("activity.pptx")
report.save("activity.docx")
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

For statistics, tests and models, add a [SAS-style procedure](procedures.md) with `report.add(result)`.

## Add a chart

```python
report.chart(
    table,
    "bar",
    x="region",
    y="amount",
    by="segment",
    title="Amount by region",
    formats={"amount": "dollar14."},
    labels={"amount": "Amount", "region": "Region"},
)
```

| Kind | Good for |
| --- | --- |
| `column` | Comparing a few groups |
| `bar` | Groups with long names, because it lies on its side |
| `line` | Change over time. Dates are spaced by the calendar. |
| `pie` | Shares of a whole, with up to eight parts |
| `scatter` | How two numbers relate. It shows every row. |
| `histogram` | How the values of one column are spread. Give only `x`. |
| `box` | Comparing the spread of `y` between groups in `x` |

- **Charts add up the data themselves.** Use `statistic="mean"` or any other from `summary`, or leave out `y` to count rows.
- **`by` splits a chart into colors,** and `stacked=True` puts them on top of each other. A chart can have up to eight.
- **`largest_first=True`** orders the groups by size.
- **In Excel, a chart is one of Excel's own.** Its numbers are on the sheet **Chart data**. Change one, and the chart follows.
- **A histogram or box plot is a picture in every format,** because Excel and PowerPoint can't draw them everywhere.
- **In PowerPoint, a chart is one of PowerPoint's own.** Right-click it and choose **Edit Data** to see or change its numbers.
- **In HTML, PDF and Word, a chart is a picture.** Its numbers are in a table: below the chart in HTML, and at the end in PDF and Word.

Each chart gets a short description for people who can't see it, with the highest and lowest values. Write your own with `description="..."` if the point is something else.

To use your company's colors, set `chart_colors=["#...", "#..."]` in the [style](#use-your-teams-style). Give as many as your charts use, or the usual ones are used instead. Those were picked so that people with color blindness can tell neighbors apart. A chart with one color uses the style's main color.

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

## What you get in PDF

- **The same look as HTML,** with the title and page number at the bottom of each page.
- **Long tables repeat their headings** on each page, and say again which group they're in.
- **Wide tables get smaller text, or their own page turned sideways.** One that still doesn't fit stops with a message.
- **Up to 20,000 cells,** which is about 60 pages. Save more rows than that as Excel.
- **US Letter paper.** Use `paper="A4"` in the [style](#use-your-teams-style) for A4. This is for Word too.

A PDF uses the style's font only if the computer that makes it has that font. A session often doesn't have fonts from Microsoft, such as Calibri, and uses a similar one.

## What you get in Word

- **Tables that people can change,** with headings that repeat on each page. The numbers in them are text.
- **Real headings,** so the navigation pane and a table of contents work.
- **Page numbers,** and wide tables on a page turned sideways, as in PDF. The limits on size are the same too.
- **Groups of more than 25 rows say their name on every row,** because Word can't repeat it at the top of a page.

Company templates work for PowerPoint only. Word uses the style's logo, color and font.

## What you get in PowerPoint

- **A title slide, then one slide for each table and chart.** Paragraphs that follow each other share a slide.
- **Tables and charts that people can change,** not pictures. The numbers in a table are text, as they are in any PowerPoint table.
- **Long tables go on to the next slides,** with their headings and group names again.
- **A table that needs more than 10 slides stops with a message.** So does one that is too wide to read. Show a summary instead, and save all the rows as Excel.
- **Footnotes are on every slide** with a table or chart.

### Use your company's template

```python
from statsforge_sas.report import Style, save_style

save_style(Style(template="our-template.pptx"))
```

Saving a style replaces the team's earlier one, so give everything that you want in it at once.

Slides then use the template's colors, fonts, layouts and footer. Its sample slides are left out. A `.potx` file works too.

Statsforge picks the layouts for the title slide and for the other slides. If it picks the wrong ones, give their names as PowerPoint shows them under **Home > Layout**:

```python
save_style(Style(template="our-template.pptx", title_layout="Cover", content_layout="Title Only"))
```

With a template, `color`, `font`, `logo` and `chart_colors` still decide how the other formats look, but not PowerPoint. The template needs its own logo.

Reports without a template open well in PowerPoint for Mac. Templates were tried only in LibreOffice, with ones made for the purpose. Look through the slides the first time you use yours.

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

This saves the style and copies of the logo and [template](#use-your-companys-template) in the team folder, and every new report uses it. Use `Report(..., style=Style(...))` for one report that looks different. `logo_text` is read aloud to people who can't see the logo.

Text on the color is black or white, whichever is easier to read.

## Accessibility

HTML reports have real headings for rows and columns, a title, and a description for the logo. Charts have a description and a table of their numbers. Word documents have real headings, every slide has a title, and tables and charts have descriptions. An automatic check with axe found no problems in the HTML. PDF reports have tags for screen readers, and pass [veraPDF](https://verapdf.org)'s check of the PDF/UA-1 standard. Nobody has tried them with a screen reader yet.

## Find out how a report was made

Each file has a number in its properties, and `history("team/alerts.xlsx")` shows what it was made from. See [how a result was made](history.md).

## Before you replace a SAS report

The numbers follow SAS's documented rules, but [compare them with the original](compare-with-sas.md) before anyone relies on them. The layout won't be identical.
