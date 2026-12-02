---
name: db-postgresql-sql
description: Generate and interpret PostgreSQL SQL using schema-qualified names, case-sensitive identifiers, PostgreSQL types, JSON operators and view semantics. A task reference covers DDL and writes.
---

# PostgreSQL SQL

## Names and identifiers

Use `schema.table` within the connected database. Unqualified table names resolve through `search_path`. A single connection cannot address another database by adding its name as a third qualifier.

Unquoted identifiers fold to lowercase. If metadata reports a column named `OrderID`, write `SELECT "OrderID" FROM sales.orders`. Double-quote each identifier that contains mixed case, reserved words or special characters. Escape an embedded double quote by doubling it (`""`). Never quote identifiers with backticks or square brackets.

## Query expressions

- Cast explicitly with `CAST(value AS numeric)` or `value::numeric`. Integer division truncates toward zero. For a fractional ratio, cast before division, as in `paid::numeric / NULLIF(total, 0)`.
- Use `DATE` for a calendar date, `TIMESTAMP` for local date and time without a zone, and `TIMESTAMPTZ` for an instant displayed in the session time zone. Use `INTERVAL '7 days'` for date arithmetic. To group instants by UTC day regardless of the session zone, use `DATE_TRUNC('day', occurred_at AT TIME ZONE 'UTC')` on a `TIMESTAMPTZ` column.
- For JSON or JSONB, `payload -> 'item'` returns JSON of the input type and `payload ->> 'item'` extracts text. For JSONB, `payload @> '{"paid": true}'::jsonb` tests containment and `payload ? 'item'` tests for a top-level key or string array element.
- Use `ILIKE` for case-insensitive wildcard patterns. For POSIX regular expressions, use `~` for case-sensitive matching and `~*` for case-insensitive matching.
- Specify `NULLS FIRST` or `NULLS LAST` when null placement matters. For repeatable `LIMIT`/`OFFSET` pagination over fixed data, order by columns that uniquely order the result.

## Recognize other dialects

Use `COALESCE` for MySQL `IFNULL` and Oracle `NVL`. For date display, use `TO_CHAR` with PostgreSQL format patterns in place of MySQL `DATE_FORMAT` or SQLite `STRFTIME`. PostgreSQL uses identity columns for generated numbers in place of SQLite `AUTOINCREMENT`. Filter window results in an outer query in place of Snowflake `QUALIFY`, and avoid Snowflake three-part names. Select constants directly, as in `SELECT 1`, without Oracle's `FROM DUAL`.

## Interpret existing relations

A primary key identifies rows by its full set of non-null columns. A unique constraint allows multiple nulls by default. A foreign key can repeat on the referencing side, so joining children to parents can repeat parent measures. Read a view's defining query to understand its filters, joins and aggregation. A regular view evaluates that query when read. A materialized view stores results and can lag its sources until refreshed.

## Task reference

Read [Table design and writes](references/table-design-and-writes.md) when the task involves creating tables or indexes, loading rows, or generating DDL or DML, including SQL-only authoring.
