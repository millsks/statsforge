# Publish results for people who don't write code

A published page is a finished report or a set of charts at an address that stays the same. Whoever may see it opens it in a browser. They need no notebook and no session.

```python
from statsforge_sas import lib, pages
from statsforge_sas.report import Report

alerts = lib("warehouse")["alerts"].read()
report = Report("Fraud alerts by region").summary(alerts, rows=["region"], values={"amount": "sum"})
pages.publish("alerts-by-region", report)
```

```
Fraud alerts by region: https://statsforge.example.com/hub/pages/retail-banking/fraud-analytics/alerts-by-region
Opens for your team.
```

People can sort, zoom and hover where the page offers that. No Python runs for them, so they see the data as it was when the page was published. The top of the page says when that was. If people need answers to questions of their own, publish a [form](forms.md) or a [live app](live-apps.md).

## What you can publish

| What | Example |
| --- | --- |
| A [report](reports.md) | `pages.publish("alerts", report)` |
| A table | `pages.publish("alerts", table, title="Alerts today")` |
| A chart from Plotly or Altair | `pages.publish("alerts", chart)` |
| A Panel layout with several charts | `pages.publish("alerts", pn.Column("# Alerts", chart, other))` |
| Your own page | `pages.publish("alerts", "alerts.html")` |

- **Everything has to be in the page itself.** Readers' browsers load nothing from other addresses, so `publish` refuses a page that needs it. Reports and charts already hold everything.
- **Panel's sliders and menus work** if they have few values, because Panel saves a result for each one.
- **Links to other sites don't open,** because a page is [sealed off](#why-a-page-is-safe-to-open). Write the address as text, so that people can copy it.
- **A page can have up to 20 MB** compressed, and a team up to 200 pages.

## Who can open it

| | A new page | After `pages.share("alerts-by-region")` |
| --- | --- | --- |
| The team, including readers | Yes | Yes |
| Someone else with the team's `viewer` claim | No | Yes |
| Anyone else | No | No |

So it takes two things for someone outside the team: the team shares the page, and your usual access process gives them the claim, such as `statsforge:retail-banking:fraud-analytics:viewer`. The claim opens the team's shared pages and nothing else. Viewers have no sessions, tables or files.

`pages.unshare(...)` closes the page to them again.

**[Data rules](data-rules.md) still count.** If you can see rows or columns of your team's data that a rule hides from others, your page may hold them too. So it opens only for people with the same claims, and `publish` says which ones:

```
Opens for your team, if they also have app:all-customers.
```

To publish for everyone on the team, use a [job](jobs.md) whose account doesn't have that claim.

> [!NOTE]
> A new data rule doesn't change pages that are already published. Publish them again, or take them down.

## Refresh it on a schedule

Publish it again with the same name. The address stays, and so does who can open it. In a [job](jobs.md):

```python
jobs.create("refresh-alerts", "team/alerts.ipynb", "0 6 * * 1-5", "America/Chicago")
```

The notebook ends with `pages.publish("alerts-by-region", report)`. If the job fails, the earlier page stays, with its earlier date.

A job can publish pages, and can share a page that it publishes with `share=True`. It can't change or take down others.

## Take it down

```python
pages.take_down("alerts-by-region")
```

It's gone at once for everyone. Someone who has it open can see it until they close it. Members can also use the button on the page. Administrators have one for each page on their [own page](platform-page.md), and don't need to be able to open it.

`pages.published()` lists your team's pages.

## Why a page is safe to open

A page is HTML that someone on a team made, and it can hold programs. So Statsforge shows it in a sealed frame:

- It can't use the reader's sign-in, or see anything else in Statsforge.
- It can't send anything anywhere, or load anything.
- It can't lead the reader to another address, open windows or send forms.

Tests in a real browser try all of these. Still, treat a page like a document from that team: Statsforge doesn't check what it says.

## For administrators

- **Ask your identity team for a `viewer` group** for each team that shares pages. With names of your own, [list them](entitlements.md) like the other roles.
- **The [audit records](audit.md) say who published, shared, opened and took down each page.**
- **Pages are in the hub's database,** in the table `statsforge_pages`. [Back it up](backup.md) with the rest.
- **If you remove a team from the settings,** nobody can open its pages. They come back with the team.
