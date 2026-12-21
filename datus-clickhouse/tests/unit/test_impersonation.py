from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import certifi
import pytest
from requests import Response, Session
from requests.adapters import HTTPAdapter
from requests.exceptions import ReadTimeout
from sqlalchemy import event
from sqlalchemy.pool import NullPool

from datus_clickhouse import ClickHouseConnector
from datus_db_core import DatusDbException, DbImpersonation


@pytest.fixture
def http_boundary(monkeypatch):
    requests = []
    closed_sessions = []
    checked_out = []
    behavior = {}
    close_session = Session.close

    def send(self, request, **kwargs):
        url = urlsplit(request.url)
        params = parse_qs(url.query)
        sql = request.body.decode()
        requests.append((url.scheme, params, sql, kwargs))
        if behavior.get("timeout") == sql:
            raise ReadTimeout("ClickHouse HTTP read timed out")
        if sql == "select version()":
            data = "version\nString\n25.8.1\n"
        elif sql == "select currentDatabase()":
            data = f"database\nString\n{params['database'][0]}\n"
        elif sql == "SELECT DISTINCT table_schema FROM information_schema.TABLES ORDER BY table_schema":
            data = "table_schema\nString\nsales\nsystem\n"
        elif "FROM information_schema.TABLES" in sql:
            data = "TABLE_SCHEMA\tTABLE_NAME\nString\tString\nsales\titems\n"
        elif "FROM information_schema.VIEWS" in sql:
            data = "TABLE_SCHEMA\tTABLE_NAME\nString\tString\nsales\titems_view\n"
        elif sql.startswith("DESCRIBE"):
            data = "name\ttype\tdefault_expression\nString\tString\tString\nid\tUInt64\t\n"
        elif sql.startswith("SHOW CREATE"):
            data = "statement\nString\nCREATE TABLE items (id UInt64) ENGINE = Memory\n"
        elif sql.startswith("SELECT"):
            if barrier := behavior.get("barrier"):
                barrier.wait(timeout=3)
            data = "id\nUInt64\n1\n2\n"
        else:
            pytest.fail(f"Unexpected HTTP SQL: {sql}")
        response = Response()
        response.status_code = 200
        response._content = data.encode()
        response._content_consumed = True
        response.url = request.url
        return response

    def close(session):
        closed_sessions.append(session)
        close_session(session)

    def checkout(connection, record, proxy):
        if hasattr(connection, "transport"):
            checked_out.append((connection.transport, record))

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(Session, "close", close)
    from sqlalchemy.pool import Pool

    event.listen(Pool, "checkout", checkout)
    try:
        yield requests, closed_sessions, checked_out, behavior
    finally:
        event.remove(Pool, "checkout", checkout)


@pytest.fixture
def connector_factory():
    connectors = []

    def make(**overrides):
        connector = ClickHouseConnector(
            {"username": "service", "database": "sales", "timeout_seconds": 3, "query_timeout_seconds": 7, **overrides}
        )
        connector._ensure_engine = Mock(side_effect=AssertionError("Shared engine used"))
        connector._inspector = Mock(side_effect=AssertionError("Shared inspector used"))
        connectors.append(connector)
        return connector

    yield make
    for connector in connectors:
        connector.close()


@pytest.mark.parametrize("protocol", ["http", "https"])
def test_clickhouse_role_and_database_on_every_driver_request(http_boundary, connector_factory, protocol):
    requests, closed, checkouts, _ = http_boundary
    tls = {"ca_cert": certifi.where()} if protocol == "https" else {"verify": False}
    connector = connector_factory(protocol=protocol, **tls)
    assert connector.supports_impersonation is True
    with connector.impersonation_scope(DbImpersonation("role", "reader+@%")):
        result = connector.execute_query("SELECT 1 AS id", "list", database_name="inventory", query_timeout_seconds=4)
    assert result.success, result.error
    assert result.sql_return == [{"id": 1}, {"id": 2}]
    assert [sql for _, _, sql, _ in requests] == ["select version()", "select currentDatabase()", "SELECT 1 AS id"]
    for scheme, params, _, options in requests:
        assert scheme == protocol
        assert params["role"] == ["reader+@%"]
        assert params["database"] == ["inventory"]
        assert options["timeout"] == 3
        assert options["verify"] == tls.get("ca_cert", False)
    assert requests[-1][1]["max_execution_time"] == ["4"]
    ((transport, record),) = checkouts
    assert isinstance(record._ConnectionRecord__pool, NullPool)
    assert closed == [transport.http]
    assert connector._connect_args["ch_settings"] == {"max_execution_time": 7}
    with pytest.raises(TypeError):
        transport.ch_settings["role"] = "other"


def test_clickhouse_metadata_stays_on_scoped_transport(http_boundary, connector_factory):
    requests, closed, _, _ = http_boundary
    connector = connector_factory(database="default")
    with connector.impersonation_scope(DbImpersonation("role", "reader")):
        assert connector.get_databases() == ["sales"]
        assert connector.get_tables(database_name="sales") == ["items"]
        assert connector.get_views(database_name="sales") == ["items_view"]
        assert connector.get_schema(database_name="sales", table_name="items")[0]["type"] == "UInt64"
        assert connector.get_tables_with_ddl(database_name="sales")[0]["definition"].startswith("CREATE TABLE items")
        assert connector.get_sample_rows(tables=["items"], database_name="sales")[0]["sample_rows"] == "id\n1\n2\n"
    assert all(params["role"] == ["reader"] and not sql.startswith("USE ") for _, params, sql, _ in requests)
    assert [params["database"] for _, params, _, _ in requests] == [["default"]] * 3 + [["sales"]] * 18
    assert len(closed) == 7


def test_clickhouse_close_after_early_csv_exit_and_arrow_read(http_boundary, connector_factory):
    requests, closed, _, _ = http_boundary
    connector = connector_factory()
    with connector.impersonation_scope(DbImpersonation("role", "reader")):
        iterator = connector.execute_csv_iterator("SELECT 1 AS id", max_rows=1)
        assert list(next(iterator)) == ["id"]
        assert closed == []
        assert tuple(next(iterator)) == (1,)
        iterator.close()
        assert len(closed) == 1
        result = connector.execute_arrow("SELECT 1 AS id")
        assert result.success, result.error
        assert result.sql_return.to_pylist() == [{"id": 1}, {"id": 2}]
    assert len(closed) == 2
    assert [params["role"] for _, params, sql, _ in requests if sql == "SELECT 1 AS id"] == [["reader"]] * 2


@pytest.mark.parametrize("method", ["execute_query", "execute_arrow", "execute_csv_iterator", "execute_queries"])
def test_clickhouse_blocks_writes_without_http_requests(http_boundary, connector_factory, method):
    requests, _, _, _ = http_boundary
    connector = connector_factory()
    with connector.impersonation_scope(DbImpersonation("role", "reader")):
        sql = "SYSTEM FLUSH LOGS"
        if method == "execute_arrow":
            assert not connector.execute_arrow(sql).success
        else:
            with pytest.raises(DatusDbException, match="read-only|(?i:impersonation)"):
                if method == "execute_csv_iterator":
                    next(connector.execute_csv_iterator(sql))
                elif method == "execute_queries":
                    connector.execute_queries(["SELECT 1"])
                else:
                    connector.execute_query(sql)
    assert requests == []


def test_clickhouse_concurrent_roles_and_databases_are_isolated(http_boundary, connector_factory):
    requests, closed, _, behavior = http_boundary
    connector = connector_factory()
    behavior["barrier"] = Barrier(2)

    def read(role):
        result = connector.execute_query(
            "SELECT 1", database_name=f"db_{role}", impersonation=DbImpersonation("role", role)
        )
        assert result.success, result.error
        return result.row_count

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert list(executor.map(read, ["alice", "bob"])) == [2, 2]
    assert (
        sorted((params["role"][0], params["database"][0]) for _, params, _, _ in requests)
        == [
            ("alice", "db_alice"),
        ]
        * 3
        + [("bob", "db_bob")] * 3
    )
    assert len(set(closed)) == 2


@pytest.mark.parametrize("stalled_sql", ["select version()", "SELECT 1"])
def test_clickhouse_http_timeout_closes_session_without_replay(http_boundary, connector_factory, stalled_sql):
    requests, closed, _, behavior = http_boundary
    connector = connector_factory()
    behavior["timeout"] = stalled_sql
    identity = DbImpersonation("role", "reader")
    failed = connector.execute_query("SELECT 1", impersonation=identity)
    assert not failed.success
    assert "timed out" in failed.error.lower()
    assert [sql for _, _, sql, _ in requests].count(stalled_sql) == 1
    assert len(closed) == 1
    behavior.clear()
    assert connector.execute_query("SELECT 1", impersonation=identity).success
    assert len(set(closed)) == 2
