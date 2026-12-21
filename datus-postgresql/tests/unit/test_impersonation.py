import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

import psycopg2
import pytest
from sqlalchemy import event
from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2
from sqlalchemy.pool import NullPool

from datus_db_core import DatusDbException, DbImpersonation, impersonation_scope
from datus_postgresql import PostgreSQLConnector

VERIFY_SQL = "SELECT CURRENT_USER, SESSION_USER"


@pytest.fixture
def pg_boundary(monkeypatch):
    connector = PostgreSQLConnector(
        {
            "username": "service",
            "database": "primary",
            "schema": "app",
            "query_timeout_seconds": 7,
            "read_timeout_seconds": 1,
        }
    )
    connections = []
    engines = []
    outcomes = {}
    deadlines = []
    create_engine = connector._create_engine

    def track_engine(*args, **kwargs):
        engine = create_engine(*args, **kwargs)
        engines.append(engine)
        event.listen(
            engine,
            "checkout",
            lambda connection, record, proxy: deadlines.append(record.info.get("datus_socket_deadline")),
        )
        return engine

    def connect(**kwargs):
        local, peer = socket.socketpair()
        local.settimeout(3)
        conn = Mock(autocommit=False)
        conn.events = []
        conn.dbname = kwargs["dbname"]
        conn.role = "service"
        conn.fileno.side_effect = local.fileno
        conn.socket = local
        conn.peer = peer
        conn.rollback.side_effect = lambda: conn.events.append("ROLLBACK")
        conn.commit.side_effect = lambda: pytest.fail("Impersonation committed")
        conn.close.side_effect = lambda: (conn.events.append("CLOSE"), local.close())

        def cursor(name=None):
            cur = Mock(name="cursor")
            cur.name = name
            cur.description = None
            cur.rowcount = -1
            cur.close.side_effect = lambda: conn.events.append("CURSOR CLOSE")

            def execute(sql, params=None):
                conn.events.append(sql)
                if outcomes.get("stall") == sql:
                    assert local.recv(1) == b""
                    raise psycopg2.OperationalError("Lost query response")
                if sql.startswith("SET LOCAL ROLE "):
                    conn.role = sql.removeprefix('SET LOCAL ROLE "').removesuffix('"').replace('""', '"')
                if sql == VERIFY_SQL:
                    columns, rows = ["current_user", "session_user"], [outcomes.get("identity", (conn.role, "service"))]
                elif sql.startswith("SELECT 10"):
                    if barrier := outcomes.get("barrier"):
                        barrier.wait(timeout=3)
                    columns, rows = ["n"], [(10,), (11,)]
                elif "FROM information_schema.tables" in sql:
                    columns, rows = ["table_schema", "table_name"], [("app", "items")]
                elif "FROM information_schema.views" in sql:
                    columns, rows = ["table_schema", "table_name"], [("app", "items_view")]
                elif "FROM information_schema.schemata" in sql:
                    columns, rows = ["schema_name"], [("app",), ("pg_catalog",)]
                elif "FROM pg_database" in sql:
                    columns, rows = ["datname"], [("primary",)]
                elif "FROM information_schema.columns" in sql:
                    columns = [
                        "table_schema",
                        "table_name",
                        "field",
                        "type",
                        "nullable",
                        "default_value",
                        "is_pk",
                        "comment",
                    ]
                    rows = [("app", "items", "id", "integer", "NO", None, True, None)]
                elif "AS depends_on_standalone_index" in sql:
                    columns = ["conname", "convalidated", "definition", "depends_on_standalone_index"]
                    rows = [("items_pk", True, "PRIMARY KEY (id)", False)]
                elif "pg_get_indexdef" in sql:
                    columns, rows = ["definition"], []
                elif sql.startswith("SELECT * FROM"):
                    columns, rows = ["id"], [(10,)]
                else:
                    return
                cur.description = [(col, 23, None, None, None, None, None) for col in columns]
                cur.fetchone.side_effect = lambda: rows.pop(0) if rows else None

                def fetchmany(size):
                    batch = rows[:size]
                    del rows[:size]
                    return batch

                cur.fetchmany.side_effect = fetchmany
                cur.fetchall.side_effect = lambda: fetchmany(len(rows))

            cur.execute.side_effect = execute
            return cur

        conn.cursor.side_effect = cursor
        connections.append(conn)
        return conn

    # Keep the real PostgreSQL SA dialect, events, and pool. Skip driver codec
    # registration and server-version discovery on the simulated DBAPI connection.
    monkeypatch.setattr(PGDialect_psycopg2, "on_connect", lambda self: None)
    monkeypatch.setattr(PGDialect_psycopg2, "initialize", lambda self, conn: None)
    monkeypatch.setattr(psycopg2, "connect", connect)
    monkeypatch.setattr(connector, "_create_engine", track_engine)
    for name in ("_ensure_engine", "_get_engine", "_inspector"):
        monkeypatch.setattr(connector, name, Mock(side_effect=AssertionError(f"Shared {name} used")))
    try:
        yield connector, connections, engines, outcomes, deadlines
    finally:
        connector.close()
        for conn in connections:
            conn.socket.close()
            conn.peer.close()


def test_postgresql_role_transaction_order_and_quoted_target(pg_boundary):
    connector, connections, engines, _, _ = pg_boundary
    assert connector.supports_impersonation is True
    with connector.impersonated_session(DbImpersonation("role", 'reader"One')):
        result = connector.execute_query("SELECT 10 AS n", "list", database_name="other", schema_name="reporting")
    assert result.success, result.error
    assert result.sql_return == [{"n": 10}, {"n": 11}]
    (engine,) = engines
    assert isinstance(engine.pool, NullPool)
    (conn,) = connections
    assert conn.dbname == "other"
    assert [sql for sql in conn.events if sql != "CURSOR CLOSE"][-8:] == [
        "SET TRANSACTION READ ONLY",
        'SET LOCAL ROLE "reader""One"',
        VERIFY_SQL,
        'SET LOCAL search_path TO "reporting"',
        "SET LOCAL statement_timeout = 7000",
        "SELECT 10 AS n",
        "ROLLBACK",
        "CLOSE",
    ]
    assert conn.socket.fileno() == -1
    assert not connector._engines


@pytest.mark.parametrize("identity", [("other", "service"), ("reader", "reader")])
def test_postgresql_rejects_unverified_role_and_rolls_back(pg_boundary, identity):
    connector, connections, _, outcomes, _ = pg_boundary
    outcomes["identity"] = identity
    result = connector.execute_query("SELECT 10", impersonation=DbImpersonation("role", "reader"))
    assert not result.success
    assert "role" in result.error.lower()
    (conn,) = connections
    assert VERIFY_SQL in conn.events
    assert "SELECT 10" not in conn.events
    assert conn.events[-2:] == ["ROLLBACK", "CLOSE"]


@pytest.mark.parametrize("dialect", ["postgres", "greenplum", "gaussdb", "hologres", "dws"])
def test_postgresql_connector_rejects_noncanonical_dialect(pg_boundary, dialect):
    connector, connections, _, _, _ = pg_boundary
    connector.dialect = dialect
    assert connector.supports_impersonation is False
    with impersonation_scope(DbImpersonation("role", "reader")):
        with pytest.raises(DatusDbException, match="does not support impersonation"):
            connector.test_connection()
    assert connections == []


def test_postgresql_derived_connector_cannot_inherit_capability():
    class PostgreSQLDerivedConnector(PostgreSQLConnector):
        pass

    connector = PostgreSQLDerivedConnector({"username": "service"})
    assert connector.dialect == "postgresql"
    assert connector.supports_impersonation is False


@pytest.mark.parametrize("method", ["execute_csv_iterator", "iter_query_batches"])
def test_postgresql_stream_keeps_role_and_closes_cursor_before_rollback(pg_boundary, method):
    connector, connections, _, _, _ = pg_boundary
    with connector.impersonated_session(DbImpersonation("role", "reader")):
        iterator = getattr(connector, method)("SELECT 10 AS n", 1)
        first = next(iterator)
        assert list(first) == ["n"] if method == "execute_csv_iterator" else first.to_pylist() == [{"n": 10}]
        (conn,) = connections
        assert conn.role == "reader"
        assert conn.events[-1] == "SELECT 10 AS n"
        iterator.close()
        assert conn.events[-3:] == ["CURSOR CLOSE", "ROLLBACK", "CLOSE"]


def test_postgresql_role_reads_metadata_without_shared_pool(pg_boundary):
    connector, connections, _, _, _ = pg_boundary
    with connector.impersonated_session(DbImpersonation("role", "reader")):
        assert connector.get_tables(schema_name="app") == ["primary.items"]
        assert connector.get_views(schema_name="app") == ["primary.items_view"]
        assert connector.get_schemas() == ["app"]
        assert connector.get_databases() == ["primary"]
        assert connector.get_schema(table_name="items")[0]["name"] == "id"
        assert connector.get_sample_rows(tables=["items"])[0]["sample_rows"] == "id\n10\n"
        ddl = connector._get_ddl("app", "items")
    assert 'CONSTRAINT "items_pk" PRIMARY KEY (id)' in ddl
    (constraints,) = [conn for conn in connections if any("AS depends_on_standalone_index" in s for s in conn.events)]
    assert 'SET LOCAL search_path TO "pg_catalog"' in constraints.events
    assert all(conn.role == "reader" and conn.socket.fileno() == -1 for conn in connections)


def test_postgresql_concurrent_roles_use_distinct_physical_connections(pg_boundary):
    connector, connections, _, outcomes, _ = pg_boundary
    outcomes["barrier"] = Barrier(2)

    def read(role):
        result = connector.execute_query(
            "SELECT 10", "list", database_name=role, impersonation=DbImpersonation("role", role)
        )
        assert result.success, result.error
        return result.sql_return

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert list(executor.map(read, ["alice", "bob"])) == [[{"n": 10}, {"n": 11}]] * 2
    assert sorted((conn.dbname, conn.role) for conn in connections) == [("alice", "alice"), ("bob", "bob")]
    assert all(conn.socket.fileno() == -1 for conn in connections)


@pytest.mark.parametrize("stalled_sql", [VERIFY_SQL, "SELECT 10"])
def test_postgresql_socket_deadline_closes_role_connection_without_replay(pg_boundary, stalled_sql):
    connector, connections, _, outcomes, deadlines = pg_boundary
    outcomes["stall"] = stalled_sql
    identity = DbImpersonation("role", "reader")
    result = connector.execute_query("SELECT 10", impersonation=identity)
    assert not result.success
    assert "timeout" in result.error.lower() or "timed out" in result.error.lower()
    (conn,) = connections
    (deadline,) = deadlines
    assert deadline.expired and deadline.socket.fileno() == -1
    assert conn.events.count(stalled_sql) == 1
    assert conn.socket.fileno() == -1
    outcomes.clear()
    assert connector.execute_query("SELECT 10", impersonation=identity).success
    assert len(connections) == 2
