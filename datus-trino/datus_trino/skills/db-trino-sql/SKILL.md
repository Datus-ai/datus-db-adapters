---
name: db-trino-sql
description: Generate and interpret Trino SQL. Catalog and schema qualification, connector-specific reads and table properties.
---

# Trino SQL

Use `catalog.schema.table`. The adapter leaves the database coordinate empty. Quote each component separately with double quotes and keep the catalog when joining across data sources.

Use `date_trunc('day', ts)` to bucket timestamps and `try_cast(value AS bigint)` for potentially invalid numeric input. Check source types and time zones when combining rows across catalogs.

Read [Table design and writes](references/table-design-and-writes.md) when designing physical tables or writing data, including SQL-only authoring requests.
