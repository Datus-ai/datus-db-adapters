"""Exclusive PyMySQL transport for StarRocks impersonation."""

from contextlib import suppress
from threading import Lock

from pymysql.connections import Connection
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

    def exec_driver_sql(self, sql: str, **kwargs):
        validate_impersonation_sql(sql, "starrocks")
        with self.connection.cursor() as cursor:
            cursor.execute(sql)
            columns = [column[0] for column in cursor.description or ()]
            return ReadResult(SimpleResultMetaData(columns), iter(cursor.fetchall()))

    def execute(self, statement):
        return self.exec_driver_sql(str(statement))
