from importlib.metadata import entry_points
from pathlib import Path

import pytest
from pydantic import ValidationError

from datus_db_core import connector_registry
from datus_mssql import MSSQLConfig, MSSQLConnector, register
from datus_mssql.handlers import build_uri, parse_identifier


@pytest.mark.parametrize("certificate_host", [None, "localhost"])
def test_driver_defaults_and_braced_password(certificate_host):
    settings = {"hostname_in_certificate": certificate_host} if certificate_host else {}
    config = MSSQLConfig(host="127.0.0.1", username="reader", password="test;}value", **settings)
    db = MSSQLConnector(config)
    engine = db._ensure_engine()
    params, _ = engine.dialect.create_connect_args(engine.url)
    assert "PWD={test;}}value}" in params[0]
    assert "Encrypt=yes" in params[0] and "TrustServerCertificate=no" in params[0]
    assert "Server=127.0.0.1,1433" in params[0]
    certificate_options = [item for item in params[0].split(";") if item.startswith("HostnameInCertificate=")]
    assert certificate_options == (["HostnameInCertificate=localhost"] if certificate_host else [])
    assert "test;" not in build_uri(config)
    assert db.database_name == "master" and db.schema_name == "dbo"
    db.close()


@pytest.mark.parametrize(
    "override",
    [
        {"port": 0},
        {"timeout_seconds": 0},
        {"query_timeout_seconds": False},
        {"host": "host;UID=other"},
        {"hostname_in_certificate": "localhost;TrustServerCertificate=yes"},
        {"unsupported_option": True},
    ],
)
def test_invalid_config(override):
    with pytest.raises(ValidationError):
        MSSQLConfig(**({"host": "host", "username": "u", "password": "test"} | override))


def test_registry_skill_and_identifier_roundtrip(monkeypatch):
    registry = type(connector_registry)
    for name in ("_connectors", "_metadata", "_capabilities", "_uri_builders", "_context_resolvers"):
        monkeypatch.setattr(registry, name, getattr(registry, name).copy())
    register()
    assert connector_registry.get_metadata("sqlserver").parser_dialect == "tsql"
    parts = parse_identifier("[database].[Mixed.Schema].[a]]b]")
    assert parts == dict(catalog_name="", database_name="database", schema_name="Mixed.Schema", table_name="a]b")
    assert parse_identifier("db.sales_?.*") == dict(
        catalog_name="", database_name="db", schema_name="sales_?", table_name="*"
    )
    assert parse_identifier("[Mixed.DB]..[a.b]") == dict(
        catalog_name="", database_name="Mixed.DB", schema_name="", table_name="a.b"
    )
    eps = entry_points(group="datus.skills", name="mssql")
    assert len(eps) == 1
    content = (Path(next(iter(eps)).load()()) / "db-mssql-sql/SKILL.md").read_text()
    assert "name: db-mssql-sql" in content
    assert "OFFSET" in connector_registry.get_sql_generation_notes("mssql")()


@pytest.mark.parametrize("identifier", ["invalid.", "a..", "a...b", "a.b.c.d", "[unclosed"])
def test_invalid_identifier(identifier):
    with pytest.raises(ValueError):
        parse_identifier(identifier)
