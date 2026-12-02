# Spark table design and writes

Check the provider in `SHOW CREATE TABLE` before generating writes. Spark data-source tables specify a provider with `USING`. Choose partition columns used in frequent filters and avoid excessive partition counts.

```sql
CREATE TABLE events (event_id BIGINT, event_day DATE)
USING PARQUET PARTITIONED BY (event_day);
```

`INSERT INTO` appends. Before authoring `INSERT OVERWRITE`, establish which partitions will be replaced under the current overwrite mode. Row-level UPDATE, DELETE and MERGE depend on the provider and enabled extensions.
