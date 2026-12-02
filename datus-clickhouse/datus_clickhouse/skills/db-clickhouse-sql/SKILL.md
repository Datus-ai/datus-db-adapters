---
name: db-clickhouse-sql
description: Generate and interpret ClickHouse SQL. MergeTree ordering, aggregate states and database qualification.
---

# ClickHouse SQL

Address tables as `database.table`, quoting components with backticks when necessary. Inspect `SHOW CREATE TABLE` for the engine and sorting key before interpreting duplicate rows.

A MergeTree sorting key permits repeated values. For `AggregatingMergeTree`, combine stored `AggregateFunction` states with their matching merge function, such as `uniqMerge` for `uniqState`. Use `toStartOfMonth(ts)` for calendar-month buckets.

Read [Table design and writes](references/table-design-and-writes.md) when designing physical tables or writing data, including SQL-only authoring requests.
