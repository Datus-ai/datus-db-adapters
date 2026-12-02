# Greenplum table design and writes

Choose `DISTRIBUTED BY` for an evenly distributed key used in large joins. Match key types and distribution policies across tables for colocated joins. A primary or unique key on a hash-distributed table must include its distribution columns.

```sql
CREATE TABLE sales (customer_id bigint, amount numeric(12,2))
DISTRIBUTED BY (customer_id);

CREATE TABLE stage_sales (customer_id bigint, amount numeric(12,2))
DISTRIBUTED RANDOMLY;
```

Use random distribution for staging when no suitable hash key exists. `INSERT INTO sales (customer_id, amount) SELECT customer_id, amount FROM stage_sales` routes rows according to the target policy.
