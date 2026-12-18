# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.
# See http://www.apache.org/licenses/LICENSE-2.0 for details.

from unittest.mock import MagicMock, call, patch

import pandas as pd
import pytest
from pymysql.cursors import SSCursor
from sqlalchemy.exc import DBAPIError, OperationalError

from datus_db_core import CatalogSupportMixin, DatusDbException, DbImpersonation, MaterializedViewSupportMixin
from datus_starrocks import StarRocksConfig, StarRocksConnector

# ==================== Initialization Tests ====================


@pytest.mark.acceptance
def test_connector_initialization_with_config_object():
    """Test connector initialization with StarRocksConfig object."""
    config = StarRocksConfig(
        host="localhost",
        port=9030,
        username="test_user",
        password="test_pass",
        catalog="test_catalog",
        database="testdb",
    )

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        assert connector.starrocks_config == config
        assert connector.catalog_name == "test_catalog"
        assert connector.dialect == "starrocks"


@pytest.mark.acceptance
def test_connector_initialization_with_dict():
    """Test connector initialization with dict config."""
    config_dict = {
        "host": "192.168.1.100",
        "port": 9031,
        "username": "admin",
        "password": "secret",
        "catalog": "custom_catalog",
        "database": "mydb",
    }

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config_dict)

        assert isinstance(connector.starrocks_config, StarRocksConfig)
        assert connector.catalog_name == "custom_catalog"
        assert connector.dialect == "starrocks"


def test_connector_initialization_invalid_type():
    """Test that connector raises TypeError for invalid config type."""
    with pytest.raises(TypeError, match="config must be StarRocksConfig or dict"):
        StarRocksConnector("invalid_config")


def test_connector_stores_starrocks_config():
    """Test that connector stores StarRocksConfig object."""
    config = StarRocksConfig(username="test_user", catalog="my_catalog")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        assert hasattr(connector, "starrocks_config")
        assert connector.starrocks_config.catalog == "my_catalog"


def test_connector_passes_mysql_config_to_parent():
    """Test that connector converts and passes MySQLConfig to parent."""
    config = StarRocksConfig(
        host="localhost",
        port=9030,
        username="user",
        password="pass",
        database="db",
    )

    with patch("datus_mysql.MySQLConnector.__init__") as mock_init:
        StarRocksConnector(config)

        mock_init.assert_called_once()
        mysql_config = mock_init.call_args[0][0]
        assert mysql_config.host == "localhost"
        assert mysql_config.port == 9030
        assert mysql_config.username == "user"


# ==================== Catalog Functionality Unit Tests ====================


@pytest.mark.acceptance
def test_default_catalog_returns_default_catalog():
    """Test that default_catalog returns 'default_catalog'."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        assert connector.default_catalog() == "default_catalog"


def test_resolve_catalog_with_empty():
    """Test _resolve_catalog with empty string falls back to default."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.catalog_name = ""

        result = connector._resolve_catalog("")
        assert result == "default_catalog"


def test_resolve_catalog_with_def():
    """Test _resolve_catalog with 'def' string returns default."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        result = connector._resolve_catalog("def")
        assert result == "default_catalog"


def test_get_current_context_resolves_default_catalog():
    """Test current context exposes effective SQL coordinates."""
    config = StarRocksConfig(username="test_user", database="ac_manage")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        assert connector.get_current_context() == {
            "catalog_name": "default_catalog",
            "database_name": "ac_manage",
            "schema_name": "",
        }


def test_get_current_context_normalizes_def_catalog():
    """Test current context normalizes StarRocks catalog aliases."""
    config = StarRocksConfig(username="test_user", catalog="def", database="ac_manage")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.catalog_name = "def"

        assert connector.get_current_context()["catalog_name"] == "default_catalog"


def test_get_current_context_keeps_custom_catalog():
    """Test current context keeps configured non-default catalogs."""
    config = StarRocksConfig(username="test_user", catalog="external_catalog", database="analytics")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        assert connector.get_current_context() == {
            "catalog_name": "external_catalog",
            "database_name": "analytics",
            "schema_name": "",
        }


def test_resolve_catalog_preserves_custom():
    """Test _resolve_catalog preserves custom catalog."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        result = connector._resolve_catalog("my_catalog")
        assert result == "my_catalog"


@pytest.mark.acceptance
def test_switch_catalog_updates_catalog_name():
    """Test that switch_catalog updates catalog_name via switch_context."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        connector.switch_catalog("new_catalog")

        assert connector.catalog_name == "new_catalog"


def test_switch_catalog_calls_switch_context():
    """Test that switch_catalog calls switch_context."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.switch_context = MagicMock()

        connector.switch_catalog("target_catalog")

        connector.switch_context.assert_called_once_with(catalog_name="target_catalog")


def test_resolve_catalog_falls_back_to_connector_catalog():
    """Test _resolve_catalog uses connector's catalog_name when no arg given."""
    config = StarRocksConfig(username="test_user", catalog="configured_catalog")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        result = connector._resolve_catalog("")
        assert result == "configured_catalog"


def test_resolve_catalog_arg_takes_precedence():
    """Test _resolve_catalog uses explicit arg over connector catalog."""
    config = StarRocksConfig(username="test_user", catalog="configured_catalog")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        result = connector._resolve_catalog("explicit_catalog")
        assert result == "explicit_catalog"


# ==================== full_name() Method Tests ====================


@pytest.mark.acceptance
def test_full_name_with_catalog_and_database():
    """Test full_name with catalog, database, and table."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        result = connector.full_name(catalog_name="my_catalog", database_name="my_db", table_name="my_table")

        assert result == "`my_catalog`.`my_db`.`my_table`"


def test_full_name_with_catalog_only():
    """Test full_name with catalog and table only."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        result = connector.full_name(catalog_name="my_catalog", table_name="my_table")

        assert result == "`my_table`"


def test_full_name_with_database_no_catalog():
    """Test full_name with database and table, no explicit catalog (uses default)."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        result = connector.full_name(database_name="my_db", table_name="my_table")

        # Empty catalog is reset to default_catalog, so result includes it
        assert result == "`default_catalog`.`my_db`.`my_table`"


def test_full_name_table_only():
    """Test full_name with table only."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        result = connector.full_name(table_name="my_table")

        assert result == "`my_table`"


def test_full_name_resets_empty_catalog_to_default():
    """Test full_name resets empty catalog to default."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        result = connector.full_name(catalog_name="", database_name="db", table_name="table")

        # Empty catalog is reset to default_catalog
        assert result == "`default_catalog`.`db`.`table`"


@pytest.mark.acceptance
def test_full_name_quotes_identifiers():
    """Test full_name adds backticks to identifiers."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        result = connector.full_name(catalog_name="catalog", database_name="database", table_name="table")

        assert result.count("`") == 6  # 3 pairs of backticks


def test_full_name_with_special_characters():
    """Test full_name with special characters in names."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        result = connector.full_name(
            catalog_name="test-catalog",
            database_name="test_db",
            table_name="test-table",
        )

        assert "`test-catalog`" in result
        assert "`test_db`" in result
        assert "`test-table`" in result


# ==================== _sqlalchemy_schema() Tests ====================


def test_sqlalchemy_schema_with_catalog_and_database():
    """Test _sqlalchemy_schema returns catalog.database format."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.database_name = "my_db"
        connector.catalog_name = "my_catalog"

        result = connector._sqlalchemy_schema(catalog_name="test_catalog", database_name="test_db")

        assert result == "test_catalog.test_db"


def test_sqlalchemy_schema_with_catalog_only():
    """Test _sqlalchemy_schema returns None when no database."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.database_name = None
        connector.catalog_name = "my_catalog"

        result = connector._sqlalchemy_schema(catalog_name="test_catalog")

        assert result is None


def test_sqlalchemy_schema_uses_catalog_without_registry_state():
    """Test _sqlalchemy_schema always includes catalog for direct connector usage."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.catalog_name = "my_catalog"
        connector.database_name = "my_db"

        result = connector._sqlalchemy_schema(database_name="test_db")

        assert result == "my_catalog.test_db"


def test_sqlalchemy_schema_uses_default_catalog():
    """Test _sqlalchemy_schema uses default catalog when not specified."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.database_name = "my_db"
        connector.catalog_name = None

        result = connector._sqlalchemy_schema(database_name="test_db")

        assert "default_catalog" in result
        assert result == "default_catalog.test_db"


# ==================== close() Method PyMySQL Error Handling Tests ====================


@pytest.mark.acceptance
def test_do_switch_context_catalog():
    """do_switch_context executes SET CATALOG on the given connection."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        mock_conn = MagicMock()

        connector.do_switch_context(mock_conn, catalog_name="new_catalog")

        mock_conn.execute.assert_called_once()
        mock_conn.commit.assert_called_once()

        sql_arg = str(mock_conn.execute.call_args[0][0].text)
        assert "SET CATALOG" in sql_arg
        assert "new_catalog" in sql_arg


def test_do_switch_context_database():
    """do_switch_context executes USE on the given connection."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        mock_conn = MagicMock()

        connector.do_switch_context(mock_conn, database_name="new_db")

        mock_conn.execute.assert_called_once()
        mock_conn.commit.assert_called_once()

        sql_arg = str(mock_conn.execute.call_args[0][0].text)
        assert "USE" in sql_arg
        assert "new_db" in sql_arg


def test_do_switch_context_catalog_and_database():
    """do_switch_context handles both catalog and database on the given connection."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        mock_conn = MagicMock()

        connector.do_switch_context(mock_conn, catalog_name="cat", database_name="db")

        # Two execute calls: SET CATALOG + USE
        assert mock_conn.execute.call_count == 2
        assert mock_conn.commit.call_count == 2


def test_set_catalog():
    """connector.execute('set catalog ...') updates catalog_name via execute_content_set."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        mock_conn = MagicMock()
        engine = MagicMock()
        engine.connect.return_value = mock_conn
        connector.engine = engine
        connector._owns_engine = True
        assert connector.catalog_name == "default_catalog"

        connector.execute(input_params={"sql_query": "set catalog cat"})
        assert connector.catalog_name == "cat"

        connector.execute(input_params={"sql_query": "set catalog default_catalog"})
        assert connector.catalog_name == "default_catalog"


def test_init_normalizes_def_catalog():
    """config.catalog='def' should be treated as default (no catalog switch needed)."""
    config = StarRocksConfig(username="test_user", catalog="def", database="mydb")

    with patch("datus_mysql.MySQLConnector.__init__") as mock_init:
        connector = StarRocksConnector(config)

        # 'def' is default, so database should be in the MySQL connection string
        mysql_config = mock_init.call_args[0][0]
        assert mysql_config.database == "mydb"
        assert connector._deferred_database == ""


def test_close_ignores_struct_pack_error():
    """Test close ignores struct.pack error."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.engine = None

        with patch(
            "datus_mysql.MySQLConnector.close",
            side_effect=Exception("struct.pack error"),
        ):
            # Should not raise exception
            connector.close()
            assert connector.engine is None


def test_close_ignores_com_quit_error():
    """Test close ignores COM_QUIT error."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.engine = None

        with patch(
            "datus_mysql.MySQLConnector.close",
            side_effect=Exception("COMMAND.COM_QUIT failed"),
        ):
            # Should not raise exception
            connector.close()
            assert connector.engine is None


def test_close_ignores_required_argument_error():
    """Test close ignores 'required argument is not an integer' error."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.engine = None

        with patch(
            "datus_mysql.MySQLConnector.close",
            side_effect=Exception("required argument is not an integer"),
        ):
            # Should not raise exception
            connector.close()
            assert connector.engine is None


def test_close_clears_engine_on_pymysql_error():
    """Test close clears engine on PyMySQL error."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.engine = None

        with patch("datus_mysql.MySQLConnector.close", side_effect=Exception("struct.error")):
            connector.close()
            assert connector.engine is None


def test_close_disposes_engine_on_error():
    """Test close disposes engine on PyMySQL error."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        mock_engine = MagicMock()
        connector.engine = mock_engine

        with patch("datus_mysql.MySQLConnector.close", side_effect=Exception("struct.pack")):
            connector.close()

            # Engine should be disposed and set to None
            mock_engine.dispose.assert_called_once()
            assert connector.engine is None


def test_close_reraises_unexpected_errors():
    """Test close reraises unexpected errors."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.engine = None

        with patch(
            "datus_mysql.MySQLConnector.close",
            side_effect=Exception("Unexpected error"),
        ):
            with pytest.raises(Exception, match="Unexpected error"):
                connector.close()


# ==================== Utility Method Tests ====================


def test_to_dict_includes_catalog():
    """Test to_dict includes catalog field."""
    config = StarRocksConfig(username="test_user", catalog="my_catalog")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.host = "localhost"
        connector.port = 9030
        connector.username = "test_user"
        connector.database_name = "testdb"

        result = connector.to_dict()

        assert result["db_type"] == "starrocks"
        assert result["catalog"] == "my_catalog"
        assert result["host"] == "localhost"
        assert result["port"] == 9030


def test_get_type_returns_starrocks():
    """Test get_type returns STARROCKS."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        assert connector.get_type() == "starrocks"


def test_context_manager_support():
    """Test connector supports context manager protocol."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
        connector.connect = MagicMock()
        connector.close = MagicMock()

        # Test context manager
        with connector as conn:
            assert conn is connector
            connector.connect.assert_called_once()

        connector.close.assert_called_once()


# ==================== Mixin Interface Tests ====================


@pytest.mark.acceptance
def test_implements_catalog_support_mixin():
    """Test connector implements CatalogSupportMixin."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        assert isinstance(connector, CatalogSupportMixin)


def test_implements_materialized_view_support_mixin():
    """Test connector implements MaterializedViewSupportMixin."""
    config = StarRocksConfig(username="test_user")

    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)

        assert isinstance(connector, MaterializedViewSupportMixin)


# ==================== Metadata Fallback Tests ====================


def _connector_for_metadata(database="testdb", catalog="default_catalog"):
    """Build a connector whose SQL execution is fully mocked."""
    config = StarRocksConfig(username="test_user", catalog=catalog, database=database)
    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(config)
    connector.dialect = "starrocks"
    connector.catalog_name = catalog
    connector.database_name = database
    connector.connect = MagicMock()
    return connector


@pytest.mark.acceptance
def test_get_views_falls_back_to_show_when_information_schema_fails():
    """A server-side metadata timeout leaves SHOW able to list plain views."""
    connector = _connector_for_metadata()

    def fake_execute(sql, **kwargs):
        if "information_schema" in sql:
            raise RuntimeError("call frontend service failed: THRIFT_EAGAIN (timed out)")
        if sql.startswith("SHOW FULL TABLES"):
            return pd.DataFrame({"Tables_in_testdb": ["orders", "v_orders"], "Table_type": ["BASE TABLE", "VIEW"]})
        if sql.startswith("SHOW MATERIALIZED VIEWS"):
            return pd.DataFrame({"id": [], "database_name": [], "name": []})
        raise AssertionError(f"unexpected query: {sql}")

    connector._execute_pandas = MagicMock(side_effect=fake_execute)

    assert connector.get_views(database_name="testdb") == ["v_orders"]
    sql = [entry.args[0] for entry in connector._execute_pandas.call_args_list]
    assert "information_schema.VIEWS" in sql[0]
    assert sql[1:] == [
        "SHOW FULL TABLES FROM `default_catalog`.`testdb`",
        "SHOW MATERIALIZED VIEWS FROM `default_catalog`.`testdb`",
    ]


@pytest.mark.acceptance
@pytest.mark.parametrize("show_failure", ["unsupported syntax", "unknown database", "missing type column"])
def test_get_tables_falls_back_to_information_schema(show_failure):
    """Only a typed SHOW listing can satisfy a table request."""
    connector = _connector_for_metadata(catalog="external")
    qualified_show = "SHOW FULL TABLES FROM `external`.`testdb`"
    bare_show = "SHOW FULL TABLES FROM `testdb`"

    def execute(sql, **kwargs):
        if sql in (qualified_show, bare_show):
            if show_failure == "missing type column":
                return pd.DataFrame({"Tables_in_testdb": ["wrong_table", "v_orders"]})
            raise RuntimeError(show_failure)
        assert "FROM `external`.information_schema.TABLES" in sql
        assert "TABLE_SCHEMA = 'testdb'" in sql
        return pd.DataFrame({"TABLE_SCHEMA": ["testdb"], "TABLE_NAME": ["orders"]})

    connector._execute_pandas = MagicMock(side_effect=execute)

    assert connector.get_tables(database_name="testdb") == ["orders"]
    queries = [entry.args[0] for entry in connector._execute_pandas.call_args_list]
    assert queries[:-1] == ([qualified_show] if show_failure == "missing type column" else [qualified_show, bare_show])
    assert "information_schema.TABLES" in queries[-1]


@pytest.mark.acceptance
def test_get_tables_raises_information_schema_error_after_show_fails():
    """Report the final metadata error after exhausting the two FULL TABLES spellings."""
    connector = _connector_for_metadata()
    metadata_error = RuntimeError("thrift timeout")

    def fake_execute(sql, **kwargs):
        if sql.startswith("SHOW TABLES"):
            return pd.DataFrame({"Tables_in_testdb": ["orders", "v_orders"]})
        if sql.startswith("SHOW FULL TABLES"):
            raise RuntimeError("SHOW FULL TABLES unsupported")
        assert "information_schema.TABLES" in sql
        raise metadata_error

    connector._execute_pandas = MagicMock(side_effect=fake_execute)

    with pytest.raises(RuntimeError, match="thrift timeout") as exc:
        connector.get_tables(database_name="testdb")
    assert exc.value is metadata_error
    qualified_show, bare_show, info_query = [entry.args[0] for entry in connector._execute_pandas.call_args_list]
    assert qualified_show == "SHOW FULL TABLES FROM `default_catalog`.`testdb`"
    assert bare_show == "SHOW FULL TABLES FROM `testdb`"
    assert "information_schema.TABLES" in info_query


@pytest.mark.acceptance
@pytest.mark.parametrize("error_type", [DBAPIError, OperationalError])
def test_get_tables_propagates_invalidated_show_connection(error_type):
    """A lost socket must stop SHOW before either a retry or an information_schema query."""
    connector = StarRocksConnector({"username": "u", "database": "testdb"})
    sql = "SHOW FULL TABLES FROM `default_catalog`.`testdb`"
    error = error_type(sql, None, OSError("lost connection"), connection_invalidated=True)
    engine = MagicMock()
    driver_conn = engine.connect.return_value
    driver_conn.exec_driver_sql.side_effect = error
    connector.engine = engine

    try:
        with patch.object(connector, "_ensure_engine", return_value=engine):
            with pytest.raises(DatusDbException, match="lost connection") as exc:
                connector.get_tables(database_name="testdb")

        assert exc.value.__cause__ is error
        driver_conn.exec_driver_sql.assert_called_once_with(sql, execution_options={"no_parameters": True})
    finally:
        connector.close()

    assert connector.engine is None
    engine.dispose.assert_called_once_with()


def test_get_tables_propagates_direct_invalidated_show_error():
    connector = _connector_for_metadata()
    sql = "SHOW FULL TABLES FROM `default_catalog`.`testdb`"
    error = DBAPIError(sql, None, OSError("lost connection"), connection_invalidated=True)
    connector._execute_pandas = MagicMock(side_effect=error)

    with pytest.raises(DBAPIError, match="lost connection") as exc:
        connector.get_tables(database_name="testdb")

    assert exc.value is error
    connector._execute_pandas.assert_called_once_with(sql, catalog_name="default_catalog")


def test_get_tables_across_databases_uses_information_schema():
    connector = _connector_for_metadata(database="")
    connector._execute_pandas = MagicMock(
        return_value=pd.DataFrame({"TABLE_SCHEMA": ["sales", "staging"], "TABLE_NAME": ["orders", "orders"]})
    )

    assert connector.get_tables() == ["sales.orders", "staging.orders"]
    connector._execute_pandas.assert_called_once()
    sql = connector._execute_pandas.call_args.args[0]
    assert "FROM `default_catalog`.information_schema.TABLES" in sql
    assert "TABLE_SCHEMA NOT IN" in sql


@pytest.mark.acceptance
def test_get_tables_reraises_without_database_to_show():
    """SHOW needs a database; without one the original error is the only truth."""
    connector = _connector_for_metadata(database="")
    connector._execute_pandas = MagicMock(side_effect=RuntimeError("thrift timeout"))

    with pytest.raises(RuntimeError, match="thrift timeout"):
        connector.get_tables()
    connector._execute_pandas.assert_called_once()
    assert "information_schema.TABLES" in connector._execute_pandas.call_args.args[0]


@pytest.mark.acceptance
def test_show_tables_retries_without_catalog_qualifier():
    """Catalog-qualified SHOW is version-dependent; the bare form is retried."""
    connector = _connector_for_metadata()
    connector._execute_pandas = MagicMock(
        side_effect=[
            RuntimeError("catalog qualification rejected"),
            pd.DataFrame({"Tables_in_testdb": ["orders"], "Table_type": ["BASE TABLE"]}),
        ]
    )

    assert connector.get_tables(database_name="testdb") == ["orders"]
    assert connector._execute_pandas.call_args_list == [
        call("SHOW FULL TABLES FROM `default_catalog`.`testdb`", catalog_name="default_catalog"),
        call("SHOW FULL TABLES FROM `testdb`", catalog_name="default_catalog"),
    ]


# ==================== Connection Reuse Tests ====================


@pytest.mark.acceptance
def test_test_connection_keeps_a_shared_engine_alive():
    """Connectors are cached and shared — the probe must not dispose the engine."""
    connector = _connector_for_metadata()
    connector.engine = MagicMock()
    connector._owns_engine = True
    connector.close = MagicMock()

    with patch("datus_sqlalchemy.SQLAlchemyConnector.test_connection", return_value=True):
        assert connector.test_connection() is True

    connector.close.assert_not_called()


@pytest.mark.acceptance
def test_test_connection_closes_an_engine_it_opened():
    """A probe that brought the engine up itself still cleans up after."""
    connector = _connector_for_metadata()
    connector.engine = None
    connector._owns_engine = False
    connector.close = MagicMock()

    with patch("datus_sqlalchemy.SQLAlchemyConnector.test_connection", return_value=True):
        assert connector.test_connection() is True

    connector.close.assert_called_once()


@pytest.mark.acceptance
def test_get_schema_falls_back_to_show_full_columns():
    """Column lookups hit the same FE thrift path; SHOW answers when it times out."""
    connector = _connector_for_metadata()

    def fake_execute(sql, **kwargs):
        if "INFORMATION_SCHEMA" in sql.upper():
            raise RuntimeError("call frontend service failed: THRIFT_EAGAIN (timed out)")
        if sql.startswith("SHOW FULL COLUMNS FROM `default_catalog`.`testdb`.`orders`"):
            return pd.DataFrame(
                {
                    "Field": ["id", "amount"],
                    "Type": ["bigint(20)", "decimal(10,2)"],
                    "Null": ["NO", "YES"],
                    "Key": ["PRI", ""],
                    "Default": [None, "0.00"],
                    "Comment": ["primary key", ""],
                }
            )
        raise AssertionError(f"unexpected query: {sql}")

    connector._execute_pandas = MagicMock(side_effect=fake_execute)

    columns = connector.get_schema(database_name="testdb", table_name="orders")

    assert [c["name"] for c in columns] == ["id", "amount"]
    assert columns[0]["pk"] is True
    assert columns[0]["nullable"] is False
    assert columns[1]["nullable"] is True
    assert columns[1]["default_value"] == "0.00"
    assert columns[0]["comment"] == "primary key"


@pytest.mark.acceptance
def test_get_schema_reraises_when_show_also_fails():
    """A blanket failure must surface, not masquerade as a column-less table."""
    connector = _connector_for_metadata()
    connector._execute_pandas = MagicMock(side_effect=RuntimeError("connection reset"))

    with pytest.raises(RuntimeError, match="connection reset"):
        connector.get_schema(database_name="testdb", table_name="orders")


@pytest.mark.acceptance
def test_show_tables_stays_inside_the_requested_catalog():
    """Two catalogs can hold a same-named database; SHOW must use the requested catalog."""
    connector = _connector_for_metadata(database="dbx", catalog="catalog_a")
    tables_by_catalog = {
        "catalog_a": ["orders_a"],
        "catalog_b": ["orders_b"],
    }

    def fake_execute(sql, catalog_name="", **kwargs):
        if not sql.startswith("SHOW FULL TABLES"):
            raise AssertionError(f"unexpected query: {sql}")
        # A qualified name wins; otherwise the session catalog decides, and that is
        # exactly what catalog_name has to carry.
        for catalog in tables_by_catalog:
            if f"`{catalog}`." in sql:
                effective = catalog
                break
        else:
            effective = catalog_name
        if effective not in tables_by_catalog:
            raise AssertionError(f"query ran without a catalog: {sql!r} catalog_name={catalog_name!r}")
        names = tables_by_catalog[effective]
        return pd.DataFrame({"Tables_in_dbx": names, "Table_type": ["BASE TABLE"] * len(names)})

    connector._execute_pandas = MagicMock(side_effect=fake_execute)

    assert connector.get_tables(catalog_name="catalog_b", database_name="dbx") == ["orders_b"]
    assert connector.get_tables(catalog_name="catalog_a", database_name="dbx") == ["orders_a"]
    assert connector._execute_pandas.call_args_list == [
        call("SHOW FULL TABLES FROM `catalog_b`.`dbx`", catalog_name="catalog_b"),
        call("SHOW FULL TABLES FROM `catalog_a`.`dbx`", catalog_name="catalog_a"),
    ]


@pytest.mark.acceptance
def test_test_connection_keeps_an_engine_it_does_not_own():
    """An engine attached from elsewhere is even less ours to dispose."""
    connector = _connector_for_metadata()
    connector.engine = MagicMock()
    connector._owns_engine = False
    connector.close = MagicMock()

    with patch("datus_sqlalchemy.SQLAlchemyConnector.test_connection", return_value=True):
        assert connector.test_connection() is True

    connector.close.assert_not_called()


# ==================== information_schema SHOW-fallback Tests ====================


def _fallback_connector(execute_pandas_side_effect):
    """Connector with a mocked engine whose information_schema listing fails."""
    with patch("datus_mysql.MySQLConnector.__init__", return_value=None):
        connector = StarRocksConnector(
            {
                "host": "localhost",
                "port": 9030,
                "username": "u",
                "password": "p",
                "catalog": "default_catalog",
                "database": "test",
            }
        )
    connector.database_name = "test"
    connector.connect = MagicMock()
    connector._execute_pandas = MagicMock(side_effect=execute_pandas_side_effect)
    return connector


def _show_full_tables_frame():
    return pd.DataFrame(
        {
            "Tables_in_test": ["base_table", "plain_view", "async_mv"],
            "Table_type": ["BASE TABLE", "VIEW", "VIEW"],
        }
    )


def test_show_fallback_excludes_materialized_views_from_views():
    """SHOW FULL TABLES reports MVs as VIEW; the fallback must subtract them.

    MVs carry Table_type='VIEW' in SHOW FULL TABLES yet are absent from
    information_schema.views, so without the SHOW MATERIALIZED VIEWS subtraction
    the fallback silently reports MVs as plain views.
    """

    def fake(sql, **kwargs):
        if "information_schema" in sql:
            raise RuntimeError("THRIFT_EAGAIN")
        if sql.startswith("SHOW FULL TABLES FROM"):
            return _show_full_tables_frame()
        if sql.startswith("SHOW MATERIALIZED VIEWS FROM"):
            return pd.DataFrame({"id": [1], "database_name": ["test"], "name": ["async_mv"]})
        raise AssertionError(f"unexpected SQL: {sql}")

    connector = _fallback_connector(fake)
    assert connector.get_views(database_name="test", strict=True) == ["plain_view"]


@pytest.mark.acceptance
@pytest.mark.parametrize(
    ("database_name", "expected"),
    [("testdb", ["base_table", "external_table"]), ("", ["testdb.base_table", "testdb.external_table"])],
    ids=["explicit-database", "configured-database"],
)
def test_get_tables_uses_typed_show_listing(database_name, expected):
    """SHOW returns both table type spellings and excludes views, including MVs."""
    connector = _connector_for_metadata()
    engine_calls = MagicMock()
    engine_calls.attach_mock(connector.connect, "connect")
    connector._execute_pandas = engine_calls.execute_pandas
    connector._execute_pandas.return_value = pd.DataFrame(
        {
            "Tables_in_testdb": ["external_table", "plain_view", "async_mv", "base_table"],
            "Table_type": ["TABLE", "VIEW", "VIEW", "BASE TABLE"],
        }
    )

    assert connector.get_tables(database_name=database_name) == expected
    assert engine_calls.mock_calls == [
        call.connect(),
        call.execute_pandas("SHOW FULL TABLES FROM `default_catalog`.`testdb`", catalog_name="default_catalog"),
    ]


def test_get_tables_accepts_empty_typed_show_listing():
    connector = _connector_for_metadata()
    connector._execute_pandas = MagicMock(return_value=pd.DataFrame(columns=["Tables_in_testdb", "Table_type"]))

    assert connector.get_tables() == []
    connector._execute_pandas.assert_called_once_with(
        "SHOW FULL TABLES FROM `default_catalog`.`testdb`", catalog_name="default_catalog"
    )


def test_show_fallback_view_listing_gives_up_when_mvs_cannot_be_enumerated():
    """An incomplete SHOW fallback must report the original metadata failure."""

    def fake(sql, **kwargs):
        if "information_schema" in sql:
            raise RuntimeError("THRIFT_EAGAIN")
        if sql.startswith("SHOW FULL TABLES FROM"):
            return _show_full_tables_frame()
        if sql.startswith("SHOW MATERIALIZED VIEWS FROM"):
            raise RuntimeError("SHOW MATERIALIZED VIEWS unsupported")
        raise AssertionError(f"unexpected SQL: {sql}")

    connector = _fallback_connector(fake)
    assert connector.get_views(database_name="test") == []
    with pytest.raises(RuntimeError, match="THRIFT_EAGAIN"):
        connector.get_views(database_name="test", strict=True)


def test_materialized_view_listing_raises_if_both_queries_fail():
    connector = _connector_for_metadata()

    def fail_metadata(sql, **kwargs):
        if "information_schema.materialized_views" in sql.lower():
            raise RuntimeError("metadata query timed out")
        assert sql.startswith("SHOW MATERIALIZED VIEWS FROM")
        raise RuntimeError("SHOW failed")

    connector._execute_pandas = MagicMock(side_effect=fail_metadata)
    assert connector.get_materialized_views(database_name="testdb") == []
    with pytest.raises(RuntimeError, match="metadata query timed out"):
        connector.get_materialized_views(database_name="testdb", strict=True)


def test_strict_materialized_view_listing_can_fall_back_to_show():
    def read_metadata(sql, **kwargs):
        if "information_schema.materialized_views" in sql.lower():
            raise RuntimeError("metadata query timed out")
        assert sql.startswith("SHOW MATERIALIZED VIEWS FROM")
        return pd.DataFrame({"id": [1], "database_name": ["test"], "name": ["orders_mv"]})

    connector = _fallback_connector(read_metadata)
    assert connector.get_materialized_views(database_name="test", strict=True) == ["orders_mv"]


@pytest.mark.parametrize(
    ("method", "metadata_table"),
    [("get_views", "views"), ("get_materialized_views", "materialized_views")],
)
def test_strict_view_listing_accepts_an_empty_result(method, metadata_table):
    def read_metadata(sql, **kwargs):
        assert f"information_schema.{metadata_table}" in sql.lower()
        return pd.DataFrame({"TABLE_SCHEMA": [], "TABLE_NAME": []})

    connector = _fallback_connector(read_metadata)
    assert getattr(connector, method)(database_name="test", strict=True) == []
    connector._execute_pandas.assert_called_once()


def test_full_sampling_keeps_table_rows_when_view_listing_fails():
    connector = _fallback_connector(
        [
            pd.DataFrame({"Tables_in_test": ["orders"], "Table_type": ["BASE TABLE"]}),
            RuntimeError("view metadata unavailable"),
            RuntimeError("qualified view fallback failed"),
            RuntimeError("bare view fallback failed"),
            pd.DataFrame({"TABLE_SCHEMA": [], "TABLE_NAME": []}),
            pd.DataFrame({"id": [701]}),
        ]
    )
    with patch.object(connector, "_inspector"):
        samples = connector.get_sample_rows(database_name="test", table_type="full")

    assert [(sample["table_name"], sample["sample_rows"]) for sample in samples] == [("orders", "id\n701\n")]
    tables, views, qualified_show, bare_show, materialized_views, sample = [
        entry.args[0] for entry in connector._execute_pandas.call_args_list
    ]
    assert tables == qualified_show == "SHOW FULL TABLES FROM `default_catalog`.`test`"
    assert "information_schema.VIEWS" in views
    assert bare_show == "SHOW FULL TABLES FROM `test`"
    assert "information_schema.MATERIALIZED_VIEWS" in materialized_views
    assert sample == "SELECT * FROM `default_catalog`.`test`.`orders` LIMIT 5"


def test_get_schema_queries_catalog_qualified_information_schema():
    """An explicit catalog must reach the SQL — bare INFORMATION_SCHEMA resolves
    in the session catalog and silently ignores the argument."""

    captured = []

    def fake(sql, **kwargs):
        captured.append(sql)
        return pd.DataFrame({"Field": [], "Type": [], "Null": [], "Key": [], "Default": [], "Comment": []})

    connector = _fallback_connector(fake)
    connector.get_schema(catalog_name="hive_cat", database_name="db1", table_name="t1")

    assert len(captured) == 1
    assert "`hive_cat`.information_schema.columns" in captured[0]


@pytest.mark.acceptance
@pytest.mark.parametrize("fallback", [False, True])
def test_targeted_ddl_keeps_names_and_catalog_scoped_in_primary_and_fallback(fallback):
    queries = []

    def execute(sql, **kwargs):
        queries.append(sql)
        if "information_schema" in sql:
            assert "FROM `requested`.information_schema.TABLES" in sql
            assert "TABLE_SCHEMA = 'dbx'" in sql and "TABLE_NAME IN ('orders')" in sql
            if fallback:
                raise RuntimeError("THRIFT_EAGAIN")
            return pd.DataFrame({"TABLE_SCHEMA": ["dbx"], "TABLE_NAME": ["orders"]})
        if sql.startswith("SHOW FULL TABLES"):
            assert sql == "SHOW FULL TABLES FROM `requested`.`dbx` LIKE 'orders'"
            assert kwargs["catalog_name"] == "requested"
            return pd.DataFrame({"Tables_in_dbx": ["orders"], "Table_type": ["BASE TABLE"]})
        assert sql == "SHOW CREATE TABLE `requested`.`dbx`.`orders`"
        return pd.DataFrame({"Table": ["orders"], "Create Table": ["CREATE TABLE orders (id BIGINT)"]})

    connector = _fallback_connector(execute)
    result = connector.get_tables_with_ddl(tables=["orders"], catalog_name="requested", database_name="dbx")
    assert result == [
        {
            "identifier": "requested.dbx.orders",
            "catalog_name": "requested",
            "schema_name": "",
            "database_name": "dbx",
            "table_name": "orders",
            "table_type": "table",
            "definition": "CREATE TABLE orders (id BIGINT)",
        }
    ]
    assert len(queries) == (3 if fallback else 2)
    assert "information_schema.TABLES" in queries[0]


@pytest.mark.acceptance
def test_targeted_ddl_escapes_identifier_and_name_filter():
    queries = []
    name = "order'`s"

    def execute(sql, **kwargs):
        queries.append(sql)
        if "information_schema" in sql:
            assert "TABLE_NAME IN ('order''`s')" in sql
            return pd.DataFrame({"TABLE_SCHEMA": ["db`x"], "TABLE_NAME": [name]})
        assert sql == "SHOW CREATE TABLE `default_catalog`.`db``x`.`order'``s`"
        return pd.DataFrame({"Table": [name], "Create Table": ["CREATE TABLE quoted_name (id BIGINT)"]})

    connector = _fallback_connector(execute)
    result = connector.get_tables_with_ddl(tables=[name], database_name="db`x")
    assert result[0]["table_name"] == name and result[0]["definition"] == "CREATE TABLE quoted_name (id BIGINT)"
    assert len(queries) == 2


def test_impersonation_invalid_starrocks_target_never_reaches_driver():
    from types import SimpleNamespace

    connector = StarRocksConnector({"username": "service"})
    try:
        with (
            patch("pymysql.connections.Connection.connect") as driver,
            patch.object(connector, "_ensure_engine") as engine,
        ):
            with pytest.raises(DatusDbException, match="impersonation target"):
                connector.execute_query("SELECT 1", impersonation=SimpleNamespace(mode="user", target="alice@"))
            engine.assert_not_called()
            driver.assert_not_called()
    finally:
        connector.close()


def test_impersonation_starrocks_blocks_user_sql_before_connecting():
    from types import SimpleNamespace

    connector = StarRocksConnector({"username": "service"})
    try:
        with (
            patch("pymysql.connections.Connection.connect") as driver,
            patch.object(connector, "_ensure_engine") as engine,
        ):
            with pytest.raises(DatusDbException, match="read-only"):
                connector.execute(
                    {"sql_query": "EXECUTE AS 'admin'@'%' WITH NO REVERT"},
                    impersonation=SimpleNamespace(mode="user", target="alice"),
                )
            engine.assert_not_called()
            driver.assert_not_called()
    finally:
        connector.close()


@pytest.mark.parametrize("stop_after", ["header", "row", "exhaustion"])
def test_impersonated_csv_iterator_streams_and_releases_cursor(stop_after):
    connector = StarRocksConnector({"username": "service"})
    sql = "SELECT id FROM t"
    try:
        with patch("datus_starrocks.connector.ImpersonatedConnection") as connect:
            raw = connect.return_value
            cursor = MagicMock(spec=SSCursor, description=[("id",)])
            cursor.__enter__.return_value = cursor
            cursor.fetchone.side_effect = [(1,), (2,), (3,), None]
            cursor.__iter__.return_value = iter(cursor.fetchone, None)
            buffered = MagicMock(description=[("id",)])
            buffered.fetchall.return_value = [(4,)]
            raw.cursor.side_effect = [cursor, buffered]
            buffered.__enter__.return_value = buffered

            with connector.impersonated_session(DbImpersonation("user", "alice")):
                stream = connector.execute_csv_iterator(sql, max_rows=2)
                try:
                    header = next(stream)
                    raw.cursor.assert_called_once_with(SSCursor)
                    assert tuple(header) == ("id",)
                    cursor.execute.assert_called_once_with(sql)
                    cursor.fetchone.assert_not_called()
                    if stop_after != "header":
                        assert tuple(next(stream)) == (1,)
                        assert cursor.fetchone.call_count == 2
                    if stop_after == "exhaustion":
                        assert tuple(next(stream)) == (2,)
                        assert cursor.fetchone.call_count == 2
                        assert [tuple(row) for row in stream] == [(3,)]
                        assert cursor.fetchone.call_count == 4
                        cursor.close.assert_called_once_with()
                finally:
                    stream.close()

                cursor.fetchall.assert_not_called()
                cursor.close.assert_called_once_with()
                raw.close.assert_not_called()
                assert connector.execute_query("SELECT 4", result_format="list").sql_return == [{"id": 4}]
                assert raw.cursor.call_args_list == [call(SSCursor), call()]
            raw.close.assert_called_once_with()
            connect.assert_called_once()
    finally:
        connector.close()
