---
name: db-spark-sql
description: Generate and interpret Spark SQL. Spark SQL namespaces, complex types and provider-aware writes.
---

# Spark SQL

Use `database.table` in the adapter's session and backtick individual identifiers when necessary. Preserve identifier case from metadata because session resolution can be case-sensitive.

For a STRUCT, select a named field with `payload.city`. For an ARRAY, `explode(items)` produces one row per element. Use `explode_outer` to retain a row for a null or empty array and account for the changed grain in aggregates.

Read [Table design and writes](references/table-design-and-writes.md) when designing physical tables or writing data, including SQL-only authoring requests.
