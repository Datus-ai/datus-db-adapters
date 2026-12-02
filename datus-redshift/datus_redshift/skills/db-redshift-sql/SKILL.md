---
name: db-redshift-sql
description: Generate and interpret Amazon Redshift SQL. Warehouse table layout, time buckets and key semantics.
---

# Amazon Redshift SQL

Use `schema.table` in the connected database, quoting special identifiers with double quotes. Preserve the schema of external tables when composing joins.

Use `date_trunc('month', ts)` for calendar buckets and `QUALIFY` to filter window results. Primary and foreign key declarations are informational. Verify uniqueness and referential integrity before using them to infer join cardinality.

Read [Table design and writes](references/table-design-and-writes.md) when designing physical tables or writing data, including SQL-only authoring requests.
