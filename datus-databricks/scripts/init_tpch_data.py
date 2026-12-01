"""Load the shared sample data into a dedicated Databricks schema."""

import argparse

from datus_databricks import DatabricksConnector
from datus_databricks.tpch_data import environment_config, initialize_tpch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host")
    parser.add_argument("--warehouse-id")
    parser.add_argument("--http-path")
    parser.add_argument("--auth-mode", choices=("access_token", "oauth_profile", "oauth_m2m"))
    parser.add_argument("--profile")
    parser.add_argument("--client-id")
    parser.add_argument("--access-token", help="Defaults to DATABRICKS_TOKEN")
    parser.add_argument("--client-secret", help="Defaults to DATABRICKS_CLIENT_SECRET")
    parser.add_argument("--catalog")
    parser.add_argument("--schema")
    parser.add_argument("--drop", action="store_true", help="Replace the five TPC-H sample tables")
    options = vars(parser.parse_args())
    drop = options.pop("drop")
    db = DatabricksConnector(environment_config(**options))
    try:
        initialize_tpch(db, drop=drop)
    finally:
        db.close()


if __name__ == "__main__":
    main()
