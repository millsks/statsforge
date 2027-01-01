# Read SAS files

An administrator connects each team's SAS folder as a [library](../../README.md#run-it). Then anyone on the team can open its files by name:

```python
from statsforge_sas import lib

accounts = lib("risk")["accounts"].read()
```

Names ignore capital letters, as in SAS. Files are only read, never changed.

Everyone on the team can read everything in these files. To hide some rows or columns, load the data into PostgreSQL and use [data rules](data-rules.md).

| Option | What it does |
| --- | --- |
| `columns=["ID", "BALANCE"]` | Reads only these columns, in this order. This is faster for wide files. |
| `labels=False` | Keeps stored values instead of their labels |
| `encoding="windows-1252"` | Reads text correctly when the file is marked with the wrong encoding |
| `special_missing=True` | Keeps [special missing values](#missing-values) in columns of their own |
| `original=True` | Reads the SAS file even if there is a [faster copy](#make-large-files-fast) |

Use `.head()` for the first few rows, and `.labels` for the column descriptions.

## Make large files fast

Reading a large SAS file takes a while every time. Convert it once:

```python
trades = lib("risk")["trades"]
trades.convert()
trades.read(columns=["REGION", "AMOUNT"])  # uses the copy
```

This keeps a Parquet copy in the team folder, and everyone on the team uses it from then on. Dates, labels and column descriptions are the same as before. In a test with 5 million rows and 16 columns:

| | SAS file | Copy |
| --- | --- | --- |
| Read two columns | 7.2 seconds | 0.1 seconds |
| Read everything | 13.6 seconds | 1.6 seconds |
| Convert, once | | 33 seconds |

- **When the SAS file changes,** the next read makes a new copy, so that one read is slow. You can leave `convert()` in a notebook, because it does nothing if the copy is up to date.
- **Files that are too large for memory** can still be converted. Then read only the columns you need, or [work from disk](large-tables.md).
- **Readers** use copies but can't make them. If the SAS file has changed since, their reads use the SAS file until a member reads it or converts it again.
- **A file marked with the wrong encoding** can be converted with the right one: `convert(encoding="windows-1252")`. Later reads don't have to repeat it.

`trades.remove_copy()` deletes the copy. The SAS file is never touched.

Copies are in the hidden folder `.sas-copies` in the team folder, and count toward its size. They stay there if the team loses access to the SAS drive, so an administrator should delete them then. Members can write to the team folder, so a copy is only as trustworthy as the team. When that matters, read the SAS file itself with `read(original=True)`. [Comparing with SAS](compare-with-sas.md) always does.

## What can be read

| Kind of file | Supported |
| --- | --- |
| Datasets (`.sas7bdat`) from SAS 7 and later, on Windows or Unix | Yes |
| Transport files (`.xpt`), versions 5 and 8 | Yes |
| Compressed datasets, with `COMPRESS=CHAR` or `COMPRESS=BINARY` | Yes |
| Datasets with deleted rows | Yes. Deleted rows stay deleted. |
| Text in UTF-8, Windows, ISO, Mac and most Asian encodings | Yes |
| Text in Mac Hebrew, Mac Thai, `pc942` or `pc1381` | Only plain English letters |
| Format catalogs (`formats.sas7bcat`) that list single values | Yes |
| Format catalogs with ranges, such as `600 - 720` | Not directly. [Bring them in from PROC FORMAT](formats.md#bring-formats-from-sas). |
| Encrypted datasets | No. Save a copy without encryption. |
| Views, `PROC CPORT` files and version 6 datasets | No. The message says how to convert them. |

There was no encrypted file to test with, so its message may be less clear than the others.

## Dates and times

SAS stores dates as numbers, and a format says how to show them. Any SAS date format becomes a date here, even one that shows only part of it. A column with `MONYY7.` shows `JAN2026` in SAS and holds a full date.

| SAS format | What you get |
| --- | --- |
| Dates, such as `DATE9.` and `MONYY7.` | Dates |
| Dates with times, such as `DATETIME20.` and `DTDATE9.` | Dates with times |
| Times, such as `TIME8.` | Times of day. If any value is negative or 24 hours or more, the whole column becomes lengths of time. |

If a column's numbers can't be dates, they stay as numbers and you see a warning.

## Labels

If the folder has a `formats.sas7bcat` file, coded values are replaced with their labels, such as `1` with `Male`. This happens only when every value in the column has a label. Otherwise the column keeps its stored values, so labels and numbers are never mixed.

[Formats that your team saved](formats.md#share-formats-with-your-team) fill in for columns that the catalog doesn't cover.

## Missing values

Special missing values, `.A` to `.Z` and `._`, become ordinary missing values, and a warning names the columns. To keep them, use `read(special_missing=True)`. For a column `score`, that adds a column `score_missing` with the letter.

Transport files (`.xpt`) lose the difference without a warning.

## If a file can't be read

The message says what to do. Two problems need extra care:

- **A transport file that was cut short.** These files don't say how many rows they have. Most damaged copies are caught, but not all, so check the row count of an important file.
- **Wrong letters in names or places.** The file may be marked with the wrong encoding. Try `encoding="windows-1252"` or `encoding="utf-8"`.

## How this was tested

Over 200 public SAS files were read with two separate programs, and the values were compared. Every difference was explained. Small examples of each kind are in `packages/sas-compat/tests/data`, and run with the other tests.
