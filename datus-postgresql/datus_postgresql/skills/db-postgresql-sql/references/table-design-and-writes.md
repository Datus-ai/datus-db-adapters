# PostgreSQL table design and writes

## Tables, constraints and indexes

Declare the row key, nullability and business constraints explicitly. An identity column generates values. Add a primary key or unique constraint when values must be unique.

```sql
CREATE TABLE sales.orders (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    external_id text NOT NULL UNIQUE,
    customer_id bigint NOT NULL REFERENCES sales.customers (id),
    amount numeric(12, 2) NOT NULL CHECK (amount >= 0)
);
```

This example assumes `sales.customers(id)` is an existing primary key. PostgreSQL creates a unique index for a primary key or unique constraint. Consider a separate index on the referencing column for frequent joins or parent updates. Choose B-tree indexes for equality, range and ordered scans, or a GIN index for JSONB containment searches.

Use `PARTITION BY RANGE`, `LIST` or `HASH` on the parent and create matching children with `PARTITION OF`. Range partitions include the lower bound and exclude the upper. Inserts need a matching partition. A primary key or unique constraint on a partitioned parent must include every partition key column.

## Writes and transactions

Use an explicit column list. For an upsert, target a matching unique index or constraint and use `EXCLUDED` to read the proposed values.

```sql
INSERT INTO sales.orders (external_id, customer_id, amount)
VALUES ('A-42', 7, 19.95)
ON CONFLICT (external_id) DO UPDATE SET amount = EXCLUDED.amount
RETURNING id;
```

Use `ON CONFLICT DO NOTHING` to skip conflicting rows when intended. Group dependent statements with `BEGIN` and `COMMIT`. Use `ROLLBACK` to discard the transaction after an error.

For streamed CSV input, issue `COPY sales.orders (external_id, customer_id, amount) FROM STDIN WITH (FORMAT csv, HEADER true)` through a client that supports the COPY protocol. A filename in SQL `COPY` is on the server. In psql, use `\copy` for a client-side file. For bulk upserts, copy into a staging table, then merge with `INSERT ... SELECT ... ON CONFLICT` in the same transaction.
