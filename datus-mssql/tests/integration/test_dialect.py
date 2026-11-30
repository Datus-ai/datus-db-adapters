import csv
import io

import pytest

from datus_mssql.tpch_data import ROW_COUNTS, TPCH_DATA, TPCH_DDL, TPCH_TABLES

pytestmark = pytest.mark.integration


def test_shared_tpch(connector):
    for ddl, insert, table, expected in zip(TPCH_DDL, TPCH_DATA, TPCH_TABLES, ROW_COUNTS, strict=True):
        assert connector.execute_ddl(ddl).success
        assert connector.execute_insert(insert).success
        result = connector.execute_query(f"SELECT COUNT(*) AS n FROM dbo.[{table}]", result_format="list")
        assert result.sql_return == [{"n": expected}]


def test_multipart_names_preserve_schema_and_literal_punctuation(connector, config):
    for schema, value in (("sales.a", 7), ("sales]b", 8)):
        quoted = connector.quote_identifier(schema)
        target = f"{quoted}.[line.item]]x]"
        assert connector.execute_ddl(f"CREATE SCHEMA {quoted}").success
        assert connector.execute_ddl(f"CREATE TABLE {target} (id int PRIMARY KEY)").success
        assert connector.execute_insert(f"INSERT INTO {target} VALUES ({value})").success
        assert connector.get_tables(database_name=config.database, schema_name=schema) == ["[line.item]]x]"]
        rows = connector.get_sample_rows(["line.item]x"], schema_name=schema)
        assert [(r["schema_name"], r["sample_rows"]) for r in rows] == [(schema, f"id\n{value}\n")]
        assert connector.get_schema(schema_name=schema, table_name="line.item]x")[0]["pk"]
        scoped = connector.get_tables(schema_name=schema)
        assert scoped == [
            connector.identifier(database_name=config.database, schema_name=schema, table_name="line.item]x")
        ]
        assert connector.execute_query(f"SELECT id FROM {scoped[0]}", result_format="list").sql_return == [
            {"id": value}
        ]
    assert connector.execute_ddl("CREATE TABLE dbo.[order] (id int)").success
    scoped_order = connector.identifier(database_name=config.database, schema_name="dbo", table_name="order")
    assert scoped_order in connector.get_tables(schema_name="dbo")
    assert connector.execute_query(f"SELECT COUNT(*) AS n FROM {scoped_order}", result_format="list").sql_return == [
        {"n": 0}
    ]
    omitted = connector.full_name(database_name=config.database, table_name="order")
    assert omitted == f"[{config.database}]..[order]"
    assert connector.execute_query(f"SELECT COUNT(*) AS n FROM {omitted}", result_format="list").sql_return == [
        {"n": 0}
    ]
    assert [row["schema_name"] for row in connector.get_tables_with_ddl(tables=[omitted])] == ["dbo"]
    listed = connector.get_tables()
    names = [name for name in listed if name.endswith(".[line.item]]x]")]
    assert len(names) == 2
    for listed_name in names:
        (sample,) = connector.get_sample_rows([listed_name])
        assert sample["identifier"] == listed_name
        (definition,) = connector.get_tables_with_ddl(tables=[listed_name])
        assert "PRIMARY KEY" in definition["definition"]


@pytest.mark.filterwarnings("error:Did not recognize type:sqlalchemy.exc.SAWarning")
def test_builtin_clr_column_metadata_and_samples(connector):
    assert connector.execute_ddl(
        "CREATE TABLE dbo.clr_values (tree_path hierarchyid, earth_point geography, plane_point geometry)"
    ).success
    assert connector.execute_insert(
        "INSERT INTO dbo.clr_values VALUES (hierarchyid::Parse('/2/'), geography::Point(10,20,4326), "
        "geometry::Point(10,20,0))"
    ).success

    types = {"tree_path": "hierarchyid", "earth_point": "geography", "plane_point": "geometry"}
    columns = connector.get_schema(schema_name="dbo", table_name="clr_values")
    assert {column["name"]: column["type"].lower() for column in columns} == types
    (table,) = connector.get_tables_with_ddl(schema_name="dbo", tables=["clr_values"])
    for column, sql_type in types.items():
        assert f"{column} {sql_type}" in table["definition"].lower()

    expected = connector.execute_query(
        "SELECT CONVERT(varbinary(max), tree_path) AS tree_path, CONVERT(varbinary(max), earth_point) AS earth_point, "
        "CONVERT(varbinary(max), plane_point) AS plane_point FROM dbo.clr_values",
        result_format="list",
    )
    assert expected.success
    (sample,) = connector.get_sample_rows(schema_name="dbo", tables=["clr_values"], top_n=1)
    assert list(csv.DictReader(io.StringIO(sample["sample_rows"]))) == [
        {column: str(value) for column, value in expected.sql_return[0].items()}
    ]


def test_json_apply_and_window(connector):
    sql = """SELECT j.n, ROW_NUMBER() OVER (ORDER BY j.n DESC) AS pos
             FROM (VALUES (N'{"items":[5,7]}'), (NULL)) p(doc)
             OUTER APPLY OPENJSON(p.doc, '$.items') WITH (n int '$') j ORDER BY pos"""
    assert connector.execute_query(sql, result_format="list").sql_return == [
        {"n": 7, "pos": 1},
        {"n": 5, "pos": 2},
        {"n": None, "pos": 3},
    ]


def test_untrusted_dev_certificate(config):
    from datus_db_core import DatusDbException
    from datus_mssql import MSSQLConnector

    db = MSSQLConnector(config.model_copy(update={"trust_server_certificate": False}))
    try:
        with pytest.raises(DatusDbException, match="(?i)certificate|SSL Provider"):
            db.test_connection()
    finally:
        db.close()


def test_statement_deadline_cancels_blocked_read_and_pool_recovers(connector, config):
    from datus_mssql import MSSQLConnector

    table = "blocked_reader"
    assert connector.execute_ddl(f"CREATE TABLE {table} (id int)").success
    assert connector.execute_insert(f"INSERT INTO {table} VALUES (1)").success
    reader = MSSQLConnector(config.model_copy(update={"query_timeout_seconds": 10}))
    try:
        with connector._conn() as writer:
            writer.exec_driver_sql(f"UPDATE {table} SET id = 2").close()
            blocked = reader.execute_query(f"SELECT id FROM {table}", query_timeout_seconds=1)
            assert not blocked.success and "timeout" in blocked.error.lower()
        assert reader.execute_query(f"SELECT id FROM {table}", result_format="list").sql_return == [{"id": 1}]
        with reader._conn() as conn:
            assert conn.connection.driver_connection.timeout == 10
    finally:
        reader.close()


def test_iso_week_and_pivot(connector):
    with connector._conn() as conn:
        for setting in (1, 7):
            conn.exec_driver_sql(f"SET DATEFIRST {setting}").close()
            assert (
                str(conn.exec_driver_sql("SELECT DATETRUNC(iso_week, CAST('20240107' AS date))").scalar_one())
                == "2024-01-01"
            )
    result = connector.execute_query(
        """SELECT [north], [south]
        FROM (VALUES (N'north',2),(N'north',3),(N'south',7)) r(region, amount)
        PIVOT (SUM(amount) FOR region IN ([north],[south])) p""",
        result_format="list",
    )
    assert result.sql_return == [{"north": 5, "south": 7}]


def test_identity_and_output_rows_survive_commit(connector):
    assert connector.execute_ddl("CREATE TABLE dbo.dml_output (id int IDENTITY PRIMARY KEY, n int)").success
    inserted = connector.execute_insert("INSERT INTO dbo.dml_output OUTPUT INSERTED.id, INSERTED.n VALUES (4), (9)")
    assert inserted.row_count == 2 and sorted(inserted.sql_return, key=lambda row: row["id"]) == [
        {"id": 1, "n": 4},
        {"id": 2, "n": 9},
    ]
    updated = connector.execute_update(
        "UPDATE dbo.dml_output SET n = n + 1 OUTPUT DELETED.n AS old, INSERTED.n AS new WHERE id = 1"
    )
    assert updated.sql_return == [{"old": 4, "new": 5}]
    deleted = connector.execute_delete("DELETE FROM dbo.dml_output OUTPUT DELETED.id WHERE n = 5")
    assert deleted.sql_return == [{"id": 1}]
    assert connector.execute_query("SELECT id, n FROM dbo.dml_output", result_format="list").sql_return == [
        {"id": 2, "n": 9}
    ]
