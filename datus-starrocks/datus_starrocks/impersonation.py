"""Exclusive PyMySQL transport for StarRocks impersonation."""

from contextlib import closing, suppress
from threading import Lock

from pymysql.connections import Connection
from pymysql.cursors import SSCursor
from sqlalchemy.engine import IteratorResult
from sqlalchemy.engine.result import SimpleResultMetaData

from datus_db_core import DbImpersonation, validate_impersonation_sql


class ImpersonatedConnection(Connection):
    def __init__(self, effective_user: str, effective_host: str, **kwargs):
        self._effective_account = f"'{effective_user}'@'{effective_host}'"
        super().__init__(**kwargs)

    def _request_authentication(self):
        # PyMySQL normally sends SET NAMES just after this hook. Switch identity
        # before any post-handshake SQL, including the driver's own setup.
        super()._request_authentication()
        self.query(f"EXECUTE AS {self._effective_account} WITH NO REVERT")


class ReadResult(IteratorResult):
    returns_rows = True

    def _soft_close(self, hard: bool = False, **kwargs):
        try:
            close = getattr(self.iterator, "close", None)
            if close is not None:
                close()
        finally:
            super()._soft_close(hard=hard, **kwargs)


class ImpersonatedSession:
    def __init__(self, connection: ImpersonatedConnection, identity: DbImpersonation):
        self.connection = connection
        self.identity = identity
        self.context: tuple[str, str] | None = None
        self.in_use = Lock()

    @property
    def invalidated(self):
        return not self.connection.open

    def close(self):
        if self.connection.open:
            # PyMySQL close sends COM_QUIT and closes the transport even if the write fails.
            with suppress(Exception):
                self.connection.close()

    def execute_control(self, sql: str):
        self.connection.query(sql)

    def commit(self):
        self.connection.commit()

    def exec_driver_sql(self, sql: str, **kwargs):
        validate_impersonation_sql(sql, "starrocks")
        execution_options = kwargs.get("execution_options") or {}
        if execution_options.get("stream_results"):
            return self._stream_result(sql)
        with self.connection.cursor() as cursor:
            cursor.execute(sql)
            columns = [column[0] for column in cursor.description or ()]
            return ReadResult(SimpleResultMetaData(columns), iter(cursor.fetchall()))

    def _stream_result(self, sql: str) -> ReadResult:
        def rows():
            with closing(self.connection.cursor(SSCursor)) as cursor:
                cursor.execute(sql)
                yield [column[0] for column in cursor.description or ()]
                for row in cursor:
                    yield row

        # Read metadata immediately, with the cursor already owned by the generator.
        iterator = rows()
        return ReadResult(SimpleResultMetaData(next(iterator)), iterator)

    def execute(self, statement):
        return self.exec_driver_sql(str(statement))
