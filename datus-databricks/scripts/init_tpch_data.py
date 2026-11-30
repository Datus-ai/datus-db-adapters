"""Load the shared sample data into a dedicated Databricks schema."""

import argparse

from datus_databricks import DatabricksConnector
from datus_databricks.tpch_data import environment_config, initialize_tpch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog")
    parser.add_argument("--schema")
    parser.add_argument("--drop", action="store_true", help="Replace the five TPC-H sample tables")
    args = parser.parse_args()
    db = DatabricksConnector(environment_config(catalog=args.catalog, schema=args.schema))
    try:
        initialize_tpch(db, drop=args.drop)
    finally:
        db.close()


if __name__ == "__main__":
    main()
