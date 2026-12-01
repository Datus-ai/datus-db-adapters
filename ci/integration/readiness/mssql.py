import os

from datus_mssql import MSSQLConnector

from ._common import require_connection

require_connection(
    "mssql",
    MSSQLConnector(
        {
            "host": os.environ["MSSQL_HOST"],
            "port": os.environ["MSSQL_PORT"],
            "username": os.environ["MSSQL_USER"],
            "password": os.environ["MSSQL_PASSWORD"],
            "trust_server_certificate": os.environ["MSSQL_TRUST_SERVER_CERTIFICATE"],
            "hostname_in_certificate": os.environ.get("MSSQL_HOSTNAME_IN_CERTIFICATE"),
            "timeout_seconds": 5,
        }
    ),
)
