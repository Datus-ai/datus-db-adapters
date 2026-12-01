import os
import uuid
from contextlib import closing, contextmanager

import pytest

from datus_mssql import MSSQLConfig, MSSQLConnector

pytestmark = pytest.mark.integration


@contextmanager
def isolated_database():
    admin = MSSQLConfig(
        host=os.environ.get("MSSQL_HOST", "127.0.0.1"),
        port=os.environ.get("MSSQL_PORT", 1433),
        username=os.environ.get("MSSQL_USER", "sa"),
        password=os.environ["MSSQL_PASSWORD"],
        hostname_in_certificate=os.environ.get("MSSQL_HOSTNAME_IN_CERTIFICATE"),
        trust_server_certificate=os.environ.get("MSSQL_TRUST_SERVER_CERTIFICATE", "false"),
    )
    name = "adapter_" + uuid.uuid4().hex
    with closing(MSSQLConnector(admin)) as db:
        with db._ensure_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(f"CREATE DATABASE [{name}]")
        try:
            yield admin.model_copy(update={"database": name})
        finally:
            with db._ensure_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.exec_driver_sql(f"ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE")
                conn.exec_driver_sql(f"DROP DATABASE [{name}]")


@pytest.fixture
def config():
    with isolated_database() as settings:
        yield settings


@pytest.fixture
def connector(config):
    db = MSSQLConnector(config)
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="session")
def tpch_setup():
    from datus_mssql.tpch_data import TPCH_DATA, TPCH_DDL

    with isolated_database() as settings, MSSQLConnector(settings) as db:
        for ddl, insert in zip(TPCH_DDL, TPCH_DATA, strict=True):
            result = db.execute_ddl(ddl)
            assert result.success, result.error
            result = db.execute_insert(insert)
            assert result.success, result.error
        yield db
