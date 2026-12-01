"""Live tests use a dedicated catalog with CREATE SCHEMA permission.

DATABRICKS_HOST, DATABRICKS_WAREHOUSE_ID and DATABRICKS_CATALOG select the workspace.
Set DATABRICKS_AUTH_MODE and its credentials (DATABRICKS_TOKEN, DATABRICKS_CONFIG_PROFILE
or DATABRICKS_CLIENT_ID and DATABRICKS_CLIENT_SECRET). DATABRICKS_SCHEMA defaults to default.
"""

import os
import uuid

import pytest

from datus_databricks import DatabricksConfig, DatabricksConnector

pytestmark = pytest.mark.integration


@pytest.fixture(scope="session")
def config():
    from datus_databricks.tpch_data import environment_config

    if not os.environ.get("DATABRICKS_HOST"):
        pytest.skip("DATABRICKS_HOST is unset")
    base = environment_config()
    schema = "datus_test_" + uuid.uuid4().hex
    admin = DatabricksConnector(base)
    namespace = admin.quote_identifier(base.catalog) + "." + admin.quote_identifier(schema)
    try:
        result = admin.execute_ddl(f"CREATE SCHEMA {namespace}")
        assert result.success, result.error
        try:
            yield DatabricksConfig(**{**base.model_dump(), "schema": schema})
        finally:
            result = admin.execute_ddl(f"DROP SCHEMA {namespace} CASCADE")
            assert result.success, result.error
    finally:
        admin.close()


@pytest.fixture
def connector(config):
    db = DatabricksConnector(config)
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module")
def tpch_setup(config):
    from datus_databricks.tpch_data import initialize_tpch

    db = DatabricksConnector(config)
    try:
        initialize_tpch(db)
        yield db
    finally:
        db.close()
