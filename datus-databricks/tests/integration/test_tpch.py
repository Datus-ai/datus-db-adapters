import pytest

from datus_databricks.tpch_data import ROW_COUNTS, TPCH_TABLES

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("name,count", tuple(zip(TPCH_TABLES, ROW_COUNTS, strict=True)))
def test_tpch_table(tpch_setup, name, count):
    assert tpch_setup.identifier(table_name=name) in tpch_setup.get_tables()
    result = tpch_setup.execute_query(
        f"SELECT count(*) AS n FROM {tpch_setup.quote_identifier(name)}", result_format="list"
    )
    assert result.success, result.error
    assert result.sql_return == [{"n": count}]


@pytest.mark.parametrize("fmt", ["csv", "arrow", "pandas"])
def test_nations_per_region(tpch_setup, fmt):
    query = (
        "SELECT r.name AS region, COUNT(*) AS n FROM tpch_region r JOIN tpch_nation n "
        "ON r.regionkey=n.regionkey GROUP BY r.name ORDER BY r.name"
    )
    result = tpch_setup.execute({"sql_query": query}, result_format=fmt)
    assert result.success, result.error
    if fmt == "csv":
        import csv

        rows = list(csv.DictReader(result.sql_return.splitlines()))
    elif fmt == "arrow":
        rows = result.sql_return.to_pylist()
    else:
        rows = result.sql_return.to_dict("records")
    assert [(row["region"], int(row["n"])) for row in rows] == [
        ("AFRICA", 5),
        ("AMERICA", 5),
        ("ASIA", 5),
        ("EUROPE", 5),
        ("MIDDLE EAST", 5),
    ]
