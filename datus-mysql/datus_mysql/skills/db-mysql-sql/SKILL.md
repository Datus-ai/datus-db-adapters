---
name: db-mysql-sql
description: Generate and interpret MySQL SQL. Database qualification, grouping and MySQL types.
---

# MySQL SQL

Use `database.table` and backtick each identifier that needs quoting. Database and schema describe the same namespace here. Use single quotes for strings.

With `ONLY_FULL_GROUP_BY`, group nonaggregated columns or establish their functional dependence on the group key. Compare dates with typed bounds. `TIMESTAMP` uses session time-zone conversion while `DATETIME` stores a wall-clock value.

Read [Table design and writes](references/table-design-and-writes.md) when designing physical tables or writing data, including SQL-only authoring requests.
