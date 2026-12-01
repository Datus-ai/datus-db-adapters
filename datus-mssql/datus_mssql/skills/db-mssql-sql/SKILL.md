---
name: db-mssql-sql
description: Generate and check Transact-SQL queries for Microsoft SQL Server.
---

Use the active database and the schema returned by metadata. Quote each component
individually, e.g. `[Sales].[Order Detail]`. A literal closing bracket is doubled.
SQL Server accepts `N'中文'` for Unicode strings.

- For the first rows use `SELECT TOP (5) ... ORDER BY amount DESC, id`.
  For paging use a deterministic `ORDER BY ... OFFSET 10 ROWS FETCH NEXT 5 ROWS ONLY`.
  Supply a unique tiebreaker. SQL Server has no LIMIT clause.
- Start a standalone CTE with WITH. Terminate the preceding statement when composing a
  batch. Send SQL statements over the driver without the sqlcmd batch separator GO.
- Use DATEADD and DATEDIFF for date arithmetic. SQL Server 2022 supports
  `DATETRUNC(iso_week, order_date)` for Monday-based weeks independent of DATEFIRST.
  Filter timestamps with half-open ranges using unambiguous ISO literals.
- Compare BIT columns explicitly in search conditions, e.g. `WHERE MakeFlag = 1`
  or `CASE WHEN MakeFlag = 0 THEN ... END`. Use `IS NULL` for an unknown flag.
- Use `COUNT_BIG(*)` for row counts that may exceed 2,147,483,647.
  `COUNT_BIG(column)` skips NULLs and `COUNT_BIG(DISTINCT column)` counts distinct
  non-NULL values. Casting an ordinary COUNT result to bigint is too late.
- For fractional averages or division over integers, cast an operand to decimal
  before the operation. Use NULLIF(denominator, 0) for nullable ratios.
  Use CASE to choose NULL ordering and ROW_NUMBER() OVER (PARTITION BY ... ORDER BY ...)
  in a CTE to filter ranks. Name all grouping expressions explicitly.
- Use CROSS APPLY for correlated table expressions and OUTER APPLY to keep parents
  with no match. OPENJSON requires compatibility level 130 or newer. For scalar
  values use JSON_VALUE. For a nested array use OPENJSON with an explicit WITH schema.
- Query system-versioned tables with `FROM [schema].[table] FOR SYSTEM_TIME AS OF @instant AS t`.
  For PIVOT specify the pivot columns explicitly. Use STRING_AGG with WITHIN GROUP
  when string order matters. Use IS NULL for null comparisons.
- For an explicitly requested write, name the columns and let IDENTITY generate its
  value. Use OUTPUT INSERTED.[id] on INSERT and OUTPUT DELETED.[id] on DELETE.
  Keep transaction scopes on one connection. Temporary tables are session-scoped.
- Use only functions and objects available on the connected server and database
  compatibility level. Inspect schema and key columns before constructing joins.

See [worked T-SQL examples](references/queries.md) for pagination, JSON and temporal joins.
