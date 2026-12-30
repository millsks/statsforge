# Use SAS formats

A format changes how a value looks, not the value. Use formats last, on the table you're about to show or export.

```python
from statsforge_sas import formats as fm
```

**These haven't been checked against SAS itself yet.** They follow the SAS documentation. If you have SAS, [you can help check them](../../packages/sas-compat/sas-checks/README.md).

## Show a table

```python
fm.format_table(
    totals,
    {"region": "$region.", "amount": "dollar14.2", "share": "percent8.1"},
    labels={"region": "Region", "amount": "Total amount"},
)
```

You get a copy with text in place of the values, and descriptions as headings. The original table doesn't change, so keep working with that one.

Tables from a SAS file bring their own formats and descriptions:

```python
accounts = lib("risk")["accounts"]
fm.format_table(accounts.read(), accounts.formats, accounts.labels)
```

If a format isn't available, that column stays as it is and you get a warning.

## Put words in place of values

This does the same as a `VALUE` statement in PROC FORMAT:

```python
band = fm.value_format(
    "score_band",
    {
        ".A": "Refused",
        ".": "Unknown",
        "low -< 600": "Below 600",
        "600 -< 720": "600 to 719",
        "720 - high": "720 and above",
    },
)
scores["band"] = band(scores["score"])
scores.groupby("band").size()
```

| To write | Use |
| --- | --- |
| One value, or several | `5`, or `"1, 2, 5"` |
| A range | `"600 - 720"`, `"low - 0"`, `"720 - high"` |
| A range without one of its ends | `"600 -< 720"` leaves out 720, and `"600 <- 720"` leaves out 600 |
| Missing values | `"."`, or `".A"` for a special one |
| Text | A `$` before the format's name, and the exact text as the key |
| A range of text | `("A", "M")` |
| Everything else | `other="Unknown"`, which includes missing values without a label |

- **Groups and charts keep the order of the values,** not of the alphabet.
- **A value without a label is shown as it is.** Missing values stay missing, unless the format has a label for them.
- **Special missing values need a second column.** Read the file with `special_missing=True`, then use `band(t["score"], t["score_missing"])`.

## Share formats with your team

```python
fm.save_format(band)
fm.team_formats()
```

This saves the format as a small file in the `formats` folder of the team folder. After that, everyone on the team can use it by name, as in `fm.put(t["score"], "score_band.")`. Readers can use formats but not save them.

**SAS files use them too.** When a column in a SAS file has a format of the same name, reading the file shows the labels, if every value has one. Use `read(labels=False)` for the stored values. To change a saved format, use `save_format(band, replace=True)`.

## Bring formats from SAS

Statsforge can't read ranges, such as `600 - 720`, from a `formats.sas7bcat` file. PROC FORMAT can write them to a dataset instead. Run this in SAS:

```sas
proc format library=risk.formats cntlout=risk.format_list;
run;
```

Then, in Python:

```python
found = fm.formats_from_cntlout(lib("risk")["format_list"])
for made in found.values():
    fm.save_format(made)
```

Picture formats, informats and formats that give a value several labels are left out, with a warning that names them.

## SAS's own formats

`fm.put(t["amount"], "dollar14.2")` does the same as PUT. These work:

| Kind | Formats |
| --- | --- |
| Numbers | `w.d`, `BEST`, `COMMA`, `COMMAX`, `DOLLAR`, `DOLLARX`, `PERCENT`, `PERCENTN`, `PVALUE`, `NEGPAREN`, `Z` |
| Dates | `DATE`, `MMDDYY`, `DDMMYY`, `YYMMDD`, `MONYY`, `YYMM`, `YYQ`, `YEAR`, `MONTH`, `DAY`, `QTR`, `WEEKDAY`, `MONNAME`, `DOWNAME`, `WORDDATE`, `WORDDATX`, `WEEKDATE`, `WEEKDATX`, `JULIAN`, `E8601DA`, `B8601DA` |
| Dates with times, and times | `DATETIME`, `DTDATE`, `E8601DT`, `TIME`, `TOD`, `HHMM` |
| Text | `$w.`, `$CHAR`, `$UPCASE` |

Date formats work with the usual widths only. Any other format or width gives an error, not a guess.

Three things differ from SAS on purpose:

- **No spaces for lining up.** `put` gives `9:05`, where SAS gives a space first.
- **Numbers that are too wide are shown whole.** SAS drops commas or decimals to fit, or prints stars.
- **Missing values stay missing.** SAS shows a period.

Halves are rounded away from zero, as in SAS. So `2.5` becomes `3`, where Python's own rounding gives `2`.
