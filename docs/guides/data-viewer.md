# Look at data

The data viewer shows a team's tables in JupyterLab, without any code. Click the table icon on the left to see the libraries your team can use. Click a library to list its tables, and a table to open it. To find one by its name, its columns or what someone wrote about it, [type in the search field](catalog.md).

It works for SAS files, database tables and object storage.

## What you see

- **The first 500 rows,** with **Show more rows** below them for up to 5,000. Very wide tables show fewer.
- **What the table is,** who owns it and how sensitive it is, if your team has [described it](catalog.md).
- **Descriptions or labels** under the column names, from your team, from SAS or from the comments in the database. Rest the pointer on a column to see its format and type.
- **The same values that Python gives you.** Coded values show the words from your [formats](formats.md), and dates look like `2026-01-31`. A dot is a missing number or date, and an empty cell is missing text.

The viewer can't change a table, only what is written about it.

## Filter

Choose a column and a condition, type a value, and click **Add filter**. A row has to match every filter. Click a filter to remove it.

Upper and lower case matter in text. In SAS files, filters look for what the viewer shows, so use `Eastern` and not `EAST` if a format changes it.

In a large SAS file, a search stops after 30 seconds and says how many rows it looked at. A [faster copy](read-sas-files.md#make-large-files-fast) of the file helps.

## Summarize and chart

Click **Analyze** to [summarize, count or chart](analyze.md) the rows that match your filters, without writing code.

## Go on in Python

**Copy Python** copies the code that reads the same rows, with your filters. Paste it into a notebook cell. The code reads every row that matches, not only the ones on the screen.

## Who sees what

Database tables come through the data gateway, as they do in a notebook. [Data rules](data-rules.md) apply, a note says when you see only part of a table, and each read is in the audit log.

## How it works

The browser part is `packages/sas-compat/jupyter/data-viewer`, and `viewer.py` does the reading. Each request runs in its own process, so a damaged file can't stop JupyterLab. Requests that take longer than two minutes are stopped.
