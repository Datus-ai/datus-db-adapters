import pytest
from pydantic import ValidationError

from datus_databricks import DatabricksConfig


def test_config_defaults():
    config = DatabricksConfig(
        host=" https://adb-1.19.azuredatabricks.net:443/ ",
        warehouse_id=" abc ",
        profile=" dev ",
    )

    assert config.model_dump() == {
        "host": "adb-1.19.azuredatabricks.net",
        "warehouse_id": "abc",
        "http_path": None,
        "catalog": None,
        "schema": None,
        "auth_mode": "oauth_profile",
        "profile": "dev",
        "access_token": None,
        "client_id": None,
        "client_secret": None,
        "timeout_seconds": 120,
    }
    assert config.resolved_http_path() == "/sql/1.0/warehouses/abc"


@pytest.mark.parametrize("database,expected", [(" request_schema ", "request_schema"), (" ", "original")])
def test_database_alias_overrides_schema(database, expected):
    config = DatabricksConfig(
        host="adb-1.azuredatabricks.net",
        warehouse_id="abc",
        catalog=" main ",
        schema=" original ",
        database=database,
        profile="dev",
    )

    assert (config.catalog, config.schema_name) == ("main", expected)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"warehouse_id": "abc", "catalog": "main", "schema": "analytics", "profile": "dev"}, "host"),
        (
            {"host": "adb", "catalog": "main", "schema": "analytics", "profile": "dev"},
            "warehouse_id or http_path",
        ),
        (
            {"host": "adb", "warehouse_id": "abc", "catalog": "main", "schema": "analytics"},
            "profile is required",
        ),
        (
            {
                "host": "adb",
                "warehouse_id": "abc",
                "catalog": "main",
                "schema": "analytics",
                "auth_mode": "access_token",
            },
            "access_token is required",
        ),
        (
            {
                "host": "adb",
                "warehouse_id": "abc",
                "catalog": "main",
                "schema": "analytics",
                "profile": "dev",
                "access_token": "dapi-secret",
            },
            "only one of profile or access_token",
        ),
        (
            {
                "host": "adb",
                "warehouse_id": "abc",
                "http_path": "/sql/1.0/warehouses/other",
                "catalog": "main",
                "schema": "analytics",
                "profile": "dev",
            },
            "does not match",
        ),
        (
            {
                "host": "adb",
                "http_path": "sql/1.0/warehouses/abc",
                "catalog": "main",
                "schema": "analytics",
                "profile": "dev",
            },
            "http_path must start with /",
        ),
        (
            {
                "host": "adb",
                "warehouse_id": "abc",
                "catalog": "main",
                "schema": "analytics",
                "profile": "dev",
                "timeout_seconds": 0,
            },
            "greater than 0",
        ),
        (
            {
                "host": "adb",
                "warehouse_id": "abc",
                "catalog": "main",
                "schema": "analytics",
                "profile": "dev",
                "extra": "nope",
            },
            "extra",
        ),
    ],
)
def test_config_rejects_invalid_values(kwargs, match):
    with pytest.raises(ValidationError, match=match):
        DatabricksConfig(**kwargs)


@pytest.mark.parametrize(
    "fields",
    [
        {"client_id": "app"},
        {"client_secret": "fixture-secret"},
        {"client_id": "app", "client_secret": "fixture-secret", "profile": "user"},
        {"client_id": "app", "client_secret": "fixture-secret", "access_token": "fixture-pat"},
    ],
)
def test_m2m_credentials_are_exclusive(fields):
    with pytest.raises(ValidationError, match="oauth_m2m") as error:
        DatabricksConfig(
            host="workspace", warehouse_id="wh", catalog="main", schema="public", auth_mode="oauth_m2m", **fields
        )
    assert "fixture-secret" not in str(error.value)


def test_access_token_is_secret():
    config = DatabricksConfig(
        host="adb-1.azuredatabricks.net",
        http_path="/sql/protocolv1/o/1/2",
        catalog="main",
        schema="analytics",
        auth_mode="access_token",
        access_token="dapi-secret",
    )

    assert config.access_token.get_secret_value() == "dapi-secret"
    assert "dapi-secret" not in repr(config)
    assert "dapi-secret" not in str(config.model_dump())


@pytest.mark.parametrize("mode", ["oauth_profile", "access_token", "oauth_m2m"])
def test_tpch_environment_selects_only_the_requested_credentials(monkeypatch, mode):
    from datus_databricks.tpch_data import environment_config

    for suffix, value in {
        "HOST": "env-workspace",
        "WAREHOUSE_ID": "env-wh",
        "CATALOG": "env_catalog",
        "SCHEMA": "env_schema",
        "CONFIG_PROFILE": "dev",
        "TOKEN": "fixture-token",
        "CLIENT_ID": "app",
        "CLIENT_SECRET": "fixture-secret",
        "AUTH_MODE": mode,
    }.items():
        monkeypatch.setenv(f"DATABRICKS_{suffix}", value)
    monkeypatch.delenv("DATABRICKS_HTTP_PATH", raising=False)
    env = environment_config()
    assert (env.host, env.warehouse_id, env.catalog, env.schema_name) == (
        "env-workspace",
        "env-wh",
        "env_catalog",
        "env_schema",
    )
    assert env.profile == ("dev" if mode == "oauth_profile" else None)
    assert (env.access_token.get_secret_value() if env.access_token else None) == (
        "fixture-token" if mode == "access_token" else None
    )
    assert env.client_id == ("app" if mode == "oauth_m2m" else None)
    assert (env.client_secret.get_secret_value() if env.client_secret else None) == (
        "fixture-secret" if mode == "oauth_m2m" else None
    )
    monkeypatch.delenv("DATABRICKS_CATALOG")
    with pytest.raises(KeyError, match="DATABRICKS_CATALOG"):
        environment_config()
    selected = environment_config(catalog="chosen", schema="custom")
    assert (selected.catalog, selected.schema_name) == ("chosen", "custom")


def test_tpch_cli_overrides_environment_before_opening_connection(monkeypatch):
    import runpy
    import sys
    from pathlib import Path
    from unittest.mock import MagicMock

    from datus_databricks.tpch_data import TPCH_DDL

    monkeypatch.setenv("DATABRICKS_WAREHOUSE_ID", "other")
    monkeypatch.setenv("DATABRICKS_AUTH_MODE", "access_token")
    monkeypatch.setenv("DATABRICKS_TOKEN", "unused-fixture-token")
    monkeypatch.delenv("DATABRICKS_HOST", raising=False)
    script = Path(__file__).resolve().parents[2] / "scripts/init_tpch_data.py"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(script),
            "--host",
            "chosen",
            "--http-path",
            "/custom/path",
            "--auth-mode",
            "oauth_profile",
            "--profile",
            "dev",
            "--catalog",
            "main",
            "--schema",
            "sample",
        ],
    )
    factory = MagicMock()
    monkeypatch.setattr("datus_databricks.DatabricksConnector", factory)
    runpy.run_path(str(script), run_name="__main__")
    (config,) = factory.call_args.args
    assert (config.host, config.http_path, config.warehouse_id) == ("chosen", "/custom/path", None)
    assert (config.catalog, config.schema_name, config.profile, config.access_token) == ("main", "sample", "dev", None)
    assert [call.args[0] for call in factory.return_value.execute_ddl.call_args_list] == TPCH_DDL
    factory.return_value.close.assert_called_once_with()
