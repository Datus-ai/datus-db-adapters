# ClickZetta table design and writes

Create a table in the selected workspace and schema. Confirm column order, types and lengths from metadata before appending values. The connector can synthesize a definition from columns, so verify physical layout separately when required.

```sql
CREATE TABLE IF NOT EXISTS invoices (order_id BIGINT, total DECIMAL(15,2));
INSERT INTO invoices VALUES (101, 12.50);
```

For a bulk insert from a staging query, select and cast each expression in destination order. Check numeric scale and string lengths against the destination schema.
