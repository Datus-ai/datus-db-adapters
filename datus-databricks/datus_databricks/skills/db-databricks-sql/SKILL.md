---
name: db-databricks-sql
description: Generate Databricks SQL Warehouse queries with catalog-aware identifiers, window filters, and Delta Lake writes.
---

# Databricks SQL Warehouse

## Resolve names from the datasource

Use table and column names from metadata. A relation can be `catalog.schema.table`, `schema.table`, or a bare table in the current schema. In Datus metadata tools, put the Databricks schema in the database argument and leave the extra schema level empty. If catalog or schema is omitted, use the warehouse session defaults. Query `SELECT current_catalog(), current_schema()` when the actual defaults matter.

Quote each identifier component separately with backticks, as in `` `sales-prod`.`reporting`.`orders` ``. Double an embedded backtick inside a delimited identifier. Use single quotes for string values. Preserve a metadata-provided catalog, including `hive_metastore` for legacy tables.

Prefer a qualified relation when several tool calls must address the same table. On a warehouse without Unity Catalog, use the two-part `schema.table` name from metadata and change schemas with `USE SCHEMA`. On Unity Catalog, issue `` USE CATALOG `sales-prod` `` first and `` USE SCHEMA `reporting` `` second when the task requests both changes. Changing catalogs resets the current schema. [Databricks identifiers](https://docs.databricks.com/aws/en/sql/language-manual/sql-ref-identifiers) · [USE CATALOG](https://docs.databricks.com/aws/en/sql/language-manual/sql-ref-syntax-ddl-use-catalog)

## Filter window results

Use `WHERE` to select input rows and `QUALIFY` to filter the result of a window function. To keep one latest event per account, supply a deterministic tie-breaker when timestamps can tie. To return all rows tied for first place, rank on the requested sort value alone with `RANK()`.

```sql
SELECT account_id, event_id, occurred_at
FROM events
QUALIFY ROW_NUMBER() OVER (
  PARTITION BY account_id ORDER BY occurred_at DESC, event_id DESC
) = 1
ORDER BY account_id
```

Window ordering selects rows within each group. Use an outer `ORDER BY` when the requested output order matters. [QUALIFY](https://docs.databricks.com/aws/en/sql/language-manual/sql-ref-syntax-qry-select-qualify)

## Write Delta tables

For a new Delta table use `CREATE TABLE … USING DELTA`. For an upsert, confirm the target is Delta and identify the match key and the columns to change. If several source rows can update the same target row, reduce the source to one row per key using the task's ordering rule before merging.

```sql
MERGE INTO inventory AS t
USING inventory_changes AS s
ON t.sku = s.sku
WHEN MATCHED THEN UPDATE SET quantity = s.quantity
WHEN NOT MATCHED THEN INSERT (sku, quantity) VALUES (s.sku, s.quantity)
```

This updates matching keys, inserts new keys, and retains target rows absent from the source. Add a deletion clause only when the task calls for deleting those rows. [Delta MERGE](https://docs.databricks.com/aws/en/delta/merge)
