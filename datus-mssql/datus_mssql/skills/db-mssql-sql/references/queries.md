# Worked T-SQL examples

Discover column names from the selected datasource before adapting these examples.

```sql
-- AdventureWorks2022: skip the first category in key order.
SELECT c.Name
FROM Production.ProductCategory AS c
ORDER BY c.ProductCategoryID
OFFSET 1 ROWS FETCH NEXT 2 ROWS ONLY;

-- Keep an order even if its JSON document contains no items.
SELECT o.id, j.sku, j.qty
FROM dbo.Orders AS o
OUTER APPLY OPENJSON(o.payload, '$.items')
    WITH (sku nvarchar(40) '$.sku', qty int '$.quantity') AS j;

-- WideWorldImporters: use a UTC instant with a system-versioned table.
SELECT CityID, CityName
FROM Application.Cities FOR SYSTEM_TIME AS OF '2016-05-01T00:00:00'
WHERE CityID = 1;

-- For an explicitly authorized write, return IDs assigned by this statement.
INSERT INTO dbo.Orders (customer_id, amount)
OUTPUT INSERTED.id
VALUES (@customer_id, @amount);
```

Parameters beginning with `@` must be bound or declared by the caller. For an
ad-hoc read through the SQL tool use the concrete, appropriately typed filter
value supplied by the user. Use explicit aliases for repeated column names.
