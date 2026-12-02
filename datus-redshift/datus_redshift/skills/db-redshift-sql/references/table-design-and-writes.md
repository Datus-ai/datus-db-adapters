# Amazon Redshift table design and writes

`DISTSTYLE AUTO` lets Redshift manage distribution. When selecting a `DISTKEY`, inspect skew and frequent joins. Use a `SORTKEY` for columns commonly filtered by ranges.

```sql
CREATE TABLE sales (order_id BIGINT, sold_at TIMESTAMP, amount DECIMAL(12,2))
DISTSTYLE AUTO SORTKEY (sold_at);
```

For bulk loads, use `COPY` with a source format and an authorized IAM role. For typed transformations from a staging table, use `INSERT INTO ... SELECT ...` with an explicit target column list.
