---
name: db-greenplum-sql
description: Generate and interpret Greenplum SQL. PostgreSQL-derived queries and segment distribution.
---

# Greenplum SQL

Query `schema.table` in the connected database. Unquoted identifiers fold to lowercase. Use double quotes for mixed-case names. Match functions and casts to the PostgreSQL baseline of the deployed Greenplum version.

A distribution key assigns rows to segments and can repeat. Joins on compatible distribution keys can avoid redistribution. Inspect the plan for Motion operations when diagnosing a slow join.

Read [Table design and writes](references/table-design-and-writes.md) when designing physical tables or writing data, including SQL-only authoring requests.
