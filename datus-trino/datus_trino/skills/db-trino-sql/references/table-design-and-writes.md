# Trino table design and writes

Inspect `SHOW CREATE TABLE` and identify the underlying connector. For Hive, use `partitioned_by` with partition columns listed last in the table definition. For Iceberg, `partitioning` accepts transforms on source columns.

```sql
CREATE TABLE hive.analytics.events (id bigint, day_key date)
WITH (format = 'PARQUET', partitioned_by = ARRAY['day_key']);

CREATE TABLE iceberg.analytics.events (id bigint, ts timestamp(6))
WITH (format = 'PARQUET', partitioning = ARRAY['day(ts)']);
```

Replace the example catalog names with the configured ones. Check the destination connector and table format for the requested INSERT, UPDATE, DELETE or MERGE operation.
