# MongoDB query limits and native documents

The JSON schema file is keyed by database and collection. Inspect nested `properties` and `bsonType` before selecting fields. `describe_collection` distinguishes declared schema from sampled paths. SQL results exceeding 10,000 rows or 32 MiB of raw BSON fail. Project the fields needed and narrow the filter or limit.

Projected `object` or `array` columns, including schema unions containing either type, return UTF-8 Relaxed Extended JSON strings, with top-level missing or null values returned as SQL NULL. The encoded JSON strings share an independent 32 MiB cumulative limit per result.

```sql
SELECT o.customer.city AS city
FROM orders AS o LIMIT 20;
```

Native `find` and `aggregate` operate on the configured database without a schema file. To count orders by city and return the top 20, use `aggregate("orders", [{"$group": {"_id": "$customer.city", "orders": {"$sum": 1}}}, {"$sort": {"orders": -1}}], limit=20)`. The adapter accepts a restricted set of read stages including `$match`, `$project`, `$group` and `$sort`. `$lookup` and `$unwind` are outside that set.
