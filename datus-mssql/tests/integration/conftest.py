import os
import uuid

import pytest

from datus_mssql import MSSQLConfig, MSSQLConnector

pytestmark = pytest.mark.integration


@pytest.fixture(scope="session")
def config():
    admin = MSSQLConfig(
        host=os.environ.get("MSSQL_HOST", "127.0.0.1"),
        port=os.environ.get("MSSQL_PORT", 1433),
        username=os.environ.get("MSSQL_USER", "sa"),
        password=os.environ["MSSQL_PASSWORD"],
        trust_server_certificate=os.environ.get("MSSQL_TRUST_SERVER_CERTIFICATE", "false"),
    )
    db = MSSQLConnector(admin)
    name = "adapter_" + uuid.uuid4().hex
    try:
        with db._ensure_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(f"CREATE DATABASE [{name}]")
        yield admin.model_copy(update={"database": name})
    finally:
        with db._ensure_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(
                f"IF DB_ID('{name}') IS NOT NULL ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE"
            )
            conn.exec_driver_sql(f"DROP DATABASE IF EXISTS [{name}]")
        db.close()


@pytest.fixture
def connector(config):
    db = MSSQLConnector(config)
    try:
        yield db
    finally:
        db.close()
