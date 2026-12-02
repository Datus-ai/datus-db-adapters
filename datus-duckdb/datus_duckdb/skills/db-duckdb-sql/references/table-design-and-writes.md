# DuckDB table design and writes

For a local DuckDB table, CTAS materializes the query's inferred column types. Declare the schema separately when constraints or specific decimal precision are required.

```sql
CREATE TABLE daily_totals AS
SELECT sale_date, sum(amount) AS total FROM sales GROUP BY sale_date;
```

`INSERT INTO target BY NAME SELECT ...` aligns columns by output name. Alias expressions to their destination names. For an attached Iceberg catalog, verify write and replacement support for that attachment.
