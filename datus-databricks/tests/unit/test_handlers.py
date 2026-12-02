import pytest

from datus_databricks import DatabricksConfig
from datus_databricks.handlers import (
    build_databricks_uri,
    parse_databricks_identifier,
    resolve_databricks_context,
)


def _config(**overrides):
    values = {
        "host": "adb-1.azuredatabricks.net",
        "warehouse_id": "abc",
        "catalog": "main",
        "schema": "analytics",
        "profile": "dev",
    }
    values.update(overrides)
    return DatabricksConfig(**values)


@pytest.mark.parametrize(
    ("catalog", "schema", "path"),
    [
        ("main", "analytics", "/main/analytics"),
        ("main", None, "/main"),
        (None, "sales/eu", "//sales%2Feu"),
        (None, None, ""),
    ],
)
def test_uri_omits_credentials(catalog, schema, path):
    config = _config(catalog=catalog, schema=schema, auth_mode="access_token", profile=None, access_token="dapi-secret")

    uri = build_databricks_uri(config)

    assert uri.startswith(f"databricks://adb-1.azuredatabricks.net{path}?")
    assert "http_path=%2Fsql%2F1.0%2Fwarehouses%2Fabc" in uri
    assert "auth_mode=access_token" in uri
    assert "dapi-secret" not in uri
    assert "access_token=" not in uri
    assert resolve_databricks_context(config, uri) == ("databricks", catalog or "", "", schema or "")


def test_catalog_only_uri_drops_the_configured_schema():
    config = _config()
    assert resolve_databricks_context(config, "databricks://workspace/other") == ("databricks", "other", "", "")


def test_uri_requires_a_warehouse():
    config = _config()
    object.__setattr__(config, "warehouse_id", None)
    object.__setattr__(config, "http_path", None)

    with pytest.raises(ValueError, match="warehouse_id or http_path"):
        build_databricks_uri(config)


@pytest.mark.parametrize(
    ("identifier", "expected"),
    [
        ("orders", {"catalog_name": "", "database_name": "", "schema_name": "", "table_name": "orders"}),
        (
            "analytics.orders",
            {"catalog_name": "", "database_name": "", "schema_name": "analytics", "table_name": "orders"},
        ),
        (
            'main."sales.eu"."daily-""orders"',
            {"catalog_name": "main", "database_name": "", "schema_name": "sales.eu", "table_name": 'daily-"orders'},
        ),
        (
            "`main`.`analytics`.`orders`",
            {"catalog_name": "main", "database_name": "", "schema_name": "analytics", "table_name": "orders"},
        ),
    ],
)
def test_parse_identifier(identifier, expected):
    assert parse_databricks_identifier(identifier) == expected


def test_parse_identifier_rejects_too_many_parts():
    with pytest.raises(ValueError, match="Invalid Databricks"):
        parse_databricks_identifier("a.b.c.d")
