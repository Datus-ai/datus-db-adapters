import csv
import io

import pytest

from datus_mssql.tpch_data import ROW_COUNTS, TPCH_TABLES

pytestmark = pytest.mark.integration


def test_tpch_tables(tpch_setup):
    assert set(tpch_setup.get_tables(database_name=tpch_setup.database_name, schema_name="dbo")) == set(TPCH_TABLES)


@pytest.mark.parametrize(("table", "expected"), list(zip(TPCH_TABLES, ROW_COUNTS, strict=True)))
def test_shared_tpch(tpch_setup, table, expected):
    result = tpch_setup.execute_query(f"SELECT COUNT_BIG(*) AS n FROM dbo.[{table}]", result_format="list")
    assert result.sql_return == [{"n": expected}]


@pytest.mark.parametrize("result_format", ["csv", "arrow", "pandas"])
def test_nations_per_region(tpch_setup, result_format):
    result = tpch_setup.execute_query(
        "SELECT r.name, COUNT_BIG(*) AS nations FROM dbo.tpch_region r JOIN dbo.tpch_nation n "
        "ON n.regionkey = r.regionkey GROUP BY r.name ORDER BY r.name",
        result_format=result_format,
    )
    assert result.success, result.error
    if result_format == "csv":
        rows = csv.DictReader(io.StringIO(result.sql_return))
    elif result_format == "arrow":
        rows = result.sql_return.to_pylist()
    else:
        rows = result.sql_return.to_dict("records")
    assert [(r["name"], int(r["nations"])) for r in rows] == [
        ("AFRICA", 5),
        ("AMERICA", 5),
        ("ASIA", 5),
        ("EUROPE", 5),
        ("MIDDLE EAST", 5),
    ]
