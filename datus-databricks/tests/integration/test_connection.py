from contextlib import closing

import pytest

from datus_databricks import DatabricksConnector

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("warehouse_defaults", [False, True], ids=["configured", "warehouse-defaults"])
def test_warehouse_session(config, warehouse_defaults):
    target = config.model_copy(update={"catalog": None, "schema_name": None}) if warehouse_defaults else config
    with closing(DatabricksConnector(target)) as connector:
        result = connector.execute_query(
            "SELECT session_user() AS identity, current_catalog() AS catalog, current_schema() AS namespace",
            result_format="list",
        )
        assert result.success, result.error
        (row,) = result.sql_return
        assert row["identity"] and row["catalog"] and row["namespace"]
        assert connector.get_current_context() == {
            "catalog_name": row["catalog"],
            "database_name": row["namespace"],
            "schema_name": "",
        }
        if not warehouse_defaults:
            assert (row["catalog"], row["namespace"]) == (config.catalog, config.schema_name)
        if config.auth_mode == "oauth_m2m":
            assert row["identity"] == config.client_id
