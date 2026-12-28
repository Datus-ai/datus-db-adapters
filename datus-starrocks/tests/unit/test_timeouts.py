import time
from unittest.mock import patch

import pymysql
import pytest
from pydantic import ValidationError
from sqlalchemy import event

from datus_db_core import DatusDbException, DbImpersonation, ErrorCode
from datus_mysql.testing import StallingMySQLServer
from datus_starrocks import StarRocksConfig, StarRocksConnector
from datus_starrocks.impersonation import ImpersonatedConnection


@pytest.mark.parametrize(
    "config, expected",
    [
        ({}, (30, 30, 30)),
        ({"timeout_seconds": 7}, (7, 7, 7)),
        (
            {"timeout_seconds": 7, "connect_timeout_seconds": 2, "read_timeout_seconds": 3, "write_timeout_seconds": 4},
            (2, 3, 4),
        ),
    ],
)
def test_timeout_arguments_reach_real_driver(config, expected):
    connector = StarRocksConnector(StarRocksConfig(username="test", **config))
    try:
        engine = connector._ensure_engine()
        with patch.object(pymysql, "connect", side_effect=RuntimeError("DBAPI boundary")) as connect:
            with pytest.raises(RuntimeError, match="DBAPI boundary"):
                engine.pool._creator()
        args = connect.call_args.kwargs
        assert tuple(args.get(key) for key in ("connect_timeout", "read_timeout", "write_timeout")) == expected
    finally:
        connector.close()


@pytest.mark.parametrize(
    "config, expected",
    [
        ({}, (30, 30, 30)),
        ({"timeout_seconds": 7}, (7, 7, 7)),
        (
            {"timeout_seconds": 7, "connect_timeout_seconds": 2, "read_timeout_seconds": 3, "write_timeout_seconds": 4},
            (2, 3, 4),
        ),
    ],
)
def test_impersonated_socket_timeouts(config, expected):
    with StallingMySQLServer(lambda _: False) as server:
        connector = StarRocksConnector(
            {"username": "service", "port": server.port, "query_timeout_seconds": 5, **config}
        )
        try:
            with patch("datus_starrocks.connector.ImpersonatedConnection", wraps=ImpersonatedConnection) as connect:
                result = connector.execute_query("SELECT 1", impersonation=DbImpersonation("user", "alice"))
            assert result.success, result.error
            connect.assert_called_once()
            args = connect.call_args.kwargs
            assert tuple(args[key] for key in ("connect_timeout", "read_timeout", "write_timeout")) == expected
            assert server.socket_closed[0].wait(1)
            assert server.socket_statements == [
                [
                    "EXECUTE AS 'alice'@'%' WITH NO REVERT",
                    "SET NAMES utf8mb4",
                    "SET query_timeout = 5",
                    "SET CATALOG `default_catalog`",
                    "SELECT 1",
                ]
            ]
        finally:
            connector.close()


@pytest.mark.parametrize(
    "field",
    [
        "timeout_seconds",
        "connect_timeout_seconds",
        "read_timeout_seconds",
        "write_timeout_seconds",
        "query_timeout_seconds",
    ],
)
@pytest.mark.parametrize("value", [0, -1, "invalid"])
def test_timeouts_must_be_positive(field, value):
    with pytest.raises(ValidationError) as exc:
        StarRocksConfig(username="test", **{field: value})
    assert exc.value.errors()[0]["loc"] == (field,)


def test_server_query_deadline_is_installed_on_replacement_connections():
    with StallingMySQLServer(lambda sql: False) as server:
        connector = StarRocksConnector({"username": "test", "port": server.port, "query_timeout_seconds": 2})
        try:
            # Query success proves the real DBAPI cursor accepted session setup.
            assert connector.execute_query("SELECT 42").success is True
            connector.close()
            assert connector.execute_query("SELECT 42").success is True
            assert server.connections == 2
            assert server.statements.count("SET query_timeout = 2") == 2
        finally:
            connector.close()


@pytest.mark.parametrize("catalog", ["default_catalog", "external"])
@pytest.mark.parametrize("operation", ["query", "metadata", "test_connection"])
def test_stalled_response_closes_connection_without_replaying(operation, catalog):
    target = {
        "query": "SELECT issue_165",
        "metadata": "information_schema.TABLES",
        "test_connection": "SELECT 1",
    }[operation]
    with StallingMySQLServer(lambda sql: target in sql) as server:
        connector = StarRocksConnector(
            {"username": "test", "port": server.port, "timeout_seconds": 1, "catalog": catalog, "database": "app"}
        )
        engine = connector._ensure_engine()
        invalidated = []
        event.listen(engine, "invalidate", lambda *args: invalidated.append(args))
        try:
            started = time.monotonic()
            if operation == "query":
                result = connector.execute_query(target)
                assert result.success is False
                assert "timed out" in result.error
            else:
                with pytest.raises(DatusDbException):
                    if operation == "metadata":
                        connector.get_tables()
                    else:
                        connector.test_connection()
            elapsed = time.monotonic() - started
            assert server.stalled.is_set(), server.statements
            assert elapsed < 3, f"Socket read was not bounded: {elapsed:.2f}s"
            assert server.client_closed.wait(1)
            assert len(invalidated) == 1
            assert server.connections == 1
            assert sum(target in sql for sql in server.statements) == 1
            # An explicit later operation uses a fresh connection and succeeds.
            assert connector.execute_query("SELECT 42").success is True
            assert server.connections == 2
        finally:
            connector.close()


def test_unsupported_server_deadline_fails_before_application_sql():
    with StallingMySQLServer(
        lambda sql: False, reject=lambda sql: "max_execution_time" in sql or "query_timeout" in sql
    ) as server:
        connector = StarRocksConnector({"username": "test", "port": server.port, "query_timeout_seconds": 2})
        try:
            result = connector.execute_query("SELECT 42")
            assert result.success is False
            assert "Unknown system variable" in result.error
            assert "SELECT 42" not in server.statements
            assert server.connections == 1
        finally:
            connector.close()


def test_stalled_handshake_is_bounded():
    with StallingMySQLServer(lambda sql: False, stall_handshake=True) as server:
        connector = StarRocksConnector({"username": "test", "port": server.port, "timeout_seconds": 1})
        try:
            started = time.monotonic()
            with pytest.raises(DatusDbException) as exc:
                connector.test_connection()
            assert exc.value.code == ErrorCode.DB_CONNECTION_TIMEOUT
            assert time.monotonic() - started < 3
            assert server.stalled.is_set()
            assert server.client_closed.wait(1)
            assert server.connections == 1
            assert server.statements == []
        finally:
            connector.close()


def test_query_timeout_override_scope_applies_and_restores_starrocks_variable():
    from unittest.mock import MagicMock

    connector = StarRocksConnector({"username": "test", "query_timeout_seconds": 4})
    try:
        assert connector.supports_query_timeout_override is True
        conn = MagicMock(invalidated=False)
        previous_result = MagicMock()
        previous_result.scalar_one.return_value = 4
        conn.exec_driver_sql.side_effect = [previous_result, MagicMock(), MagicMock()]

        with connector._query_timeout_scope(conn, 12):
            pass

        assert [call.args[0] for call in conn.exec_driver_sql.call_args_list] == [
            "SELECT @@SESSION.query_timeout",
            "SET query_timeout = 12",
            "SET SESSION query_timeout = 4",
        ]
    finally:
        connector.close()


@pytest.mark.parametrize("failure", [None, "impersonation", "use", "sql", "stall", "cancel"])
def test_impersonation_socket_order_and_cleanup(failure):
    from asyncio import CancelledError

    from pymysql.constants import CLIENT

    assume = "EXECUTE AS 'alice.wang'@'%.example.com' WITH NO REVERT"
    catalog = "SET CATALOG `external`"
    use = "USE `app`"
    query = "SELECT 42 AS answer"
    rejected = {"impersonation": assume, "use": use, "sql": query}.get(failure)

    rejected_once = False

    def reject_once(sql):
        nonlocal rejected_once
        if sql == rejected and not rejected_once:
            rejected_once = True
            return True
        return False

    with StallingMySQLServer(lambda sql: failure in {"stall", "cancel"} and sql == query, reject=reject_once) as server:
        connector = StarRocksConnector(
            {"username": "service", "port": server.port, "timeout_seconds": 1, "catalog": "external", "database": "app"}
        )
        identity = DbImpersonation("user", "alice.wang@%.example.com")
        engine = connector._ensure_engine()
        try:
            with patch.object(engine, "connect", side_effect=AssertionError("shared pool checkout")) as checkout:
                if failure == "cancel":
                    execute_command = pymysql.connections.Connection._execute_command

                    def cancel_after_send(raw, command, payload):
                        execute_command(raw, command, payload)
                        if payload == query.encode():
                            assert server.stalled.wait(2)
                            raise CancelledError()

                    with patch.object(pymysql.connections.Connection, "_execute_command", cancel_after_send):
                        with pytest.raises(CancelledError), connector.impersonated_session(identity):
                            connector.execute_query(query, result_format="list")
                else:
                    started = time.monotonic()
                    result = connector.execute_query(query, impersonation=identity, result_format="list")
                    assert result.success is (failure is None), result.error
                    if failure == "stall":
                        assert server.stalled.is_set()
                        assert time.monotonic() - started < 3
                        assert "timed out" in result.error
                    elif failure is None:
                        assert result.sql_return == [{"answer": 42}]
                    else:
                        assert "Unknown system variable" in result.error

                expected = [assume, "SET NAMES utf8mb4", catalog, use, query]
                if rejected:
                    expected = expected[: expected.index(rejected) + 1]
                assert server.socket_statements == [expected]
                assert server.socket_closed[0].wait(1)
                assert server.handshake_flags[0] & CLIENT.CONNECT_WITH_DB == 0
                recovery = connector.execute_query("SELECT 1", impersonation=DbImpersonation("user", "bob"))
                assert recovery.success, recovery.error
                assert server.socket_closed[1].wait(1)
                assert server.socket_statements[1] == [
                    "EXECUTE AS 'bob'@'%' WITH NO REVERT",
                    "SET NAMES utf8mb4",
                    catalog,
                    use,
                    "SELECT 1",
                ]
                assert server.handshake_flags[1] & CLIENT.CONNECT_WITH_DB == 0
                checkout.assert_not_called()
                assert connector.engine is engine
        finally:
            connector.close()


def test_impersonation_session_shares_metadata_and_rewritten_query_and_poisoning():
    query = "SELECT 42 AS answer"
    bad_sql = "SELECT denied"
    with StallingMySQLServer(lambda _: False, reject=lambda sql: sql == bad_sql) as server:
        connector = StarRocksConnector({"username": "service", "port": server.port, "catalog": "external"})
        try:
            with connector.impersonated_session(DbImpersonation("user", "alice")):
                assert connector.get_databases() == ["analytics"]
                assert connector.execute_query(query, result_format="list").sql_return == [{"answer": 42}]
                failure = connector.execute_query(bad_sql)
                assert not failure.success
                assert "Unknown system variable" in failure.error
                assert server.socket_closed[0].wait(1)
                failure = connector.execute_query("SELECT 2")
                assert not failure.success
                assert "closed" in failure.error
                assert server.connections == 1
            assert server.socket_statements == [
                [
                    "EXECUTE AS 'alice'@'%' WITH NO REVERT",
                    "SET NAMES utf8mb4",
                    "SET CATALOG `external`",
                    "SHOW DATABASES FROM `external`",
                    query,
                    bad_sql,
                ]
            ]
            assert connector.engine is None
        finally:
            connector.close()


def test_impersonation_session_reuses_socket_after_read_only_batch_and_closes_on_exit():
    with StallingMySQLServer(lambda _: False) as server:
        connector = StarRocksConnector({"username": "service", "port": server.port})
        try:
            with connector.impersonated_session(DbImpersonation("user", "alice")):
                assert connector.execute_queries(["SELECT 1"]) == [[{"value": "1"}]]
                assert connector.execute_query("SELECT 1", result_format="list").sql_return == [{"value": "1"}]
                assert not server.socket_closed[0].is_set()
            assert server.socket_closed[0].wait(1)
            assert server.connections == 1
            assert server.socket_statements[0][-3:] == ["SELECT 1", "COMMIT", "SELECT 1"]
        finally:
            connector.close()


def test_impersonation_batch_rejects_write_after_read():
    with StallingMySQLServer(lambda _: False) as server:
        connector = StarRocksConnector({"username": "service", "port": server.port})
        try:
            with connector.impersonated_session(DbImpersonation("user", "alice")):
                with pytest.raises(DatusDbException, match="read-only"):
                    connector.execute_queries(["SELECT 1", "INSERT INTO t VALUES (1)"])
                assert server.socket_closed[0].wait(1)
            assert server.socket_statements == [
                [
                    "EXECUTE AS 'alice'@'%' WITH NO REVERT",
                    "SET NAMES utf8mb4",
                    "SET CATALOG `default_catalog`",
                    "SELECT 1",
                ]
            ]
        finally:
            connector.close()
