---
name: db-clickzetta-sql
description: Generate and interpret ClickZetta SQL. Workspace and schema resolution, typed measures and table writes.
---

# ClickZetta SQL

Address tables as `workspace.schema.table`. The adapter's database coordinate is the workspace. The virtual cluster selects compute. Use backticks around individual identifiers when needed.

Inspect column types before filtering or aggregating. For example, an order date stored as `VARCHAR` needs a known format for calendar calculations. Preserve `DECIMAL(p,s)` for currency sums.

Read [Table design and writes](references/table-design-and-writes.md) when designing physical tables or writing data, including SQL-only authoring requests.
