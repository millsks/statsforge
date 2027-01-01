# Limit rows and columns

By default, everyone on a team can read all of its tables. Data rules hide part of a table from people who don't have a certain claim. You need no extra database roles.

Hidden columns don't show in the [catalog](catalog.md) either.

Put rules in `statsforge.toml`. They apply [within seconds](change-settings.md), in running sessions too. Each has a name, which appears in the audit log.

```toml
# Account numbers show only their last four digits, and nobody sees the SSN, without the first claim.
[data.rules.account-numbers]
schema = "fraud"
tables = ["*"]
unless = ["APP_SF_FRAUD_ACCOUNTS"]
mask = { account_number = "last4" }
hide = ["ssn"]

# People see only the regions their claims allow.
[data.rules.regions]
schema = "fraud"
tables = ["alerts", "customers"]
unless = ["APP_SF_FRAUD_ALL_REGIONS"]
rows_by = "region"
rows = { APP_SF_FRAUD_EAST = ["EAST"], APP_SF_FRAUD_WEST = ["WEST", "NORTHWEST"] }
```

| Setting | Meaning |
| --- | --- |
| `schema`, `tables` | What the rule covers. `["*"]` means every table in the schema that has one of the columns. |
| `unless` | Claims that lift the whole rule. Without this setting, it applies to everyone. |
| `hide` | Columns that don't exist for these people |
| `mask` | Columns that show stars. `last4` keeps the last four characters of values with at least eight. `all` keeps nothing. |
| `rows_by`, `rows` | The column that decides who sees a row, and the values each claim shows. Someone with several claims sees all of their values. Someone with none sees no rows. |

Write each claim exactly as the IdP sends it, in the same list as the [entitlements](entitlements.md) for teams. These claims don't let anyone sign in or join a team.

A rule belongs to a schema, so it covers every team and library that uses that schema. If several rules cover a table, they all apply, and the strictest mask wins.

## What people notice

- Python shows a warning that they see only part of the table, so that nobody takes a partial total for a full one.
- Filters, sorting and [totals](database.md#totals) use only what they can see. Searching for a masked account number finds nothing.
- They can't add to or replace that table, even if they can save others. A replacement would lose what they can't see.
- Someone who loses a claim sees less at the next check, within about five minutes. Their session keeps running, with whatever they had already read.

## Check your rules

When the gateway starts, it logs an error for a rule that names a table or column that doesn't exist. Look for `Data rule` in its log.

If a column that a rule names is later renamed or removed, the people it limits can't read that table until the rule is fixed. A table that gets a new name is no longer covered by a rule that lists the old one, so prefer `["*"]` for sensitive columns.

Each read is in the [audit records](audit.md), as `data.read` or `data.totals`. `statsforge.rules` names the rules that applied.

## What rules don't protect

- **SAS files.** Sessions read them straight from the shared drive. Load files that need limits into PostgreSQL, and keep them out of the team's SAS libraries.
- **[Object storage](object-storage.md).** Rules only cover database tables for now.
- **Copies.** Someone who sees everything can save a copy to the team folder or a new table. A rule for `["*"]` still covers a copy in the same schema, as long as the column keeps its name.
- **Tables that use inheritance.** The parts of an ordinary partitioned table are covered, because Statsforge only offers the whole table.
- **Views and other schemas** that show the same data under another column name.
- **What a visible column gives away.** If a free-text note contains an account number, masking the account column doesn't change the note.
- **Someone who may read a value** can always write it down or pass it on.
