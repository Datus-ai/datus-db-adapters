# MySQL table design and writes

For transactional tables use InnoDB. Choose a primary key that identifies each row. Secondary indexes include the primary-key value, so a wide primary key increases index storage.

```sql
CREATE TABLE invoices (id BIGINT PRIMARY KEY, total DECIMAL(12,2)) ENGINE=InnoDB;
```

Use an explicit target column list for inserts. `ON DUPLICATE KEY UPDATE` can match any primary or unique index. Check all unique indexes before relying on it for an upsert.
