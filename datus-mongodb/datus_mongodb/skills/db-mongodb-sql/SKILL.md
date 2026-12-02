---
name: db-mongodb-sql
description: Generate and interpret MongoDB SQL. Read-only single-collection MongoSQL and native BSON document queries.
---

# MongoDB SQL

Write one read-only MongoSQL `SELECT` against one collection in the configured database. Joins, CTEs and subqueries are rejected. The SQL path translates the statement to an aggregation pipeline using the BSON schemas in `schema_file`.

Use declared field names and BSON types. For example, project `o.customer.city AS city` from `orders AS o` when the schema declares that nested path. Sampled documents can omit optional fields. Use the native document API for raw documents and supported read pipelines.

Read [Query limits and native documents](references/query-limits-and-documents.md) when selecting nested fields, sizing SQL results or constructing a native read pipeline, including SQL-only authoring requests.
