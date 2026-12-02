---
name: db-sqlite-sql
description: Generate and interpret SQLite SQL. Type affinity, date storage and connection-local table names.
---

# SQLite SQL

Use the table name from the connected file. Qualify with `main`, `temp` or an actual attached database alias only when resolving an ambiguous name. Quote identifiers with double quotes.

SQLite values have storage classes. Check the stored representation before comparing dates: `date(ts)` handles ISO text, while `date(ts, 'unixepoch')` handles Unix seconds. Cast an operand to `REAL` for fractional division of two integers.

Read [Table design and writes](references/table-design-and-writes.md) when designing physical tables or writing data, including SQL-only authoring requests.
