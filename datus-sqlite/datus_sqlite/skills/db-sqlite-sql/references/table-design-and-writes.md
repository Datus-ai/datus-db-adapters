# SQLite table design and writes

An `INTEGER PRIMARY KEY` aliases the rowid in ordinary rowid tables. Use `AUTOINCREMENT` only when previously allocated rowids must never be reused. `WITHOUT ROWID` tables require an explicit primary key.

```sql
CREATE TABLE readings (id INTEGER PRIMARY KEY, observed_at TEXT, value REAL);
```

For an upsert, target an existing unique constraint with `ON CONFLICT (...) DO UPDATE`. `INSERT OR REPLACE` can delete the conflicting row before inserting its replacement.
