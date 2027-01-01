# Find and describe data

The catalog helps people find a table when they don't know its name, and understand what is in it.

## Search

**In JupyterLab,** click the table icon on the left and type in **Search tables and columns**. Click a result to open it in the [data viewer](data-viewer.md).

**In a notebook:**

```python
from statsforge_sas import catalog

catalog.search("customer region")
catalog.look("warehouse.alerts")
```

A search looks at the names of libraries, tables and columns, at labels from SAS, at comments in the database, and at what your team has written. Every word has to be somewhere, and capital letters don't matter. It doesn't look at the data itself.

It covers the libraries of the team that your session is for. For another team's data, start a session for that team.

## Describe

Anyone who can change the team's data can describe it. Everyone on the team sees it.

- **In the data viewer,** open a table and click **Describe**. You can say what it is, who owns it, and how sensitive it is.
- **In a notebook,** you can describe columns too:

```python
catalog.describe(
    "warehouse.alerts",
    "Possible fraud, one row for each alert. New every morning.",
    owner="Fraud Analytics",
    sensitivity="Confidential",
    columns={
        "amount": "In US dollars",
        "account": {"description": "The customer's account", "sensitivity": "Restricted"},
    },
)
```

What your team writes comes before a label from SAS or the database, and changes neither of them. An empty text removes it.

**A sensitivity label is information.** It doesn't stop anyone from reading the data. [Data rules](data-rules.md) do that.

## Many at once, or from another catalog

```python
catalog.save("catalog.csv", "warehouse")  # a line for each table and column
catalog.load("catalog.csv")  # after someone has filled it in
```

If your company has a catalog, such as Collibra or Alation, export from it, name the columns `library`, `table`, `column`, `description`, `owner` and `sensitivity`, and load that file. A [scheduled job](jobs.md) can do it every night. Statsforge doesn't connect to those catalogs itself.

## Who sees what

People find only what they could open anyway:

- **Another team's libraries** never show, and nothing says that they exist.
- **A column that a [data rule](data-rules.md) hides** doesn't show either, nor what someone wrote about it. A table with nothing left to see isn't in the results.
- **Names come from the data itself, each time,** with your own access. Statsforge keeps no central list of them that could show too much.

Don't write a secret into a description. Everyone on the team who may see the table or column can read it.

## For administrators

Your company may have its own words for how sensitive data is. The usual ones are Public, Internal, Confidential and Restricted:

```toml
[catalog]
sensitivity = ["Public", "Internal", "Confidential", "Highly confidential"]
```

What teams write is in the hub's database, in the table `statsforge_catalog`. [Back it up](backup.md) with the rest. The [audit records](audit.md) say who changed what.

## When there are many files

The first search has to read the start of each SAS file. That stops after 45 seconds and says so. Search again to go on from there. After that, only new and changed files are read.
