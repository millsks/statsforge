# Learn Statsforge

A hands-on course for people who know SAS and are new to Python. It runs inside JupyterLab, with made-up data, so nobody can break anything.

## Start

1. Click the graduation cap on the left.
2. Choose a lesson. It opens as a notebook in your own files, in the folder `statsforge-course`.
3. Run the cells from the top with **Shift+Enter**, and do the exercises.

Each exercise is checked at once. If an answer isn't right, the message says what is different, and explains the usual mistakes. `hint("2.1")` helps, and `solution("2.1")` shows one way to do it. The panel shows what you have finished.

**Start over** gives you a fresh copy of a lesson. Yours stays beside it.

## The lessons

| Path | Lessons | Time |
| --- | --- | --- |
| **If you work in menus** | Look at a table, summarize and chart, join two tables and save the task | 40 minutes |
| **Novice** | Your first notebook, libraries and SAS files, rows and columns, when something goes wrong, and a practice program | 90 minutes |
| **Intermediate** | New columns and missing values, dates and formats, sorting and joining, PROC SQL, summaries, and a practice program | 2¼ hours |
| **Advanced** | Macros, reports, regressions, a whole program with a comparison, and a practice program | 2 hours |

The menu path needs no code. Its steps use the [data viewer](data-viewer.md) and [forms that write Python](analyze.md).

After Intermediate, people can convert most everyday SAS programs. After Advanced, they can show that a converted program is right. The last level, Pro, is being written. It'll cover projects, packages, Git and scheduled jobs. Until then, the [conversion guide](convert-sas-programs.md) shows common SAS code beside Python.

## The made-up data

Opening a lesson adds the library `course`, which only you see. It has accounts, payments and loans of a bank that doesn't exist. Two tables stand in for SAS output. They were worked out separately by SAS's rules, and not by SAS. To remove it, delete the folder `statsforge-course` from your files. That deletes your notebooks and progress too.

If your team already has a library called `course`, the lessons can't use that name. Ask your administrator to choose another name for the team's library.

## Nobody is watching

What you finish is saved only in your own files, in `statsforge-course/progress.json`. Your team and your administrator don't get a report.

## Change or add a lesson

Each lesson is a Markdown file in `packages/sas-compat/src/statsforge_sas/course/lessons`. The note at the top of `reading.py` says how to write exercises, hints, solutions and usual mistakes. The menu path is in `menus.toml`.

A test runs every cell, solves every exercise, and checks that each usual mistake gets its own message. Say nothing in a lesson that a test or the guides don't back up. If SAS users try a lesson and get stuck, please [tell us where](https://github.com/millsks/statsforge/issues/72).
