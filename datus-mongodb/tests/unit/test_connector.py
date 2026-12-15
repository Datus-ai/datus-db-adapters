import csv
import json
from datetime import datetime, timezone
from importlib.metadata import entry_points
from io import StringIO
from unittest.mock import MagicMock

import pyarrow as pa
import pytest
from bson import Binary, Decimal128, Int64, ObjectId, encode
from bson.datetime_ms import DatetimeMS
from bson.raw_bson import RawBSONDocument
from pydantic import ValidationError

from datus_db_core import BaseSqlConnector, ConnectorRegistry, ExecuteSQLResult
from datus_mongodb import MongoDBConfig, MongoDBConnector
from datus_mongodb import connector as mongo_connector


def test_registry_discovers_sql_connector():
    entry_point = next(ep for ep in entry_points(group="datus.adapters") if ep.name == "mongodb")
    entry_point.load()()
    config = {"uri": "mongodb://127.0.0.1:27017", "database": "sales"}
    with ConnectorRegistry.create_connector("mongodb", config) as connector:
        assert isinstance(connector, BaseSqlConnector)
        assert connector.dialect == "mongodb"
        assert connector.get_databases() == ["sales"]
    assert ConnectorRegistry.get_metadata("mongodb").config_class is MongoDBConfig


@pytest.mark.parametrize(
    ("sql", "error"),
    [
        ("DELETE FROM orders", "read-only"),
        ("SELECT order_no FROM orders; SELECT 2", "one read-only SELECT"),
        ("SELECT order_no FROM other.orders", "single collection in the configured database"),
        ("SELECT o.order_no FROM orders o JOIN other x ON o.order_no = x.order_no", "single collection"),
    ],
)
def test_sql_connector_rejects_writes_and_out_of_scope_queries(sql, error):
    with MongoDBConnector({"uri": "mongodb://127.0.0.1:1", "database": "sales"}) as connector:
        result = connector.execute({"sql_query": sql})
        assert not result.success
        assert error in result.error


@pytest.mark.parametrize("sql", ["SELECT 'unclosed FROM orders", "SELECT order_no FROM orders /*"])
def test_execute_query_reports_tokenization_errors(sql):
    with MongoDBConnector({"uri": "mongodb://127.0.0.1:1", "database": "sales"}) as connector:
        result = connector.execute_query(sql)
        assert not result.success
        assert result.sql_query == sql
        assert "Error tokenizing" in result.error


def test_config_redacts_uri_on_validation_failure():
    uri = "mysql://reader:secret-value@example.org"
    with pytest.raises(ValidationError, match="Expected a mongodb://") as exc:
        MongoDBConfig(uri=uri, database="sales")
    assert "secret-value" not in str(exc.value)


@pytest.mark.parametrize(
    "pipeline",
    [
        [{"$out": "export"}],
        [{"$merge": "export"}],
        [{"$lookup": {"from": "unrelated"}}],
        [{"$group": {"_id": None, "amount": {"$accumulator": {"init": "test"}}}}],
    ],
)
def test_rejects_unsupported_pipeline_before_using_driver(pipeline):
    with MongoDBConnector({"uri": "mongodb://127.0.0.1:1", "database": "sales"}) as connector:
        with pytest.raises(ValueError, match="Unsupported MongoDB aggregation stage|Server-side JavaScript"):
            connector.aggregate("orders", pipeline)


@pytest.mark.parametrize("limit", [True, 0, 10_001])
def test_find_rejects_invalid_limit(limit):
    with MongoDBConnector({"uri": "mongodb://127.0.0.1:1", "database": "sales"}) as connector:
        with pytest.raises(ValueError, match="Expected a row limit"):
            connector.find("orders", limit=limit)


@pytest.fixture
def sql_connector(tmp_path, monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(mongo_connector.pymongo, "MongoClient", lambda *args, **kwargs: client)
    database = client["sales"]
    query_database = database.with_options.return_value
    aggregate = query_database["orders"].aggregate

    def connect(properties, documents):
        schema_file = tmp_path / "schema.json"
        schema_file.write_text(json.dumps({"sales": {"orders": {"bsonType": "object", "properties": properties}}}))
        encoded_rows = [encode(document) for document in documents]

        def with_options(*, codec_options):
            aggregate.return_value.__enter__.return_value = [
                RawBSONDocument(row, codec_options) for row in encoded_rows
            ]
            return query_database

        database.with_options.side_effect = with_options
        return MongoDBConnector({"uri": "mongodb://127.0.0.1:1", "database": "sales", "schema_file": schema_file})

    return connect


def test_sql_container_projection_and_export_types(sql_connector):
    properties = {
        "order_no": {"bsonType": "int"},
        "details": {"bsonType": ["object", "null"]},
        "items": {
            "bsonType": "array",
            "items": {"bsonType": "object", "properties": {"label": {"bsonType": "string"}}},
        },
        "mixed": {"anyOf": [{"bsonType": "object"}, {"bsonType": "string"}]},
    }
    details = {
        "id": ObjectId("650000000000000000000000"),
        "date": datetime(2026, 12, 10, tzinfo=timezone.utc),
        "before_epoch": datetime(1969, 12, 31, tzinfo=timezone.utc),
        "after_year_9999": DatetimeMS(253402300800000),
        "decimal": Decimal128("123.40"),
        "int": 1,
        "long": Int64(9223372036854775807),
        "double": 1.5,
        "bin": Binary(b"abc", 128),
        "special": [float("nan"), float("inf"), -float("inf"), None],
        "city": "Zürich",
    }
    rows = [
        {"order_no": 1, "details": details, "items": [{"label": 'a,"b"'}], "mixed": "x"},
        {"order_no": 2, "details": None, "items": [], "mixed": {"n": None}},
        {"order_no": 3, "mixed": None},
        {"order_no": 4},
    ]
    sql = "SELECT order_no, details, items, mixed FROM orders"
    with sql_connector(properties, rows) as connector:
        arrow = connector.execute_query(sql, result_format="arrow")
        assert arrow.success, arrow.error
        table = arrow.sql_return
        assert list(table.schema.types) == [pa.int64(), pa.string(), pa.string(), pa.string()]
        first, second, third, fourth = table.to_pylist()
        assert first["order_no"] == 1
        expected_details = {
            "id": {"$oid": "650000000000000000000000"},
            "date": {"$date": "2026-12-10T00:00:00Z"},
            "before_epoch": {"$date": {"$numberLong": "-86400000"}},
            "after_year_9999": {"$date": {"$numberLong": "253402300800000"}},
            "decimal": {"$numberDecimal": "123.40"},
            "int": 1,
            "long": 9223372036854775807,
            "double": 1.5,
            "bin": {"$binary": {"base64": "YWJj", "subType": "80"}},
            "special": [
                {"$numberDouble": "NaN"},
                {"$numberDouble": "Infinity"},
                {"$numberDouble": "-Infinity"},
                None,
            ],
            "city": "Zürich",
        }
        assert first["details"] == json.dumps(expected_details, ensure_ascii=False, separators=(",", ":"))
        assert "Zürich" in first["details"]
        assert first["items"] == r'[{"label":"a,\"b\""}]'
        assert first["mixed"] == '"x"'
        assert second == {"order_no": 2, "details": None, "items": "[]", "mixed": '{"n":null}'}
        assert third == {"order_no": 3, "details": None, "items": None, "mixed": None}
        assert fourth == {"order_no": 4, "details": None, "items": None, "mixed": None}
        plain = connector.execute_query(sql, result_format="list")
        assert plain.success, plain.error
        assert plain.sql_return == [first, second, third, fourth]
        exported = connector.execute_query(sql, result_format="csv")
        assert exported.success, exported.error
        csv_rows = list(csv.DictReader(StringIO(exported.sql_return)))
        assert csv_rows[0]["details"] == first["details"]
        assert csv_rows[0]["items"] == first["items"]
        assert csv_rows[2]["details"] == ""


def test_sql_container_projection_cumulative_utf8_budget(sql_connector, monkeypatch):
    document = {
        "details": {
            "id": ObjectId("650000000000000000000000"),
            "date": datetime(2026, 12, 10, tzinfo=timezone.utc),
            "city": "Zürich",
        }
    }
    rows = [document, document]
    expected_json = '{"id":{"$oid":"650000000000000000000000"},"date":{"$date":"2026-12-10T00:00:00Z"},"city":"Zürich"}'
    row_json_bytes = len(expected_json.encode("utf-8"))
    total_json_bytes = len(rows) * row_json_bytes
    overflow_limit = total_json_bytes - 1
    assert row_json_bytes < overflow_limit
    assert len(rows) * len(encode(document)) < overflow_limit
    assert len(rows) * len(expected_json) < overflow_limit

    with sql_connector({"details": {"bsonType": "object"}}, rows) as connector:
        sql = "SELECT details FROM orders"
        monkeypatch.setattr(mongo_connector, "_MAX_SQL_RESULT_BYTES", total_json_bytes)
        exact_fit = connector.execute_query(sql, result_format="list")
        assert exact_fit.success, exact_fit.error
        assert exact_fit.sql_return == [{"details": expected_json}] * len(rows)

        monkeypatch.setattr(mongo_connector, "_MAX_SQL_RESULT_BYTES", overflow_limit)
        limited = connector.execute_query(sql, result_format="list")
        assert limited.success is False
        assert limited.error == "MongoDB JSON result limit exceeded; use a query limit or narrower filters"


@pytest.mark.parametrize(
    ("bson_type", "value", "error"),
    [
        pytest.param("date", DatetimeMS(253402300800000), "does not match its BSON schema", id="out-of-range-date"),
        pytest.param("binData", Binary(b"abc", 128), "unsupported BSON type", id="unsupported-bin-data"),
        pytest.param("double", float("nan"), "does not match its BSON schema", id="non-finite-double"),
    ],
)
def test_sql_rejects_unsupported_scalar_results(sql_connector, bson_type, value, error):
    with sql_connector({"metric": {"bsonType": bson_type}}, [{"metric": value}]) as connector:
        result = connector.execute_query("SELECT metric FROM orders", result_format="list")
    assert isinstance(result, ExecuteSQLResult)
    assert result.success is False
    assert error in result.error
