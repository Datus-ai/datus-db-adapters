from xml.etree import ElementTree

import pytest

pytestmark = pytest.mark.integration


def test_json_apply_and_window(connector):
    sql = """SELECT j.n, ROW_NUMBER() OVER (ORDER BY j.n DESC) AS pos
             FROM (VALUES (N'{"items":[5,7]}'), (NULL)) p(doc)
             OUTER APPLY OPENJSON(p.doc, '$.items') WITH (n int '$') j ORDER BY pos"""
    assert connector.execute_query(sql, result_format="list").sql_return == [
        {"n": 7, "pos": 1},
        {"n": 5, "pos": 2},
        {"n": None, "pos": 3},
    ]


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
    assert connector.execute_ddl(
        "CREATE TABLE dbo.dml_output (id int IDENTITY PRIMARY KEY, n int, label nvarchar(20))"
    ).success
    inserted = connector.execute_insert(
        "INSERT INTO dbo.dml_output OUTPUT INSERTED.id, INSERTED.n VALUES (4, N'四'), (9, N'数据')"
    )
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
    assert connector.execute_query("SELECT id, n, label FROM dbo.dml_output", result_format="list").sql_return == [
        {"id": 2, "n": 9, "label": "数据"}
    ]


def test_native_estimated_plan(connector):
    # SQL Server requires SHOWPLAN_XML ON/OFF in separate batches on one connection.
    with connector._conn() as conn:
        conn.exec_driver_sql("SET SHOWPLAN_XML ON").close()
        try:
            plan = conn.exec_driver_sql("SELECT 42 AS planned_value").scalar_one()
        finally:
            conn.exec_driver_sql("SET SHOWPLAN_XML OFF").close()
    xml = ElementTree.fromstring(plan)
    assert xml.tag.endswith("}ShowPlanXML")
    assert any("planned_value" in node.get("StatementText", "") for node in xml.iter())


def test_invalid_sql_returns_database_error(connector):
    bad_sql = "SELECT missing_column FROM (VALUES (1)) AS source(present_column)"
    failed = connector.execute_query(bad_sql, result_format="list")
    assert failed.success is False
    assert "missing_column" in failed.error
