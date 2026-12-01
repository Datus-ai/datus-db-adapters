import re
from contextlib import contextmanager

import pandas as pd
from sqlalchemy import MetaData, Table, event, inspect
from sqlalchemy.dialects.mssql.base import MSIdentifierPreparer
from sqlalchemy.schema import CreateTable
from sqlalchemy.sql import quoted_name
from sqlalchemy.types import UserDefinedType

from datus_db_core import DatusDbException, ExecuteSQLResult
from datus_sqlalchemy import SQLAlchemyConnector

from .config import MSSQLConfig
from .handlers import connection_url, parse_identifier


def _reflected_clr_type(sql_name):
    class CLRType(UserDefinedType):
        cache_ok = True

        def get_col_spec(self, **kw):
            return sql_name

    return CLRType


_BUILTIN_CLR_TYPES = {name: _reflected_clr_type(name) for name in ("hierarchyid", "geography", "geometry")}
_SQL_SS_UDT = -151  # Microsoft ODBC type code for serialized CLR values.


class MSSQLConnector(SQLAlchemyConnector):
    """Connect over encrypted TCP with Microsoft's ODBC Driver 18."""

    def __init__(self, config: MSSQLConfig | dict):
        config = MSSQLConfig.model_validate(config)
        super().__init__(connection_url(config), dialect="mssql", timeout_seconds=config.timeout_seconds)
        self.config = config
        self._default_database = config.database
        self._default_schema = config.schema_name
        self.configure_connection(connect_args={"timeout": config.timeout_seconds})

    def _create_engine(self, connection_string, **options):
        engine = super()._create_engine(connection_string, **options)
        engine.dialect.ischema_names = {**_BUILTIN_CLR_TYPES, **engine.dialect.ischema_names}

        @event.listens_for(engine, "connect")
        def configure_odbc_connection(dbapi_connection, record):
            dbapi_connection.timeout = self.config.query_timeout_seconds or self.timeout_seconds
            # pyodbc supplies the native bytes (or None) to the converter.
            dbapi_connection.add_output_converter(_SQL_SS_UDT, lambda value: value)

        return engine

    @property
    def supports_query_timeout_override(self):
        return True

    @contextmanager
    def _query_timeout_scope(self, conn, seconds):
        physical = conn.connection.driver_connection
        previous = physical.timeout
        physical.timeout = seconds
        try:
            yield
        finally:
            if not conn.invalidated:
                physical.timeout = previous

    def _execute_dml(self, sql, catalog_name="", database_name="", schema_name=""):
        try:
            with self._conn(catalog_name=catalog_name, database_name=database_name, schema_name=schema_name) as conn:
                result = conn.exec_driver_sql(sql, execution_options={"no_parameters": True})
                # ODBC must consume OUTPUT INSERTED/DELETED before committing.
                if result.returns_rows:
                    rows = [dict(row) for row in result.mappings()]
                    response = ExecuteSQLResult(
                        success=True, sql_query=sql, sql_return=rows, row_count=len(rows), result_format="list"
                    )
                else:
                    response = ExecuteSQLResult(
                        success=True, sql_query=sql, sql_return=str(result.rowcount), row_count=result.rowcount
                    )
                result.close()
                conn.commit()
                return response
        except Exception as error:
            cause = error if isinstance(error, DatusDbException) else self._handle_exception(error, sql)
            return ExecuteSQLResult(success=False, error=str(cause), sql_query=sql, sql_return="", row_count=0)

    execute_insert = _execute_dml
    execute_update = _execute_dml
    execute_delete = _execute_dml

    @staticmethod
    def quote_identifier(name):
        return "[" + name.replace("]", "]]") + "]"

    @staticmethod
    def _format_name(database, schema, table, quote):
        if database and table:
            return ".".join((quote(database), quote(schema) if schema else "", quote(table)))
        return ".".join(quote(part) for part in (database, schema, table) if part)

    def full_name(self, catalog_name="", database_name="", schema_name="", table_name=""):
        return self._format_name(database_name, schema_name, table_name, self.quote_identifier)

    def identifier(self, catalog_name="", database_name="", schema_name="", table_name=""):
        def quote(name):
            if re.fullmatch(r"[^\W\d][\w@$#]*", name) and name.lower() not in MSIdentifierPreparer.reserved_words:
                return name
            return self.quote_identifier(name)

        return self._format_name(database_name, schema_name, table_name, quote)

    def do_switch_context(self, conn, catalog_name="", database_name="", schema_name=""):
        if database_name:
            conn.exec_driver_sql("USE " + self.quote_identifier(database_name)).close()

    def get_databases(self, catalog_name="", include_sys=False):
        sql = "SELECT name FROM sys.databases WHERE state = 0 AND HAS_DBACCESS(name) = 1"
        if not include_sys:
            sql += " AND database_id > 4"
        with self._conn() as conn:
            return list(conn.exec_driver_sql(sql + " ORDER BY name").scalars())

    def get_schemas(self, catalog_name="", database_name="", include_sys=False):
        sql = "SELECT name FROM sys.schemas"
        if not include_sys:
            sql += " WHERE name NOT IN ('sys','INFORMATION_SCHEMA','guest') AND schema_id NOT BETWEEN 16384 AND 16393"
        with self._conn(database_name=database_name) as conn:
            return list(conn.exec_driver_sql(sql + " ORDER BY name").scalars())

    def _objects(self, kind, database, schema, tables=None, *, view_ddl=False):
        db = database or self.database_name
        definition = "OBJECT_DEFINITION(o.object_id)" if view_ddl else "NULL"
        query = f"""SELECT s.name, o.name, {definition}
                   FROM sys.objects AS o JOIN sys.schemas AS s ON s.schema_id = o.schema_id
                   WHERE o.type = ? AND o.is_ms_shipped = 0"""
        params = [kind]
        if schema:
            query += " AND s.name = ?"
            params.append(schema)
        if tables:
            # Metadata tools may pass raw components, or a name returned by
            # an unscoped listing. Keep the schema and database in the filter.
            clauses = []
            for table in tables:
                # A separately supplied schema makes an unquoted name a single
                # catalog component, even when it contains a literal period.
                if schema and not table.startswith(("[", '"')):
                    clauses.append("o.name = ?")
                    params.append(table)
                    continue
                try:
                    parts = parse_identifier(table)
                except ValueError:
                    parts = {}
                if not parts or table == parts["table_name"]:
                    clauses.append("o.name = ?")
                    params.append(table)
                    continue
                cond = ["o.name = ?"]
                args = [parts["table_name"]]
                owner = parts["schema_name"]
                if owner:
                    cond.append("s.name = ?")
                    args.append(owner)
                elif parts["database_name"]:
                    # Let the server resolve an omitted schema for this login.
                    cond.append("o.object_id = OBJECT_ID(QUOTENAME(DB_NAME()) + '..' + QUOTENAME(?))")
                    args.append(parts["table_name"])
                if parts["database_name"]:
                    cond.append("DB_NAME() = ?")
                    args.append(parts["database_name"])
                match = " AND ".join(cond)
                if schema:
                    # Fully scoped listings return catalog names verbatim. A name
                    # like "[orders]" can itself exist alongside "orders".
                    match = f"""o.name = ? OR ({match} AND NOT EXISTS (
                        SELECT 1 FROM sys.objects AS raw
                        WHERE raw.schema_id = o.schema_id AND raw.type = o.type
                          AND raw.is_ms_shipped = 0 AND raw.name = ?))"""
                    args = [table, *args, table]
                clauses.append("(" + match + ")")
                params.extend(args)
            query += " AND (" + " OR ".join(clauses) + ")"
        with self._conn(database_name=db) as conn:
            return [(db, *row) for row in conn.exec_driver_sql(query + " ORDER BY s.name, o.name", tuple(params))]

    def _names(self, kind, database, schema):
        names = []
        for db, sc, name, _ in self._objects(kind, database, schema):
            if database and schema:
                names.append(name)
                continue
            # Qualified listings must be reversible when components contain a
            # literal dot or punctuation. Plain components need no SQL quoting.
            parts = (sc, name) if database else (db, sc, name)
            names.append(
                ".".join(part if re.fullmatch(r"[\w@$#]+", part) else self.quote_identifier(part) for part in parts)
            )
        return names

    def get_tables(self, catalog_name="", database_name="", schema_name=""):
        return self._names("U", database_name, schema_name)

    def get_views(self, catalog_name="", database_name="", schema_name=""):
        return self._names("V", database_name, schema_name)

    def get_materialized_views(self, catalog_name="", database_name="", schema_name=""):
        return []

    def _record(self, db, schema, name, kind):
        return dict(
            catalog_name="",
            database_name=db,
            schema_name=schema,
            table_name=name,
            table_type=kind,
            identifier=self.identifier(database_name=db, schema_name=schema, table_name=name),
        )

    def get_sql_generation_context(self, database_name=""):
        return {"namespace_hint": f"Use {self.quote_identifier(self.schema_name)} to qualify this datasource's tables."}

    def get_tables_with_ddl(self, catalog_name="", database_name="", schema_name="", tables=None):
        rows = []
        objects = self._objects("U", database_name, schema_name, tables)
        with self._conn(database_name=database_name) as conn:
            for db, sc, name, _ in objects:
                table = Table(name, MetaData(), schema=quoted_name(sc, True), autoload_with=conn)
                rows.append(
                    dict(
                        self._record(db, sc, name, "table"),
                        definition=str(CreateTable(table).compile(dialect=conn.dialect)).strip(),
                    )
                )
        return rows

    def get_views_with_ddl(self, catalog_name="", database_name="", schema_name=""):
        return [
            dict(self._record(db, sc, name, "view"), definition=definition or "")
            for db, sc, name, definition in self._objects("V", database_name, schema_name, view_ddl=True)
        ]

    def get_schema(self, catalog_name="", database_name="", schema_name="", table_name=""):
        with self._conn(database_name=database_name) as conn:
            inspector = inspect(conn)
            schema = quoted_name(schema_name or self.schema_name, True)
            keys = inspector.get_pk_constraint(table_name, schema=schema).get("constrained_columns") or []
            return [
                dict(
                    cid=i,
                    name=col["name"],
                    type=str(col["type"]),
                    comment=col.get("comment"),
                    nullable=col["nullable"],
                    pk=col["name"] in keys,
                    default_value=col.get("default"),
                )
                for i, col in enumerate(inspector.get_columns(table_name, schema=schema))
            ]

    def get_sample_rows(
        self, tables=None, top_n=5, catalog_name="", database_name="", schema_name="", table_type="table"
    ):
        if type(top_n) is not int or top_n < 0:
            raise ValueError("top_n must be a non-negative integer")
        samples = []
        for kind, label in (("U", "table"), ("V", "view")):
            if table_type not in (label, "full"):
                continue
            for db, schema, name, _ in self._objects(kind, database_name, schema_name, tables):
                target = self.full_name(database_name=db, schema_name=schema, table_name=name)
                with self._conn(database_name=db) as conn:
                    result = conn.exec_driver_sql(f"SELECT TOP ({top_n}) * FROM {target}")
                    frame = pd.DataFrame.from_records(
                        result.fetchall(), columns=list(result.keys()), coerce_float=False
                    )
                if not frame.empty:
                    samples.append(dict(self._record(db, schema, name, label), sample_rows=frame.to_csv(index=False)))
        return samples
