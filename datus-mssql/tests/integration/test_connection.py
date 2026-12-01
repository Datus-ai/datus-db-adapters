import pytest

pytestmark = pytest.mark.integration


def test_untrusted_dev_certificate(config):
    from datus_db_core import DatusDbException
    from datus_mssql import MSSQLConnector

    settings = {"trust_server_certificate": False}
    expected_error = "(?i)certificate|SSL Provider"
    if not config.trust_server_certificate:
        # Reach the same server with the same CA, but expect the wrong certificate name.
        settings["hostname_in_certificate"] = "wrong-host.invalid"
        expected_error = "(?i)name.*(mismatch|does not match)|principal name is incorrect"
    db = MSSQLConnector(config.model_copy(update=settings))
    try:
        with pytest.raises(DatusDbException, match=expected_error):
            db.test_connection()
    finally:
        db.close()


@pytest.mark.parametrize(("driver_timeout", "override"), [(1, None), (10, 1)])
def test_statement_deadline_cancels_blocked_read_and_pool_recovers(connector, config, driver_timeout, override):
    from sqlalchemy import event

    from datus_mssql import MSSQLConnector

    table = "blocked_reader"
    assert connector.execute_ddl(f"CREATE TABLE {table} (id int)").success
    assert connector.execute_insert(f"INSERT INTO {table} VALUES (1)").success
    reader = MSSQLConnector(
        config.model_copy(update={"timeout_seconds": driver_timeout, "query_timeout_seconds": None})
    )

    @event.listens_for(reader._ensure_engine(), "connect")
    def bound_lock_wait(dbapi_connection, _record):
        # The server releases a blocked read even if ODBC cancellation regresses.
        with dbapi_connection.cursor() as cursor:
            cursor.execute("SET LOCK_TIMEOUT 6000")

    try:
        with connector._conn() as writer:
            writer.exec_driver_sql(f"UPDATE {table} SET id = 2").close()
            blocked = reader.execute_query(f"SELECT id FROM {table}", query_timeout_seconds=override)
            assert not blocked.success and "HYT00" in blocked.error, blocked.error
        assert reader.execute_query(f"SELECT id FROM {table}", result_format="list").sql_return == [{"id": 1}]
        with reader._conn() as conn:
            assert conn.connection.driver_connection.timeout == driver_timeout
    finally:
        reader.close()


def test_connection_context_and_default_statement_bound(config):
    from sqlalchemy import event

    from datus_mssql import MSSQLConnector

    settings = config.model_copy(update={"timeout_seconds": 3, "query_timeout_seconds": None}).model_dump()
    with MSSQLConnector(settings) as db:
        deadlines = []

        @event.listens_for(db._ensure_engine(), "before_cursor_execute")
        def capture_driver_deadline(conn, *_):
            deadlines.append(conn.connection.driver_connection.timeout)

        assert db.test_connection()
        assert deadlines and set(deadlines) == {3}
        deadlines.clear()
        assert "dbo" in db.get_schemas()
        assert deadlines and set(deadlines) == {3}


def test_lost_session_is_discarded_without_replaying_the_statement(connector, config):
    from sqlalchemy import event

    from datus_mssql import MSSQLConnector

    with MSSQLConnector(config) as reader:
        with reader._conn() as conn:
            session = int(conn.exec_driver_sql("SELECT @@SPID").scalar_one())
        attempts = []
        invalidated = []

        @event.listens_for(reader._ensure_engine(), "before_cursor_execute")
        def disconnect_before_select(conn, cursor, statement, *_):
            if "lost_session_probe" in statement:
                attempts.append(statement)
                with connector._ensure_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
                    admin.exec_driver_sql(f"KILL {session}").close()

        event.listen(reader._ensure_engine(), "invalidate", lambda *args: invalidated.append(True))
        failed = reader.execute_query("SELECT 1 AS lost_session_probe", query_timeout_seconds=2)
        assert not failed.success
        assert len(attempts) == 1
        assert invalidated == [True]
        assert reader.execute_query("SELECT 7 AS n", result_format="list").sql_return == [{"n": 7}]
