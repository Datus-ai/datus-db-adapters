from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest
from sqlalchemy.exc import ProgrammingError

from datus_databricks import DatabricksConfig, DatabricksConnector


def _oauth_config(**overrides):
    values = {
        "host": "adb-1.19.azuredatabricks.net",
        "warehouse_id": "abc",
        "catalog": "main",
        "schema": "analytics",
        "profile": "dev",
    }
    values.update(overrides)
    return DatabricksConfig(**values)


@pytest.fixture
def connector():
    return DatabricksConnector(_oauth_config())


def test_connector_keeps_token_out_of_the_url(connector):
    assert connector.catalog_name == "main"
    assert connector.database_name == ""
    assert connector.schema_name == "analytics"
    assert connector.dialect == "databricks"
    assert "abc" in connector.connection_string
    assert "access_token" not in connector.connection_string
    assert connector.to_dict() == {
        "db_type": "databricks",
        "host": "adb-1.19.azuredatabricks.net",
        "http_path": "/sql/1.0/warehouses/abc",
        "catalog": "main",
        "schema": "analytics",
        "auth_mode": "oauth_profile",
        "profile": "dev",
    }


@pytest.fixture
def profile_file(tmp_path, monkeypatch):
    path = tmp_path / "databrickscfg"
    path.write_text(
        "[DEFAULT]\nhost = https://other.invalid\n[dev]\nhost = https://adb-1.19.azuredatabricks.net:443/\n"
    )
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(path))
    return path


def test_oauth_profile_parameters_use_the_cli_cache(connector, monkeypatch, profile_file):
    sdk_config = MagicMock()
    sdk_config.authenticate.return_value = {"Authorization": "Bearer refreshed"}
    sdk_config.host = "https://adb-1.19.azuredatabricks.net:443/"
    sdk_factory = MagicMock(return_value=sdk_config)
    monkeypatch.setattr("databricks.sdk.core.Config", sdk_factory)

    params = connector._connection_parameters()

    assert "access_token" not in params
    assert params["credentials_provider"]()() == {"Authorization": "Bearer refreshed"}
    other_workspace = DatabricksConnector(_oauth_config(host="other.invalid"))
    from datus_db_core import DatusDbException

    # The environment matches the datasource but the named profile belongs to a different host.
    monkeypatch.setenv("DATABRICKS_HOST", "https://other.invalid")
    sdk_config.host = "https://other.invalid"
    with pytest.raises(DatusDbException) as error:
        other_workspace._connection_parameters()
    assert "profile host does not match" in str(error.value.__cause__)
    # A hostless named profile must not inherit a matching host from DEFAULT.
    profile_file.write_text("[DEFAULT]\nhost = https://other.invalid\n[dev]\n")
    with pytest.raises(DatusDbException) as error:
        other_workspace._connection_parameters()
    assert "profile host does not match" in str(error.value.__cause__)
    sdk_factory.assert_called_once_with(
        host="https://adb-1.19.azuredatabricks.net", profile="dev", auth_type="databricks-cli"
    )


def test_access_token_parameters_are_not_stored_on_the_url():
    connector = DatabricksConnector(_oauth_config(auth_mode="access_token", profile=None, access_token="dapi-secret"))

    assert connector._connection_parameters() == {"access_token": "dapi-secret"}
    assert "dapi-secret" not in connector.connection_string
    assert "dapi-secret" not in repr(connector.databricks_config)
    assert connector.to_dict()["profile"] is None
    assert "access_token" not in connector.to_dict()


@pytest.mark.parametrize(
    "mode,timeout,catalog,schema",
    [
        ("oauth_profile", 120, "main", "analytics"),
        ("access_token", 7, None, "analytics"),
        ("oauth_m2m", 7, "main", None),
        ("access_token", 7, None, None),
    ],
)
def test_credentials_and_timeout_reach_dbapi(monkeypatch, profile_file, mode, timeout, catalog, schema):
    from databricks import sql
    from databricks.sdk import core

    from datus_db_core import DatusDbException

    kwargs = {"auth_mode": mode, "catalog": catalog, "schema": schema}
    if timeout != 120:
        kwargs["timeout_seconds"] = timeout
    if mode == "access_token":
        kwargs.update(profile=None, access_token="fixture-pat")
    if mode == "oauth_m2m":
        kwargs.update(profile=None, client_id="test-app", client_secret="fixture-secret")

    sdk = MagicMock()
    sdk.host = "https://adb-1.19.azuredatabricks.net"
    sdk.authenticate.side_effect = [{"Authorization": "Bearer first"}, {"Authorization": "Bearer renewed"}]
    sdk_factory = MagicMock(return_value=sdk)
    monkeypatch.setattr(core, "Config", sdk_factory)

    def stop_connection(*args, **options):
        assert options["http_path"] == "/sql/1.0/warehouses/abc"
        assert options["_socket_timeout"] == timeout
        assert (options.get("catalog"), options.get("schema")) == (catalog, schema)
        if mode == "access_token":
            assert options["access_token"] == "fixture-pat"
        else:
            headers = options["credentials_provider"]()
            assert headers() == {"Authorization": "Bearer first"}
            assert headers() == {"Authorization": "Bearer renewed"}
        raise RuntimeError("DBAPI boundary")

    monkeypatch.setattr(sql, "connect", stop_connection)
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    disposed = []
    record_disposal = disposed.append
    event.listen(Engine, "engine_disposed", record_disposal)
    conn = DatabricksConnector(_oauth_config(**kwargs))
    try:
        with pytest.raises((RuntimeError, DatusDbException)) as error:
            # Exercise the dialect and credential provider up to the real driver boundary.
            with conn._ensure_engine().connect():
                pytest.fail("driver should have stopped the connection")
        assert "DBAPI boundary" in str(error.value.__cause__ or error.value)
        if catalog and schema:
            assert conn.engine is not None and not disposed
        else:
            assert conn.engine is None and len(disposed) == 1
        if mode == "oauth_m2m":
            sdk_factory.assert_called_once_with(
                host=sdk.host, auth_type="oauth-m2m", client_id="test-app", client_secret="fixture-secret"
            )
            assert "fixture-secret" not in repr(conn.to_dict())
    finally:
        try:
            conn.close()
        finally:
            event.remove(Engine, "engine_disposed", record_disposal)
    assert conn.engine is None and len(disposed) == 1


def test_names_and_quoting(connector):
    assert connector.quote_identifier("a`b") == "`a``b`"
    assert connector.full_name(table_name="orders") == "`main`.`analytics`.`orders`"
    assert connector.identifier(catalog_name="other", table_name="orders") == "other.default.orders"
    assert connector.get_databases() == []
    assert connector.default_catalog() == "main"


@pytest.mark.parametrize(
    "operation",
    [
        lambda c: c.switch_context(database_name="sales", schema_name=""),
        lambda c: c.do_switch_context(MagicMock(), database_name="sales"),
        lambda c: c.get_schemas(database_name="sales"),
        lambda c: c.get_tables(database_name="sales", schema_name="analytics"),
        lambda c: c.full_name(database_name="sales", table_name="main.analytics.orders"),
    ],
    ids=["switch-context", "apply-session-context", "schemas", "tables", "qualified-name"],
)
def test_database_override_is_rejected_before_namespace_lookup(connector, monkeypatch, operation):
    monkeypatch.setattr(connector, "_ensure_engine", lambda: pytest.fail("unexpected warehouse access"))
    with pytest.raises(ValueError, match="database_name.*schema_name"):
        operation(connector)


@pytest.mark.parametrize("catalog,schema", [("main", "analytics"), ("main", None), (None, "analytics"), (None, None)])
def test_checkout_restores_default_namespace_on_reuse(catalog, schema, monkeypatch):
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import StaticPool

    connector = DatabricksConnector(_oauth_config(catalog=catalog, schema=schema))
    server_catalog = catalog or "workspace_catalog"
    server_schema = schema or "warehouse_schema"
    state = {"CATALOG": server_catalog, "SCHEMA": server_schema}
    engine = create_engine("sqlite://", poolclass=StaticPool)

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def apply_namespace(conn, cursor, statement, parameters, context, executemany):
        if statement == "SELECT current_catalog(), current_schema()":
            return "SELECT ?, ?", (state["CATALOG"], state["SCHEMA"])
        if statement.startswith("USE "):
            _, level, value = statement.split()
            if level == "CATALOG":
                state["SCHEMA"] = "default"
            if level == "SCHEMA" and state["CATALOG"] == "system" and value == "`default`":
                pytest.fail("the system catalog does not contain a physical default schema")
            state[level] = value.strip("`")
            return "SELECT 1", ()
        if "information_schema.tables" in statement:
            assert f"FROM `{server_catalog}`.information_schema.tables" in statement
            assert parameters == (server_schema,)
            return "SELECT 'orders'", ()
        return statement, parameters

    monkeypatch.setattr("datus_sqlalchemy.SQLAlchemyConnector._create_engine", lambda *args, **kwargs: engine)
    try:
        # Override the namespace on the very first checkout, then reuse its physical session.
        with connector._conn(catalog_name="other", schema_name="sales") as lease:
            physical = lease.connection.driver_connection
            assert state == {"CATALOG": "other", "SCHEMA": "sales"}
        assert connector.get_tables() == [f"{server_catalog}.{server_schema}.orders"]
        with connector._conn() as lease:
            assert lease.connection.driver_connection is physical
            assert state == {"CATALOG": server_catalog, "SCHEMA": server_schema}
        assert connector.get_current_context() == {
            "catalog_name": server_catalog,
            "database_name": "",
            "schema_name": server_schema,
        }
        assert connector.full_name(table_name="orders") == f"`{server_catalog}`.`{server_schema}`.`orders`"
        with connector._conn(catalog_name="system"):
            assert state == {"CATALOG": "system", "SCHEMA": "default"}
        with engine.begin() as setup:
            setup.exec_driver_sql("CREATE TABLE orders (id INTEGER)")
            setup.exec_driver_sql("INSERT INTO orders VALUES (1)")
        rejected = connector.execute_update("UPDATE orders SET id = 2", database_name="sales")
        with engine.connect() as check:
            assert check.exec_driver_sql("SELECT id FROM orders").scalar_one() == 1
        assert not rejected.success and "schema_name" in rejected.error
        # Agent supplies the per-turn selection as schema_name.
        connector.switch_context(schema_name="selected")
        assert connector.full_name(table_name="orders") == f"`{server_catalog}`.`selected`.`orders`"
        with connector._conn():
            assert state["SCHEMA"] == "selected"
        with connector._conn(schema_name="one_call"):
            assert state["SCHEMA"] == "one_call"
        with connector._conn():
            assert state["SCHEMA"] == "selected"
        connector.switch_context(schema_name="")
        with connector._conn():
            assert state == {"CATALOG": server_catalog, "SCHEMA": "default"}
    finally:
        connector.close()


@pytest.mark.parametrize("configured_catalog", [None, "hive_metastore"])
def test_single_catalog_warehouse_uses_schema_qualified_sql(monkeypatch, configured_catalog):
    import sqlite3

    from sqlalchemy import create_engine, event
    from sqlalchemy.exc import OperationalError

    connector = DatabricksConnector(_oauth_config(catalog=configured_catalog, schema=None))
    assert "catalog=" not in connector.connection_string
    # Databricks returns isTemporary as a DBAPI bool. SQLite normally returns an int.
    monkeypatch.setitem(sqlite3.converters, "BOOLEAN", lambda value: value == b"1")
    engine = create_engine("sqlite://", connect_args={"detect_types": sqlite3.PARSE_COLNAMES})
    with engine.begin() as db:
        db.exec_driver_sql("ATTACH DATABASE ':memory:' AS sales")
        db.exec_driver_sql("CREATE TABLE sales.orders (id INT)")
        db.exec_driver_sql("INSERT INTO sales.orders VALUES (42)")

    catalog_attempts = []

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def legacy_warehouse(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("USE CATALOG"):
            catalog_attempts.append(statement)
            raise OperationalError(statement, (), Exception("[UC_NOT_ENABLED] Unity Catalog is not enabled"))
        responses = {
            "SELECT current_catalog(), current_schema()": "SELECT 'hive_metastore', 'sales'",
            "SELECT current_database()": "SELECT 'sales'",
            "USE SCHEMA `sales`": "SELECT 1",
            "SHOW SCHEMAS": "SELECT 'sales' AS databaseName",
            "SHOW TABLES IN `sales`": """SELECT 'orders' AS tableName, false AS "isTemporary [BOOLEAN]" """,
            "SHOW VIEWS IN `sales`": """SELECT 'recent' AS viewName, false AS "isTemporary [BOOLEAN]" """,
            "SHOW CREATE TABLE `sales`.`orders`": "SELECT sql FROM sales.sqlite_master WHERE name = 'orders'",
        }
        return responses.get(statement, statement), parameters

    monkeypatch.setattr("datus_sqlalchemy.SQLAlchemyConnector._create_engine", lambda *args, **kwargs: engine)
    try:
        assert connector.get_catalogs() == []
        assert connector.get_schemas() == ["sales"]
        assert connector.get_tables() == ["sales.orders"]
        assert connector.get_views() == ["sales.recent"]
        assert connector.get_tables_with_ddl()[0]["definition"] == "CREATE TABLE orders (id INT)"
        assert connector.get_sample_rows(tables=["hive_metastore.sales.orders"])[0]["sample_rows"] == "id\n42\n"
        with pytest.raises(ValueError, match="requires Unity Catalog"):
            connector.get_tables(catalog_name="another")
        assert catalog_attempts == ["USE CATALOG `hive_metastore`"]
    finally:
        connector.close()


@pytest.mark.parametrize("allowed", [True, False])
def test_explicit_hive_catalog_on_unity_catalog_respects_access(monkeypatch, allowed):
    from sqlalchemy import create_engine, event
    from sqlalchemy.exc import OperationalError

    from datus_db_core import DatusDbException

    connector = DatabricksConnector(_oauth_config(catalog="hive_metastore", schema=None))
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def catalog_selection(conn, cursor, statement, parameters, context, executemany):
        if statement == "SELECT current_catalog(), current_schema()":
            return "SELECT 'main', 'analytics'", ()
        if statement == "USE CATALOG `hive_metastore`":
            if not allowed:
                raise OperationalError(statement, (), Exception("[PERMISSION_DENIED]"))
            return "SELECT 1", ()
        if statement == "SELECT current_schema()":
            return "SELECT 'default'", ()
        return statement, parameters

    monkeypatch.setattr("datus_sqlalchemy.SQLAlchemyConnector._create_engine", lambda *args, **kwargs: engine)
    try:
        if allowed:
            assert connector.full_name(table_name="orders") == "`hive_metastore`.`default`.`orders`"
        else:
            with pytest.raises(DatusDbException, match="PERMISSION_DENIED"):
                connector.connect()
    finally:
        connector.close()


def test_context_switch_runs_use_for_another_catalog(connector):
    conn = MagicMock()

    connector.do_switch_context(conn, catalog_name="other", schema_name="analytics")

    statements = [call.args[0] for call in conn.exec_driver_sql.call_args_list]
    assert statements == ["USE CATALOG `other`", "USE SCHEMA `analytics`"]


@pytest.fixture
def catalog_objects(connector, monkeypatch):
    from sqlalchemy import create_engine, text

    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE objects (table_schema TEXT, table_name TEXT, table_type TEXT)")
        connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS other")
        connection.exec_driver_sql("CREATE TABLE other.objects AS SELECT * FROM main.objects WHERE 0")
        connection.exec_driver_sql(
            "INSERT INTO objects VALUES (?, ?, ?)",
            [
                ("analytics", "orders", "MANAGED"),
                ("analytics", "customer_view", "VIEW"),
                ("analytics", "revenue", "METRIC_VIEW"),
                ("analytics", "daily_mv", "MATERIALIZED_VIEW"),
                ("sales", "revenue", "VIEW"),
            ],
        )

        @contextmanager
        def lease():
            def execute(statement, params):
                # SQLite supports catalog.table, so remove the intermediate schema.
                sql = str(statement).replace(".information_schema.tables", ".objects")
                return connection.execute(text(sql), params)

            yield SimpleNamespace(execute=execute)

        monkeypatch.setattr(connector, "_conn", lease)
        yield
    engine.dispose()


def test_metadata_listing_uses_unity_catalog_statements(connector, monkeypatch, catalog_objects):
    seen = []

    def fake_execute(sql, **kwargs):
        seen.append(sql)
        if sql.startswith("SHOW CATALOGS"):
            return pd.DataFrame({"catalog": ["main", "system"]})
        if sql.startswith("SHOW SCHEMAS"):
            return pd.DataFrame({"databaseName": ["analytics", "information_schema"]})
        return pd.DataFrame(
            {"col_name": ["id", "# Partition Information"], "data_type": ["bigint", ""], "comment": ["", ""]}
        )

    monkeypatch.setattr(connector, "_execute_pandas", fake_execute)

    assert connector.get_catalogs() == ["main", "system"]
    assert connector.get_schemas() == ["analytics"]
    assert connector.get_tables() == ["main.analytics.orders"]
    assert connector.get_schema(table_name="orders") == [
        {
            "cid": 0,
            "name": "id",
            "type": "bigint",
            "comment": "",
            "nullable": True,
            "pk": False,
            "default_value": None,
        }
    ]
    assert seen[0] == "SHOW CATALOGS"
    assert seen[1] == "SHOW SCHEMAS IN `main`"
    assert seen[2] == "DESCRIBE TABLE `main`.`analytics`.`orders`"


@pytest.mark.parametrize(
    "target,expected",
    [
        ("orders", ("main", "analytics", "orders")),
        ("sales.orders", ("main", "sales", "orders")),
        ("`other`.`sales`.`odd.name`", ("other", "sales", "odd.name")),
    ],
)
def test_qualified_metadata(connector, monkeypatch, catalog_objects, target, expected):
    catalog, schema, name = expected
    qualified = ".".join(f"`{part}`" for part in expected)

    def execute(sql):
        if sql == f"SHOW CREATE TABLE {qualified}":
            return pd.DataFrame({"definition": ["CREATE TABLE expected"]})
        assert sql == f"SELECT * FROM {qualified} LIMIT 5"
        return pd.DataFrame({"label": ["expected"]})

    monkeypatch.setattr(connector, "_execute_pandas", execute)
    (ddl,) = connector.get_tables_with_ddl(tables=[target])
    (sample,) = connector.get_sample_rows(tables=[target])
    for result in (ddl, sample):
        assert (result["catalog_name"], result["schema_name"], result["table_name"]) == (catalog, schema, name)
    assert ddl["definition"] == "CREATE TABLE expected"
    assert sample["sample_rows"].splitlines() == ["label", "expected"]


def test_schema_learning_returns_ddl_and_sample_rows(connector, monkeypatch, catalog_objects):
    def fake_execute(sql, **kwargs):
        if sql.startswith("SHOW CREATE TABLE"):
            return pd.DataFrame({"createtab_stmt": ["CREATE TABLE orders (id BIGINT)"]})
        if sql.startswith("SELECT * FROM"):
            return pd.DataFrame({"id": [1]})
        if sql.startswith("DESCRIBE"):
            return pd.DataFrame(
                {
                    "col_name": ["#tag", "id", "event_date", "# Partition Information", "event_date"],
                    "data_type": ["string", "bigint", "date", "", "date"],
                    "comment": ["", "", "", "", ""],
                }
            )
        raise AssertionError(sql)

    monkeypatch.setattr(connector, "_execute_pandas", fake_execute)

    assert connector.get_tables() == ["main.analytics.orders"]
    assert connector.get_views() == ["main.analytics.customer_view", "main.analytics.revenue"]
    assert connector.get_materialized_views() == ["main.analytics.daily_mv"]
    assert [col["name"] for col in connector.get_schema(table_name="orders")] == ["#tag", "id", "event_date"]
    assert connector.get_materialized_views_with_ddl()[0]["table_type"] == "mv"

    definitions = connector.get_tables_with_ddl(tables=["orders"])
    assert definitions[0]["table_name"] == "orders"
    assert definitions[0]["definition"] == "CREATE TABLE orders (id BIGINT)"
    assert definitions[0]["identifier"] == "main.analytics.orders"

    samples = connector.get_sample_rows(tables=["`main`.`analytics`.`orders`"], top_n=2)
    assert samples[0]["table_name"] == "orders"
    assert samples[0]["sample_rows"].splitlines()[0] == "id"
    assert "1" in samples[0]["sample_rows"]

    def sample(sql):
        assert "`analytics`.`revenue`" not in sql
        return pd.DataFrame({"id": [1]})

    monkeypatch.setattr(connector, "_execute_pandas", sample)
    assert [row["table_name"] for row in connector.get_sample_rows(table_type="view")] == ["customer_view"]
    assert {row["table_name"] for row in connector.get_sample_rows(table_type="full")} == {
        "orders",
        "customer_view",
        "daily_mv",
    }
    assert [row["identifier"] for row in connector.get_sample_rows(tables=["revenue", "sales.revenue"])] == [
        "main.sales.revenue"
    ]


def test_legacy_hive_listing_keeps_permanent_tables_and_views(connector, monkeypatch):
    scope = {"catalog_name": "hive_metastore", "schema_name": "old`schema"}
    namespace = "`hive_metastore`.`old``schema`"
    frames = {
        f"SHOW TABLES IN {namespace}": pd.DataFrame(
            {"tableName": ["orders", "summary", "temp"], "isTemporary": [False, False, True]}
        ),
        f"SHOW VIEWS IN {namespace}": pd.DataFrame({"viewName": ["summary", "temp"], "isTemporary": [False, True]}),
    }
    monkeypatch.setattr(connector, "_execute_pandas", frames.__getitem__)
    assert connector.get_tables(**scope) == ["hive_metastore.`old``schema`.orders"]
    assert connector.get_views(**scope) == ["hive_metastore.`old``schema`.summary"]
    assert connector.get_materialized_views(**scope) == []
    frames[f"SHOW VIEWS IN {namespace}"] = pd.DataFrame()
    frames[f"SHOW TABLES IN {namespace}"] = pd.DataFrame()
    assert connector.get_tables(**scope) == []
    assert connector.get_views(**scope) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"schema_name": "analytics"},
        {"catalog_name": "main"},
        {"catalog_name": "main", "schema_name": "analytics"},
    ],
)
def test_listed_names_are_always_three_part(connector, catalog_objects, kwargs):
    assert connector.get_tables(**kwargs) == ["main.analytics.orders"]
    assert connector.get_views(**kwargs) == ["main.analytics.customer_view", "main.analytics.revenue"]


def test_missing_ddl_is_reported_without_failing_the_listing(connector, monkeypatch, caplog):
    monkeypatch.setattr(connector, "_list_objects", lambda *args: ["orders", "customers"])

    def show_create(sql, **kwargs):
        if sql.endswith("`orders`"):
            raise RuntimeError("permission denied")
        return pd.DataFrame({"definition": ["CREATE TABLE customers (id INT)"]})

    monkeypatch.setattr(connector, "_execute_pandas", show_create)

    with pytest.raises(RuntimeError, match="permission denied"):
        connector.get_tables_with_ddl(tables=["orders"])
    (customer,) = connector.get_tables_with_ddl(tables=[])
    assert customer["table_name"] == "customers" and customer["definition"] == "CREATE TABLE customers (id INT)"
    assert "orders" in caplog.text and "permission denied" in caplog.text


def test_sample_rows_reject_a_non_positive_limit(connector):
    with pytest.raises(Exception, match="top_n must be a positive integer"):
        connector.get_sample_rows(tables=["orders"], top_n=0)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 AS n",
        "SHOW TABLES",
        "EXPLAIN SELECT 1",
    ],
)
def test_execute_runs_read_statements(connector, monkeypatch, sql):
    monkeypatch.setattr(connector, "_execute_query", lambda *args, **kwargs: [{"n": 1}])

    result = connector.execute({"sql_query": sql})

    assert result.success is True
    assert result.row_count == 1


def test_execute_runs_set_as_session_state(connector, monkeypatch):
    seen = {}

    def fake_content_set(sql):
        seen["sql"] = sql
        from datus_db_core import ExecuteSQLResult

        return ExecuteSQLResult(success=True, sql_query=sql, sql_return="Successful", row_count=0)

    monkeypatch.setattr(connector, "execute_content_set", fake_content_set)

    result = connector.execute({"sql_query": "SET timezone = UTC"})

    assert result.success is True
    assert seen["sql"] == "SET timezone = UTC"


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO t VALUES (1)",
        "UPDATE t SET a = 1",
        "DELETE FROM t WHERE id = 1",
        "MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN UPDATE SET a = s.a",
        "CREATE TABLE t (id BIGINT)",
        "DROP TABLE t",
        "ALTER TABLE t ADD COLUMN a STRING",
    ],
)
def test_execute_sends_write_and_structure_statements(connector, monkeypatch, sql):
    executed = []

    class _Connection:
        def exec_driver_sql(self, statement, execution_options=None):
            executed.append(statement)
            result = MagicMock()
            result.rowcount = 1
            result.inserted_primary_key = None
            result.lastrowid = None
            return result

        def commit(self):
            executed.append("COMMIT")

        def rollback(self):
            return None

    @contextmanager
    def fake_conn(*args, **kwargs):
        yield _Connection()

    monkeypatch.setattr(connector, "_conn", fake_conn)

    result = connector.execute({"sql_query": sql})

    assert result.success is True
    assert executed[0] == sql
    assert executed[-1] == "COMMIT"


def test_execute_query_reports_a_syntax_error(connector, monkeypatch):
    def fail(*args, **kwargs):
        raise ProgrammingError("SELECT", {}, Exception("syntax error near FROM"))

    monkeypatch.setattr(connector, "_execute_query", fail)

    result = connector.execute_query("SELECT FROM")

    assert result.success is False
    assert "syntax" in result.error.lower()


def test_close_swallows_driver_errors(connector):
    engine = MagicMock()
    engine.dispose.side_effect = RuntimeError("pool already closed")
    connector.engine = engine
    connector._owns_engine = True

    connector.close()

    assert connector.engine is None
