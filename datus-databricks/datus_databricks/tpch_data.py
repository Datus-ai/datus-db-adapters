# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.
# See http://www.apache.org/licenses/LICENSE-2.0 for details.

"""Databricks TPC-H setup for a caller-selected Unity Catalog namespace."""

import os

from datus_db_core.testing.tpch import ROW_COUNTS, TPCH_TABLES, build_tpch_inserts

from .config import DatabricksConfig

TPCH_DDL = [
    """
    CREATE TABLE `tpch_region` (
        regionkey INT, name STRING, comment STRING
    ) USING DELTA
    """,
    """
    CREATE TABLE `tpch_nation` (
        nationkey INT, name STRING, regionkey INT, comment STRING
    ) USING DELTA
    """,
    """
    CREATE TABLE `tpch_customer` (
        custkey INT, name STRING, nationkey INT, acctbal DOUBLE, mktsegment STRING
    ) USING DELTA
    """,
    """
    CREATE TABLE `tpch_orders` (
        orderkey INT, custkey INT, orderstatus STRING, totalprice DOUBLE, orderdate STRING
    ) USING DELTA
    """,
    """
    CREATE TABLE `tpch_supplier` (
        suppkey INT, name STRING, nationkey INT, acctbal DOUBLE
    ) USING DELTA
    """,
]

TPCH_DATA = build_tpch_inserts(lambda t: f"`{t}`")

__all__ = ["TPCH_DDL", "TPCH_DATA", "TPCH_TABLES", "ROW_COUNTS"]


def environment_config(
    *,
    host=None,
    warehouse_id=None,
    http_path=None,
    catalog=None,
    schema=None,
    auth_mode=None,
    profile=None,
    access_token=None,
    client_id=None,
    client_secret=None,
):
    mode = auth_mode or os.environ.get("DATABRICKS_AUTH_MODE", "access_token")
    if not warehouse_id and not http_path:
        warehouse_id = os.environ.get("DATABRICKS_WAREHOUSE_ID")
        http_path = os.environ.get("DATABRICKS_HTTP_PATH")
    if mode == "access_token":
        access_token = access_token or os.environ.get("DATABRICKS_TOKEN")
    elif mode == "oauth_profile":
        profile = profile or os.environ.get("DATABRICKS_CONFIG_PROFILE")
    elif mode == "oauth_m2m":
        client_id = client_id or os.environ.get("DATABRICKS_CLIENT_ID")
        client_secret = client_secret or os.environ.get("DATABRICKS_CLIENT_SECRET")
    return DatabricksConfig(
        host=host or os.environ["DATABRICKS_HOST"],
        warehouse_id=warehouse_id,
        http_path=http_path,
        catalog=catalog or os.environ["DATABRICKS_CATALOG"],
        schema=schema or os.environ.get("DATABRICKS_SCHEMA", "default"),
        auth_mode=mode,
        access_token=access_token,
        profile=profile,
        client_id=client_id,
        client_secret=client_secret,
    )


def initialize_tpch(connector, *, drop=False):
    existing = set(connector.get_tables())
    conflicts = [name for name in TPCH_TABLES if connector.identifier(table_name=name) in existing]
    if conflicts and not drop:
        raise ValueError(f"TPC-H tables already exist: {', '.join(conflicts)}")
    for name in conflicts:
        result = connector.execute_ddl(f"DROP TABLE {connector.quote_identifier(name)}")
        if not result.success:
            raise RuntimeError(result.error)
    for statement in TPCH_DDL:
        result = connector.execute_ddl(statement)
        if not result.success:
            raise RuntimeError(result.error)
    for statement in TPCH_DATA:
        result = connector.execute_insert(statement)
        if not result.success:
            raise RuntimeError(result.error)
