---
name: db-duckdb-sql
description: Generate and interpret DuckDB SQL. Attached databases, file scans and analytical SQL.
---

# DuckDB SQL

Use `database.schema.table` for attached databases and quote each identifier with double quotes. Use the schema reported by the adapter when the same table name exists in multiple attachments.

Read Parquet files with `read_parquet('path')` and CSV files with `read_csv_auto('path')`. Inspect inferred column types before joining files. `TRY_CAST` yields NULL for unparseable input, so count rejected values when interpreting aggregates.

Read [Table design and writes](references/table-design-and-writes.md) when designing physical tables or writing data, including SQL-only authoring requests.
