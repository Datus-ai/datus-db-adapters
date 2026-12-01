"""Populate the five shared TPC-H tables in a SQL Server test database."""

import argparse
import os

from datus_mssql import MSSQLConfig, MSSQLConnector
from datus_mssql.tpch_data import ROW_COUNTS, TPCH_DATA, TPCH_DDL, TPCH_TABLES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.getenv("MSSQL_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MSSQL_PORT", "1433")))
    parser.add_argument("--username", default=os.getenv("MSSQL_USER", "sa"))
    parser.add_argument("--password", default=os.getenv("MSSQL_PASSWORD"))
    parser.add_argument("--database", default=os.getenv("MSSQL_DATABASE"), required="MSSQL_DATABASE" not in os.environ)
    parser.add_argument("--schema", default=os.getenv("MSSQL_SCHEMA", "dbo"))
    parser.add_argument(
        "--trust-server-certificate",
        action="store_true",
        default=os.getenv("MSSQL_TRUST_SERVER_CERTIFICATE", "false").lower() == "true",
    )
    parser.add_argument("--drop", action="store_true", help="Replace the five existing TPC-H tables in this schema")
    args = parser.parse_args()
    config = MSSQLConfig.model_validate({k: v for k, v in vars(args).items() if k != "drop"})
    connector = MSSQLConnector(config)
    try:
        # Any failure rolls back both the DDL and the data in this invocation.
        with connector._ensure_engine().begin() as conn:
            for name, ddl, insert, count in zip(TPCH_TABLES, TPCH_DDL, TPCH_DATA, ROW_COUNTS, strict=True):
                table = connector.full_name(schema_name=args.schema, table_name=name)
                if args.drop:
                    conn.exec_driver_sql(f"DROP TABLE IF EXISTS {table}")
                conn.exec_driver_sql(ddl.replace(f'"{name}"', table, 1))
                conn.exec_driver_sql(insert.replace(f'"{name}"', table, 1))
                actual = conn.exec_driver_sql(f"SELECT COUNT_BIG(*) FROM {table}").scalar_one()
                if actual != count:
                    raise ValueError(f"{table} contains {actual} rows, expected {count}")
    finally:
        connector.close()


if __name__ == "__main__":
    main()
