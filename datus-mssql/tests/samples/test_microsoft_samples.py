"""Run explicitly after restoring Microsoft's two backups into the testkit service."""

import os

import pytest
import yaml

from datus_mssql import MSSQLConnector

pytestmark = [pytest.mark.integration, pytest.mark.acceptance]


@pytest.fixture
def settings():
    if not os.environ.get("MSSQL_TEST_OFFICIAL_SAMPLES"):
        pytest.skip("Set MSSQL_TEST_OFFICIAL_SAMPLES after restoring both Microsoft sample databases")
    return dict(
        host=os.environ.get("MSSQL_HOST", "127.0.0.1"),
        port=int(os.environ["MSSQL_PORT"]),
        username=os.environ.get("MSSQL_USER", "sa"),
        password=os.environ["MSSQL_PASSWORD"],
        trust_server_certificate=True,
    )


def test_adventureworks_page_and_semantic_count(settings):
    from dosi_engine import Engine

    db = MSSQLConnector(dict(settings, database="AdventureWorks2022"))
    try:
        result = db.execute_query(
            """SELECT Name FROM Production.ProductCategory
            ORDER BY ProductCategoryID OFFSET 1 ROWS FETCH NEXT 2 ROWS ONLY""",
            result_format="list",
        )
        assert result.sql_return == [{"Name": "Components"}, {"Name": "Clothing"}]
    finally:
        db.close()

    model = {
        "version": "0.3.0.dev0",
        "name": "catalog",
        "datasets": [
            {
                "name": "category",
                "source": "Production.ProductCategory",
                "fields": [{"name": "id", "expression": {"sql": "ProductCategoryID"}}],
            }
        ],
        "metrics": [{"name": "categories", "expression": {"sql": "COUNT(category.id)"}}],
    }
    product = Engine(
        model_text=yaml.safe_dump(model),
        connections={"aw": dict(settings, type="mssql", database="AdventureWorks2022")},
    )
    result = product.execute({"metrics": ["categories"]}, connection="aw")
    assert result["dialect"] == "mssql" and result["rows"] == [{"categories": 4}]


@pytest.fixture
def adventureworks_metrics(settings):
    from dosi_engine import Engine

    model = {
        "version": "0.3.0.dev0",
        "name": "warehouse_metrics",
        "datasets": [
            {
                "name": "category",
                "source": "Production.ProductCategory",
                "fields": [
                    {"name": "units", "datatype": "Integer", "expression": {"sql": "ProductCategoryID * 500000000"}},
                    {
                        "name": "precise",
                        "datatype": "Decimal",
                        "expression": {
                            "sql": "CASE WHEN ProductCategoryID = 1 THEN CAST('1.000000000001' AS DECIMAL(38,12)) "
                            "ELSE CAST('1.000000000002' AS DECIMAL(38,12)) END"
                        },
                    },
                    {
                        "name": "large",
                        "datatype": "Integer",
                        "expression": {
                            "sql": "CASE WHEN ProductCategoryID = 1 THEN CAST(9007199254740993 AS BIGINT) END"
                        },
                    },
                ],
            },
            {
                "name": "product_text",
                "source": "Production.ProductDescription",
                "fields": [{"name": "description", "datatype": "String", "expression": {"sql": "Description"}}],
            },
        ],
        "metrics": [
            {"name": "units_total", "expression": {"sql": "SUM(category.units)"}},
            {"name": "large_total", "expression": {"sql": "SUM(category.large)"}},
            {"name": "mean", "expression": {"sql": "AVG(DISTINCT category.precise)"}},
            {
                "name": "matches",
                "expression": {"sql": "SUM(CASE WHEN product_text.description = '铬钢。' THEN 1 ELSE 0 END)"},
            },
        ],
    }
    return Engine(
        model_text=yaml.safe_dump(model),
        connections={"aw": dict(settings, type="mssql", database="AdventureWorks2022")},
    )


def test_adventureworks_integer_sum_and_unicode(adventureworks_metrics):
    (row,) = adventureworks_metrics.execute({"metrics": ["units_total", "large_total"]}, connection="aw")["rows"]
    assert row == {"units_total": 5_000_000_000, "large_total": 9_007_199_254_740_993}
    assert adventureworks_metrics.execute({"metrics": ["matches"]}, connection="aw")["rows"] == [{"matches": 1}]


def test_adventureworks_distinct_decimal_average(adventureworks_metrics):
    (row,) = adventureworks_metrics.execute({"metrics": ["mean"]}, connection="aw")["rows"]
    assert row["mean"] == pytest.approx(1.0000000000015, rel=0, abs=2e-15)


def test_wideworldimporters_temporal_history(settings):
    db = MSSQLConnector(dict(settings, database="WideWorldImporters"))
    try:
        result = db.execute_query(
            """SELECT CityID, CityName
            FROM Application.Cities FOR SYSTEM_TIME AS OF '2016-05-01T00:00:00'
            WHERE CityID = 1""",
            result_format="list",
        )
        assert result.sql_return == [{"CityID": 1, "CityName": "Aaronsburg"}]
    finally:
        db.close()
