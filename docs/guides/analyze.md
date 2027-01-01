# Analyze without code

Summarize, count or chart a table by filling in a form in JupyterLab. Every result comes with the Python that made it, so you can check it, change it or learn from it.

It works for SAS files, database tables and object storage.

## Try it

1. Click the table icon on the left, and open a table. This is the [data viewer](data-viewer.md).
2. Click **Analyze** at the top.
3. Choose a task and its columns.
4. Click **Run**.

To leave out rows, add a filter above the form, as you would for looking at rows. It counts for both.

## The tasks

| Task | Like this in SAS | What you get |
| --- | --- | --- |
| Summary statistics | PROC MEANS | Count, mean, spread, quartiles and others, for each group if you like |
| Count values | PROC FREQ | How often each value appears, or a table of two columns, with a chi-square test |
| Totals by group | PROC TABULATE | Sums, means or shares, down the side and across the top |
| Look at one column closely | PROC UNIVARIATE | Moments, quantiles, extreme values, a histogram and a box plot |
| Linear regression | PROC REG | Estimates, fit and the charts that SAS draws to check it |
| Logistic regression | PROC LOGISTIC | Estimates, odds ratios and a ROC curve, for an outcome with two values |
| List rows | PROC PRINT | The first 200 rows with the columns you choose, sorted if you like |
| Chart | PROC SGPLOT | Column, bar, line, pie, scatter, histogram or box |

The results are those of the [procedures](procedures.md) and [reports](reports.md) that notebooks use. Nobody has compared the procedures with SAS on real data yet, so [check your own](compare-with-sas.md) before you rely on them.

**For a logistic regression,** you always say which value to predict. SAS takes the first one unless told, which is easy to overlook. Text columns count as groups. If a number is a code, such as a branch number, choose it under **Codes, not amounts** too. [Use SAS-style procedures](procedures.md) explains both regressions.

## Add columns from another table

A task can use columns from up to five other tables, like a join in PROC SQL or a merge in a DATA step. They can be in any of your team's libraries, so a SAS file can be joined with a database table.

1. Click **Add columns from another table**, above the fields of the task.
2. Choose its library and the table.
3. Say how rows match, such as `CUSTOMER` in your table and `ID` in the other. Both columns have to hold the same kind of value. Choose **Match another column too** if it takes more than one.
4. Choose what to keep: every row of your table, or only the rows that have a match.

Its columns are then in the lists of every task. If your table already has a column with the same name, the other one gets the name of its table too, such as `REGION_customers`.

**Check two things when it has run:**

- **How many rows found a match,** above the result. If it's far fewer than you expect, look at how the two columns are written. `00123` doesn't match `123`, and upper and lower case matter.
- **A warning that rows match more than once.** If a customer is in the other table twice, each of that customer's rows appears twice, and totals count them twice. Use a table with one row for each customer, or match another column too.

The filters above the form are for your own table. As in SAS, rows where the matching column is missing match each other.

## Keep a result

- **Open in a notebook** makes a new notebook with the code in it. Run it, change it and save it there.
- **Copy Python** copies the code, for a notebook that you already have.

From a notebook you can also save the result [as Excel, PowerPoint, Word or PDF](reports.md), or [run it on a schedule](jobs.md). Without a notebook, the result is gone when you close the table. You can [save the task](#save-a-task-and-run-it-again) instead, and run it again.

## Save a task and run it again

1. Fill in the form, and click **Save this task**.
2. Give it a name. Tick **Share it with the team** if others should have it too.
3. Later, click it under **Saved tasks** in the panel on the left. The table opens, and the task runs on the data as it is now.

**For another table,** such as next month's, open that table, click **Analyze** and choose the task under **Saved tasks**. Columns are found by name, and upper and lower case don't matter. If one isn't there, or doesn't hold numbers where the task needs them, a message names it and nothing runs until you have looked.

**To change one,** choose it, change the form or the filters, and save it again. **Delete** is next to the save button.

The filters and the joined tables are saved with the task. A result isn't, so save that from a notebook. Saved tasks run when someone clicks them. To run one on a schedule, open it in a notebook and [make a job](jobs.md).

**Who can use it:** your own tasks are only yours, and show only in sessions for the team you made them in. Everyone on the team can run shared ones, and members can also change or delete them. A shared task gives nobody access to data: each person's own access decides what it finds.

## What it reads

A task reads every row that matches your filters, and not only the rows on the screen. It reads only the columns that it needs.

- **Large tables:** a task stops with a message if it needs more memory than your session has left, or takes more than five minutes. Use a notebook for those, and [work from disk](large-tables.md).
- **Access:** database tables come through the data gateway, as they do in a notebook. [Data rules](data-rules.md) apply, a note says when you see only part of a table, and each read is in the audit log.

## What it can't do yet

It can't filter the other tables in a join, save a result as a new table, or save the predictions of a model. [Issue 47](https://github.com/millsks/statsforge/issues/47) has what comes next. You can do all of these in a notebook.

To let other people run a report with their own choices, publish a [form](forms.md).

## How it works

`tasks.py` in `packages/sas-compat` lists the tasks and the fields of each form. The browser draws the forms from that list and sends back only the choices. They are checked against the table, turned into Python, and run in a process of their own. The code on the screen is exactly what ran.

Saved tasks are small JSON files in `saved-tasks`, in the team folder or in your home folder, where each team has a folder of its own. You can copy them or keep them in Git. They hold choices and never code. So running a colleague's task can't run anything but the tasks on this page.

To add a task, add it to `TASKS` with a function that writes its code, and add an example to `EACH` in `tests/test_tasks.py`. The browser part doesn't change.
