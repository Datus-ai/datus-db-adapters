"""Regression for pooled namespace reuse and metadata of explicitly qualified objects."""

import uuid

import pytest

pytestmark = pytest.mark.integration


def test_namespace_isolation_and_qualified_metadata(connector, config):
    a = config.schema_name
    b = "datus_other_" + uuid.uuid4().hex
    q = connector.quote_identifier
    ns = f"{q(config.catalog)}.{q(b)}"

    def execute(sql):
        result = connector.execute({"sql_query": sql}, result_format="list")
        assert result.success, result.error
        return result.sql_return

    execute(f"CREATE SCHEMA {ns}")
    try:
        for schema, marker in [(a, "from_a"), (b, "from_b")]:
            connector.switch_context(schema_name=schema)
            execute(f"CREATE TABLE orders (id INT, {marker} STRING, part INT) USING DELTA PARTITIONED BY (part)")
            execute(f"INSERT INTO orders VALUES (1, '{marker}', 1)")
        connector.switch_context(database_name=a)
        execute("INSERT INTO orders VALUES (2, 'from_a', 1)")
        assert execute("SELECT id, from_a FROM orders ORDER BY id") == [
            {"id": 1, "from_a": "from_a"},
            {"id": 2, "from_a": "from_a"},
        ]
        qualified = f"{ns}.`orders`"
        (samples,) = connector.get_sample_rows(tables=[qualified])
        assert samples["sample_rows"].splitlines() == ["id,from_b,part", "1,from_b,1"]
        (ddl,) = connector.get_tables_with_ddl(tables=[qualified])
        assert (ddl["catalog_name"], ddl["database_name"], ddl["table_name"]) == (config.catalog, b, "orders")
        assert "from_b" in ddl["definition"] and "from_a" not in ddl["definition"]
        assert [c["name"] for c in connector.get_schema(table_name=qualified)] == ["id", "from_b", "part"]
        execute(f"CREATE VIEW {ns}.orders_view AS SELECT id FROM {ns}.orders")
        view = connector.identifier(catalog_name=config.catalog, database_name=b, table_name="orders_view")
        assert view in connector.get_views(database_name=b)
        assert view not in connector.get_tables(database_name=b)
        metric = f"{ns}.order_metrics"
        execute(f"""CREATE VIEW {metric} WITH METRICS LANGUAGE YAML AS $$
version: 1.1
source: '{ns}.orders'
dimensions:
  - name: partition_key
    expr: part
measures:
  - name: order_count
    expr: COUNT(*)
$$""")
        views = {v["table_name"]: v for v in connector.get_views_with_ddl(database_name=b)}
        assert set(views) == {"orders_view", "order_metrics"}
        assert "WITH METRICS LANGUAGE YAML" in " ".join(views["order_metrics"]["definition"].upper().split())
        assert not connector.get_sample_rows(tables=[metric])
        for kind in ("view", "full"):
            expected = {"orders_view"} if kind == "view" else {"orders", "orders_view"}
            assert {r["table_name"] for r in connector.get_sample_rows(database_name=b, table_type=kind)} == expected
        assert execute(f"SELECT partition_key, MEASURE(order_count) AS n FROM {metric} GROUP BY partition_key") == [
            {"partition_key": 1, "n": 1}
        ]
        execute(f"USE CATALOG {q(config.catalog)}")
        execute(f"USE SCHEMA {q(b)}")
        assert execute("SELECT current_catalog() AS c, current_schema() AS s") == [{"c": config.catalog, "s": b}]
    finally:
        connector.switch_context(database_name=a)
        execute(f"DROP SCHEMA {ns} CASCADE")
