# Retire SAS programs

Moving hundreds of SAS programs takes a long time, and for a while both versions run. Statsforge keeps a list of them for each team. It shows who converts each program, whether the results match, who approved the switch, and when the SAS version can be turned off.

Open **SAS programs** at the top of any Statsforge page. Everyone on the team sees its list. [Administrators](platform-page.md) see how far every team is.

## The steps

| State | Meaning | Who moves it on |
| --- | --- | --- |
| Not started | On the list | A member |
| Converting | Someone writes the Python version | A member |
| Side by side | Both versions run, and SAS is still in charge | A member. It needs an owner first. |
| Waiting for approval | Enough cycles in a row match | A member asks |
| Switched | Python is in charge. SAS can still be used to go back. | Someone who hasn't worked on it approves |
| Retired | The SAS version is turned off | A member says where everything is kept |
| Not needed | Nobody uses it, so it isn't converted | A member says why |

## 1. Make the list

[Scan your programs](scan-sas-programs.md), and add the result in a notebook:

```python
from statsforge_sas import programs

programs.add("scan.csv")
```

Add a new scan whenever programs change. It updates what the scanner knows and leaves the rest alone.

**Find out first which programs nobody needs.** Ask the people who get the reports, and look at the scheduler's history. For those, use `programs.drop("old.sas", "Nobody has opened its report for two years")`.

## 2. Convert one, and run both

[A draft](draft-python.md) gives you a first version, and a test that compares it with SAS.

```python
programs.change("monthly.sas", owner="ana", state="converting")
```

When the [Python version](convert-sas-programs.md) is ready:

```python
programs.change("monthly.sas", python="team/monthly.ipynb", state="side by side")
```

From here on, comparisons count.

## 3. Compare each cycle

Let the SAS version save its result as a dataset, as before. Then [compare](compare-with-sas.md) it:

```python
from statsforge_sas import compare

result = compare(totals, "monthly_totals.sas7bdat", key="REGION")
programs.add_check("monthly.sas", result, cycle="2026-12")
```

- **A cycle is one time that the program is due,** such as a month-end. A [scheduled job](jobs.md) can do the comparison. It uses the day that the run was due, if you name no cycle.
- **Three cycles in a row have to match.** One that doesn't starts the count again. If you correct the Python version and compare that cycle again, the new result counts, and both stay in the list.
- **If a program makes several tables,** give each a name with `output="totals"`. All of them have to match in every cycle.
- **The evidence holds no data.** It has the names of columns, counts, and the fingerprint of the SAS file. Values and keys stay out.
- **Compare with the SAS file itself.** If you give `compare` a table instead, nobody can tell later where it came from, and the page warns whoever approves it.

To ask for more or fewer cycles, an administrator changes this for everyone, an organization or a team:

```toml
[organizations.retail-banking.teams.fraud-analytics]
matching_cycles = 6
```

## 4. Get it approved

```python
programs.ask("monthly.sas")
```

A second person opens the program's page, looks at the comparisons and decides there. It can't be its owner, a former owner, or anyone who compared it, changed it or asked. The approval keeps the numbers of the comparisons that it's based on.

If a comparison fails before that, the approval isn't possible any more.

## 5. Switch

1. **Tell the people** who use the result, and when it happens.
2. **Give the Python version the SAS version's place,** such as its schedule, its folder and its readers.
3. **Turn off the SAS version's schedule,** and don't delete anything yet.
4. **Go on comparing for a while,** if SAS can still run. The page warns you if a cycle doesn't match.

### Go back

If the Python version is wrong, turn the SAS schedule on again, and say so:

```python
programs.go_back("monthly.sas", "January's total was too high")
```

The program runs side by side again, and needs new cycles and a new approval. Practice this once with a program that matters little.

## 6. Retire the SAS version

SAS files outlive the SAS license, so make sure that everything stays readable before it ends:

| Keep | How |
| --- | --- |
| The program and its macros | In Git. They are text. |
| Its logs | As text, for as long as your record rules say |
| Its data files | Copy what you have to keep to Parquet or a database, and [compare the copy](compare-with-sas.md) with the original. Statsforge [reads `.sas7bdat` files](read-sas-files.md) without SAS. |
| Formats | Save them as [team formats](formats.md). Without them, codes in the data lose their meaning. |
| Files that Statsforge can't read, such as encrypted datasets, catalogs with compiled macros, and item stores | Export them **while you still have SAS** |

Ask your records team how long each has to stay. Then:

```python
programs.retire(
    "monthly.sas", kept="Git: sas-archive. Data: warehouse.archive_monthly. Logs: records share, until 2033"
)
```

**Before you give up a license,** look for programs in every team's list that aren't retired or dropped, and for programs that no list has. The scanner can't see Enterprise Guide projects or code that people keep on their own computers.

## The list in other places

```python
programs.all_programs().to_csv("programs.csv")  # a file
programs.look("monthly.sas").checks  # every comparison
programs.look("monthly.sas").log  # who did what

from statsforge_sas import pages

pages.publish("sas-progress", programs.all_programs(), title="SAS programs")  # for people without a session
```

The list is in the hub's database, in the tables that start with `statsforge_program`. [Back it up](backup.md), because it holds your approvals. The [audit records](audit.md) have every step as well.
