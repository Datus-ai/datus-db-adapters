# ClickHouse table design and writes

Choose a MergeTree `ORDER BY` prefix that supports common filters. A coarse partition such as a month can support retention. High-cardinality partition keys can create excessive parts.

```sql
CREATE TABLE events (tenant UInt64, ts DateTime, value Float64)
ENGINE = MergeTree PARTITION BY toYYYYMM(ts) ORDER BY (tenant, ts);
```

Batch appends with `INSERT INTO ... SELECT ...`. On ReplacingMergeTree, background merges reconcile rows sharing the sorting key. Reads that require reconciled rows may need `FINAL`.
