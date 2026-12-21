# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.
# See http://www.apache.org/licenses/LICENSE-2.0 for details.

from collections import OrderedDict
from contextlib import closing, contextmanager, nullcontext
from typing import Any, Dict, List, Optional, Set, Tuple, Union, override
from urllib.parse import quote_plus

from pydantic import BaseModel, Field
from sqlalchemy import event, text
from sqlalchemy.engine import URL, Connection, Engine, make_url
from sqlalchemy.pool import NullPool
from sqlglot.dialects.postgres import Postgres
from sqlglot.tokens import TokenType

from datus_db_core import (
    TABLE_TYPE,
    DatusDbException,
    DbImpersonation,
    ErrorCode,
    MigrationTargetMixin,
    get_logger,
    list_to_in_str,
    validate_impersonation_sql,
    validate_impersonation_target,
)
from datus_db_core.impersonation import get_active_impersonation
from datus_sqlalchemy import SQLAlchemyConnector
from datus_sqlalchemy.auth import configure_database_connection

from .config import PostgreSQLConfig

logger = get_logger(__name__)
_LOCAL_TIMEOUT = object()


class TableMetadataNames(BaseModel):
    """Metadata configuration for different PostgreSQL object types."""

    info_table: str = Field(..., description="INFORMATION_SCHEMA table name or pg_catalog view")
    table_types: Optional[List[str]] = Field(default=None, description="TABLE_TYPE values in INFORMATION_SCHEMA")


# Metadata configuration for PostgreSQL objects
METADATA_DICT: Dict[TABLE_TYPE, TableMetadataNames] = {
    "table": TableMetadataNames(
        info_table="tables",
        table_types=["BASE TABLE"],
    ),
    "view": TableMetadataNames(
        info_table="views",
    ),
    "mv": TableMetadataNames(
        info_table="pg_matviews",
    ),
}


def _get_metadata_config(table_type: TABLE_TYPE) -> TableMetadataNames:
    """Get metadata configuration for given table type."""
    if table_type not in METADATA_DICT:
        raise DatusDbException(ErrorCode.COMMON_FIELD_INVALID, f"Invalid table type '{table_type}'")
    return METADATA_DICT[table_type]


class PostgreSQLConnector(SQLAlchemyConnector, MigrationTargetMixin):
    """PostgreSQL database connector."""

    def __init__(self, config: Union[PostgreSQLConfig, dict]):
        """
        Initialize PostgreSQL connector.

        Args:
            config: PostgreSQLConfig object or dict with configuration
        """
        # Handle config object or dict
        if isinstance(config, dict):
            config = PostgreSQLConfig(**config)
        elif not isinstance(config, PostgreSQLConfig):
            raise TypeError(f"config must be PostgreSQLConfig or dict, got {type(config)}")

        self.host = config.host
        self.port = config.port
        self.username = config.username
        self.password = config.password
        database = config.database or "postgres"

        # URL encode username and password to handle special characters
        encoded_username = quote_plus(self.username) if self.username else ""
        encoded_password = quote_plus(self.password) if self.password else ""

        # Build connection string
        connection_string = (
            f"postgresql+psycopg2://{encoded_username}:{encoded_password}@{self.host}:{self.port}/"
            f"{database}?sslmode={config.sslmode}"
        )

        super().__init__(
            connection_string,
            dialect="postgresql",
            timeout_seconds=config.timeout_seconds,
        )
        # Set after super().__init__() so BaseSqlConnector doesn't overwrite
        # with a plain ConnectionConfig (which lacks sslmode, etc.)
        self.config = config
        self._default_database = database
        self._default_schema = config.schema_name or "public"
        self._engines: OrderedDict = OrderedDict()  # LRU cache: database_name -> engine
        self._max_engines = 8
        connect_args = {
            key: getattr(config, key)
            for key in ("sslrootcert", "sslcert", "sslkey")
            if getattr(config, key) is not None
        }
        configure_database_connection(self, config, connect_args, dialect="postgresql")

    @property
    def supports_impersonation(self) -> bool:
        # Greenplum currently inherits the PostgreSQL dialect name.
        return type(self) is PostgreSQLConnector and self.dialect == "postgresql"

    @property
    def supports_streaming_read(self) -> bool:
        if get_active_impersonation() is not None:
            self._require_impersonation_support()
            return True
        return super().supports_streaming_read

    @property
    def supports_query_timeout_override(self) -> bool:
        return self.dialect in {"postgresql", "greenplum"} and not self.config.aurora

    def _query_timeout_scope(self, conn: Connection, seconds: int):
        # The SELECT shares this transaction. Checkout cleanup rolls it back,
        # releasing the local setting without a second server-variable change.
        sql = f"SET LOCAL statement_timeout = {seconds * 1000}"
        if get_active_impersonation() is not None:
            conn.exec_driver_sql(sql, execution_options={"datus_local_timeout": _LOCAL_TIMEOUT}).close()
        else:
            conn.exec_driver_sql(sql).close()
        return nullcontext()

    def _create_engine(self, connection_string: str | URL, *, scoped_role: bool = False, **options: Any) -> Engine:
        from .timeouts import configure_timeouts

        engine = super()._create_engine(connection_string, **options)
        configure_timeouts(
            engine,
            self.config.read_timeout_seconds or self.config.timeout_seconds,
            None if scoped_role else (self.config.query_timeout_seconds or self.config.timeout_seconds),
        )
        return engine

    # ==================== System Resources ====================

    @override
    def _sys_databases(self) -> Set[str]:
        """System databases to filter out."""
        return {"template0", "template1"}

    @override
    def _sys_schemas(self) -> Set[str]:
        """System schemas to filter out."""
        return {
            "pg_catalog",
            "information_schema",
            "pg_toast",
            "pg_temp_1",
            "pg_toast_temp_1",
        }

    # ==================== Utility Methods ====================

    # quote_identifier: uses BaseSqlConnector default (ANSI double quotes)

    def _build_connection_string(self, database_name: str) -> str:
        """Build a PostgreSQL connection string for a given database."""
        encoded_username = quote_plus(self.username) if self.username else ""
        encoded_password = quote_plus(self.password) if self.password else ""
        return (
            f"postgresql+psycopg2://{encoded_username}:{encoded_password}"
            f"@{self.host}:{self.port}/{database_name}?sslmode={self.config.sslmode}"
        )

    # ==================== Metadata Retrieval ====================

    def _get_metadata(
        self,
        table_type: TABLE_TYPE = "table",
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        tables: Optional[List[str]] = None,
    ) -> List[Dict[str, str]]:
        """
        Get metadata for tables/views from INFORMATION_SCHEMA or pg_catalog.

        Args:
            table_type: Type of object (table, view, mv)
            catalog_name: Catalog name (unused in PostgreSQL)
            database_name: Database in which to inspect the objects
            schema_name: Schema name to query

        Returns:
            List of metadata dictionaries
        """
        self.connect()
        database_name = database_name or self.database_name
        schema_name = schema_name or self.schema_name

        # Get metadata configuration
        metadata_config = _get_metadata_config(table_type)

        safe_schema = schema_name.replace("'", "''") if schema_name else ""
        sys_schemas = list(self._sys_schemas())

        if table_type == "mv":
            # pg_matviews is scoped to the current database connection.
            # Use a temporary connection if a different database is requested (thread-safe).
            base_query = "SELECT schemaname as table_schema, matviewname as table_name FROM pg_matviews"

            def _build_mv(case_insensitive: bool) -> str:
                if schema_name:
                    cmp = (
                        f"lower(schemaname) = lower('{safe_schema}')"
                        if case_insensitive
                        else f"schemaname = '{safe_schema}'"
                    )
                else:
                    cmp = list_to_in_str("schemaname not in", sys_schemas)
                return f"{base_query} WHERE {cmp} {list_to_in_str('AND matviewname IN', tables)}"

            query_result = self._execute_pandas(_build_mv(False), database_name=database_name)
            if (
                len(query_result) == 0
                and schema_name
                and (not tables or not self._metadata_schema_exists(database_name, schema_name))
            ):
                query_result = self._execute_pandas(_build_mv(True), database_name=database_name)
                self._raise_if_ambiguous_schema(query_result, schema_name)
        else:
            # Tables and views use information_schema (supports table_catalog filter)
            safe_db = database_name.replace("'", "''") if database_name else ""
            type_filter = (
                list_to_in_str("and table_type in", metadata_config.table_types) if table_type == "table" else ""
            )
            base_query = f"SELECT table_schema, table_name FROM information_schema.{metadata_config.info_table}"

            def _build_tv(case_insensitive: bool) -> str:
                if schema_name:
                    cmp = (
                        f"lower(table_schema) = lower('{safe_schema}')"
                        if case_insensitive
                        else f"table_schema = '{safe_schema}'"
                    )
                else:
                    cmp = list_to_in_str("table_schema not in", sys_schemas)
                return (
                    f"{base_query} WHERE table_catalog = '{safe_db}' AND {cmp} {type_filter} "
                    f"{list_to_in_str('AND table_name IN', tables)}"
                )

            query_result = self._execute_pandas(_build_tv(False), database_name=database_name)
            if (
                len(query_result) == 0
                and schema_name
                and (not tables or not self._metadata_schema_exists(database_name, schema_name))
            ):
                query_result = self._execute_pandas(_build_tv(True), database_name=database_name)
                self._raise_if_ambiguous_schema(query_result, schema_name)

        # Format results
        result = []
        for i in range(len(query_result)):
            schema = query_result["table_schema"][i]
            tb_name = query_result["table_name"][i]
            result.append(
                {
                    "identifier": self.identifier(
                        database_name=database_name,
                        schema_name=schema,
                        table_name=tb_name,
                    ),
                    "catalog_name": "",
                    "database_name": database_name,
                    "schema_name": schema,
                    "table_name": tb_name,
                    "table_type": table_type,
                }
            )
        return result

    def _metadata_schema_exists(self, database_name: str, schema_name: str) -> bool:
        """A missing selected table must not redirect a read to a case-variant schema."""
        safe_schema = schema_name.replace("'", "''")
        rows = self._execute_pandas(
            f"SELECT nspname FROM pg_namespace WHERE nspname = '{safe_schema}'",
            database_name=database_name,
        )
        return not rows.empty

    def _get_ddl(
        self,
        schema_name: str,
        table_name: str,
        object_type: str = "TABLE",
        database_name: str = "",
    ) -> str:
        """
        Reconstruct table DDL from column and declared constraint metadata, or return view DDL.

        Args:
            schema_name: Schema name
            table_name: Table name
            object_type: Object type (TABLE, VIEW, MATERIALIZED VIEW)
            database_name: Database in which to inspect the object

        Returns:
            DDL statement as string
        """
        database_name = database_name or self.database_name
        full_name = self.full_name(
            database_name=database_name,
            schema_name=schema_name,
            table_name=table_name,
        )

        safe_schema = schema_name.replace("'", "''") if schema_name else ""
        safe_table = table_name.replace("'", "''") if table_name else ""

        if object_type == "VIEW":
            # Get view definition
            sql = f"""
                SELECT pg_get_viewdef('{safe_schema}.{safe_table}'::regclass, true) as definition
            """
            result = self._execute_pandas(sql, database_name=database_name)
            if not result.empty and result["definition"][0]:
                return f"CREATE VIEW {full_name} AS\n{result['definition'][0]}"
            return f"-- DDL not available for {full_name}"

        elif object_type == "MATERIALIZED VIEW":
            # Get materialized view definition
            sql = f"""
                SELECT definition
                FROM pg_matviews
                WHERE schemaname = '{safe_schema}' AND matviewname = '{safe_table}'
            """
            result = self._execute_pandas(sql, database_name=database_name)
            if not result.empty and result["definition"][0]:
                return f"CREATE MATERIALIZED VIEW {full_name} AS\n{result['definition'][0]}"
            return f"-- DDL not available for {full_name}"

        else:
            # For tables, reconstruct DDL from column info
            columns = self.get_schema(
                database_name=database_name,
                schema_name=schema_name,
                table_name=table_name,
            )
            if not columns:
                return f"-- DDL not available for {full_name}"

            col_defs = []
            for col in columns:
                col_def = f"    {self.quote_identifier(col['name'])} {col['type']}"
                if not col.get("nullable", True):
                    col_def += " NOT NULL"
                if col.get("default_value"):
                    col_def += f" DEFAULT {col['default_value']}"
                col_defs.append(col_def)

            # Column-level pk flags cannot recover the declared composite-key order.
            # Let PostgreSQL render constraints, including their names, options, and foreign keys.
            # Deparse references independently of the configured schema's search_path.
            with self._conn(database_name=database_name, schema_name="pg_catalog") as conn:
                constraints = conn.execute(
                    text("""
                        SELECT c.conname,
                               c.convalidated,
                               pg_catalog.pg_get_constraintdef(c.oid) AS definition,
                               (c.contype = 'f' AND EXISTS (
                                   SELECT 1
                                   FROM pg_catalog.pg_index i
                                   WHERE i.indexrelid = c.conindid
                                     AND NOT EXISTS (
                                         SELECT 1
                                         FROM pg_catalog.pg_constraint uq
                                         WHERE uq.conindid = i.indexrelid AND uq.contype IN ('p', 'u', 'x')
                                     )
                               )) AS depends_on_standalone_index
                        FROM pg_catalog.pg_constraint c
                        JOIN pg_catalog.pg_class t ON t.oid = c.conrelid
                        JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
                        WHERE n.nspname = :schema_name AND t.relname = :table_name
                          AND c.contype IN ('p', 'u', 'f')
                        ORDER BY CASE c.contype
                            WHEN 'p' THEN 1
                            WHEN 'u' THEN 2
                            WHEN 'f' THEN 3
                            ELSE 4
                        END, c.conname
                    """),
                    {"schema_name": schema_name, "table_name": table_name},
                ).fetchall()

            table_constraints = []
            deferred_alter_statements = []
            for row in constraints:
                name, is_validated, definition, depends_on_standalone_index = row
                is_unvalidated = not is_validated
                if is_unvalidated and "NOT VALID" not in definition:
                    definition = f"{definition} NOT VALID"

                # PostgreSQL forbids NOT VALID inside CREATE TABLE definitions.
                # In addition, foreign keys that depend on a standalone unique index
                # cannot be created inside CREATE TABLE because the index does not yet exist.
                # Emit both as standalone ALTER TABLE statements.
                if is_unvalidated or depends_on_standalone_index:
                    deferred_alter_statements.append(
                        f"ALTER TABLE {full_name} ADD CONSTRAINT {self.quote_identifier(name)} {definition};"
                    )
                else:
                    table_constraints.append(f"    CONSTRAINT {self.quote_identifier(name)} {definition}")

            col_defs.extend(table_constraints)

            ddl = f"CREATE TABLE {full_name} (\n"
            ddl += ",\n".join(col_defs)
            ddl += "\n);"
            if deferred_alter_statements:
                ddl += "\n" + "\n".join(deferred_alter_statements)
            return ddl

    @staticmethod
    def _partition_table_ddl(ddl: str) -> Tuple[str, List[str]]:
        """Split reconstructed table DDL into the CREATE TABLE statement and trailing ALTER statements."""
        # Token positions retain the original SQL, including quoted text and comments.
        tokens = Postgres().tokenize(ddl)
        for i in range(1, len(tokens) - 1):
            if (
                tokens[i - 1].token_type == TokenType.SEMICOLON
                and tokens[i].token_type == TokenType.ALTER
                and tokens[i + 1].token_type == TokenType.TABLE
            ):
                boundary = tokens[i - 1].end + 1
                return ddl[:boundary], ddl[boundary:].strip().split("\n")
        return ddl, []

    def _get_unique_index_definitions(self, schema_name: str, table_name: str, database_name: str = "") -> List[str]:
        """Read standalone usable unique indexes, retaining predicates and expressions."""
        with self._conn(database_name=database_name or self.database_name) as conn:
            rows = conn.execute(
                text("""
                    SELECT pg_catalog.pg_get_indexdef(i.indexrelid) AS definition
                    FROM pg_catalog.pg_index i
                    JOIN pg_catalog.pg_class t ON t.oid = i.indrelid
                    JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
                    WHERE n.nspname = :schema_name AND t.relname = :table_name
                      AND i.indisunique AND i.indisvalid AND i.indisready
                      AND NOT EXISTS (
                          SELECT 1 FROM pg_catalog.pg_constraint c
                          WHERE c.conindid = i.indexrelid AND c.contype IN ('p', 'u', 'x')
                      )
                    ORDER BY i.indexrelid
                """),
                {"schema_name": schema_name, "table_name": table_name},
            ).fetchall()
        return [row[0].rstrip().rstrip(";") + ";" for row in rows]

    def _get_objects_with_ddl(
        self,
        table_type: TABLE_TYPE = "table",
        tables: Optional[List[str]] = None,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
    ) -> List[Dict[str, str]]:
        """
        Get metadata with DDL statements.

        Args:
            table_type: Type of object
            tables: Optional list of specific tables to retrieve
            catalog_name: Catalog name (unused)
            database_name: Database name
            schema_name: Schema name

        Returns:
            List of metadata dictionaries with DDL
        """
        result = []
        filter_tables = self._reset_filter_tables(tables, catalog_name, database_name, schema_name)

        object_type_map = {
            "table": "TABLE",
            "view": "VIEW",
            "mv": "MATERIALIZED VIEW",
        }
        object_type = object_type_map.get(table_type, "TABLE")

        for meta in self._get_metadata(table_type, catalog_name, database_name, schema_name, tables=tables):
            metadata_database = meta["database_name"]
            full_name = self.full_name(
                database_name=metadata_database,
                schema_name=meta["schema_name"],
                table_name=meta["table_name"],
            )

            # Skip if not in filter list
            if filter_tables and full_name not in filter_tables:
                continue

            # Get DDL
            try:
                # Keep the legacy three-argument _get_ddl dispatch compatible
                # with independently released PostgreSQL subclasses. The
                # ContextVar is task-local and makes the target database visible
                # to both the base implementation and subclass metadata queries.
                token = self._database_var.set(metadata_database)
                try:
                    ddl = self._get_ddl(
                        meta["schema_name"],
                        meta["table_name"],
                        object_type,
                    )
                    # Append indexes after subclass table clauses (e.g. distribution)
                    # and before any deferred ALTER TABLE statements so indexes exist
                    # before foreign keys referencing standalone unique indexes are added.
                    if object_type == "TABLE" and not ddl.startswith("-- DDL not available"):
                        try:
                            indexes = self._get_unique_index_definitions(meta["schema_name"], meta["table_name"])
                        except Exception as exc:
                            logger.warning(
                                f"Could not read unique indexes for {full_name}; preserving table DDL: {exc}"
                            )
                            ddl += "\n-- Additional unique index metadata is unavailable."
                        else:
                            new_indexes = [idx for idx in indexes if idx.rstrip(";") not in ddl]
                            if new_indexes:
                                create_part, alter_lines = self._partition_table_ddl(ddl)
                                ddl_parts = [create_part] + new_indexes
                                if alter_lines:
                                    ddl_parts.append("\n".join(alter_lines))
                                ddl = "\n".join(ddl_parts)
                finally:
                    self._database_var.reset(token)
            except Exception as e:
                logger.warning(f"Could not get DDL for {full_name}: {e}")
                ddl = f"-- DDL not available for {meta['table_name']}"

            meta["definition"] = ddl
            result.append(meta)

        return result

    @override
    @staticmethod
    def _qualify_name(meta, arg_db, arg_schema):
        """Prefix the table with the db/schema levels the caller left blank.

        Yields ``[db.][schema.]table`` so an unscoped listing stays addressable; a level is
        prepended only when the caller passed it empty and the row carries that coordinate.
        """
        parts = []
        if not arg_db and meta.get("database_name"):
            parts.append(meta["database_name"])
        if not arg_schema and meta.get("schema_name"):
            parts.append(meta["schema_name"])
        parts.append(meta["table_name"])
        return ".".join(parts)

    def get_tables(self, catalog_name: str = "", database_name: str = "", schema_name: str = "") -> List[str]:
        """Get list of table names."""
        return [
            self._qualify_name(meta, database_name, schema_name)
            for meta in self._get_metadata("table", catalog_name, database_name, schema_name)
        ]

    @override
    def get_views(self, catalog_name: str = "", database_name: str = "", schema_name: str = "") -> List[str]:
        """Get list of view names."""
        return [
            self._qualify_name(meta, database_name, schema_name)
            for meta in self._get_metadata("view", catalog_name, database_name, schema_name)
        ]

    @override
    def get_materialized_views(
        self, catalog_name: str = "", database_name: str = "", schema_name: str = ""
    ) -> List[str]:
        """Get list of materialized view names."""
        return [
            self._qualify_name(meta, database_name, schema_name)
            for meta in self._get_metadata("mv", catalog_name, database_name, schema_name)
        ]

    @override
    def get_tables_with_ddl(
        self,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        tables: Optional[List[str]] = None,
    ) -> List[Dict[str, str]]:
        """Get tables with DDL statements."""
        return self._get_objects_with_ddl("table", tables, catalog_name, database_name, schema_name)

    @override
    def get_views_with_ddl(
        self, catalog_name: str = "", database_name: str = "", schema_name: str = ""
    ) -> List[Dict[str, str]]:
        """Get views with DDL statements."""
        return self._get_objects_with_ddl("view", None, catalog_name, database_name, schema_name)

    @override
    def get_schema(
        self,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        table_name: str = "",
    ) -> List[Dict[str, Any]]:
        """
        Get visible columns from INFORMATION_SCHEMA with their declared PostgreSQL types.

        Args:
            catalog_name: Catalog name (unused)
            database_name: Database name
            schema_name: Schema name
            table_name: Table name

        Returns:
            List of column information dictionaries
        """
        if not table_name:
            return []

        database_name = database_name or self.database_name
        schema_name = schema_name or self.schema_name

        safe_db = database_name.replace("'", "''") if database_name else ""
        safe_schema = schema_name.replace("'", "''") if schema_name else ""
        safe_table = table_name.replace("'", "''") if table_name else ""

        def _build_sql(case_insensitive: bool) -> str:
            if case_insensitive:
                schema_cmp = f"lower(c.table_schema) = lower('{safe_schema}')"
                table_cmp = f"lower(c.table_name) = lower('{safe_table}')"
                pk_schema_cmp = f"lower(tc.table_schema) = lower('{safe_schema}')"
                pk_table_cmp = f"lower(tc.table_name) = lower('{safe_table}')"
            else:
                schema_cmp = f"c.table_schema = '{safe_schema}'"
                table_cmp = f"c.table_name = '{safe_table}'"
                pk_schema_cmp = f"tc.table_schema = '{safe_schema}'"
                pk_table_cmp = f"tc.table_name = '{safe_table}'"
            return f"""
                SELECT
                    c.table_schema as table_schema,
                    c.table_name as table_name,
                    c.column_name as field,
                    pg_catalog.format_type(a.atttypid, a.atttypmod) as type,
                    c.is_nullable as nullable,
                    c.column_default as default_value,
                    CASE WHEN pk.column_name IS NOT NULL THEN true ELSE false END as is_pk,
                    pgd.description as comment
                FROM information_schema.columns c
                JOIN pg_catalog.pg_namespace n ON n.nspname = c.table_schema
                JOIN pg_catalog.pg_class t ON t.relnamespace = n.oid AND t.relname = c.table_name
                JOIN pg_catalog.pg_attribute a
                    ON a.attrelid = t.oid AND a.attnum = c.ordinal_position
                LEFT JOIN (
                    SELECT kcu.table_schema, kcu.table_name, kcu.column_name
                    FROM information_schema.table_constraints tc
                    JOIN information_schema.key_column_usage kcu
                        ON tc.constraint_name = kcu.constraint_name
                        AND tc.table_schema = kcu.table_schema
                    WHERE tc.constraint_type = 'PRIMARY KEY'
                        AND {pk_schema_cmp}
                        AND {pk_table_cmp}
                ) pk ON pk.table_schema = c.table_schema
                    AND pk.table_name = c.table_name
                    AND pk.column_name = c.column_name
                LEFT JOIN pg_catalog.pg_description pgd
                    ON pgd.objoid = t.oid AND pgd.objsubid = a.attnum
                    AND pgd.classoid = 'pg_catalog.pg_class'::regclass
                WHERE c.table_catalog = '{safe_db}'
                  AND {schema_cmp}
                  AND {table_cmp}
                ORDER BY c.table_schema, c.table_name, c.ordinal_position
            """

        # Keep user-defined type (and default expression) references schema-qualified.
        query_result = self._execute_pandas(_build_sql(False), database_name=database_name, schema_name="pg_catalog")
        if len(query_result) == 0:
            query_result = self._execute_pandas(_build_sql(True), database_name=database_name, schema_name="pg_catalog")
            self._raise_if_ambiguous_table(query_result, schema_name, table_name)

        result = []
        for i in range(len(query_result)):
            result.append(
                {
                    "cid": i,
                    "name": query_result["field"][i],
                    "type": query_result["type"][i],
                    "nullable": query_result["nullable"][i] == "YES",
                    "default_value": query_result["default_value"][i],
                    "pk": bool(query_result["is_pk"][i]),
                    "comment": query_result["comment"][i] if query_result["comment"][i] else None,
                }
            )
        return result

    # ==================== Case-insensitive Fallback Helpers ====================

    @staticmethod
    def _raise_if_ambiguous_schema(query_result, schema_name: str) -> None:
        """Raise if a case-insensitive schema fallback matches more than one stored schema name.

        Why: PostgreSQL stores identifiers in their literal case in information_schema. When a
        case-insensitive fallback finds e.g. both ``Foo`` and ``foo`` schemas, returning their
        union would silently mix unrelated objects.
        """
        if len(query_result) == 0:
            return
        distinct = set(query_result["table_schema"].unique())
        if len(distinct) > 1:
            raise DatusDbException(
                ErrorCode.COMMON_FIELD_INVALID,
                f"Ambiguous schema_name '{schema_name}': case-insensitive match resolves to "
                f"multiple stored schemas {sorted(distinct)}. Pass the exact (case-sensitive) name.",
            )

    @staticmethod
    def _raise_if_ambiguous_table(query_result, schema_name: str, table_name: str) -> None:
        """Raise if a case-insensitive table fallback matches more than one stored (schema,table)."""
        if len(query_result) == 0:
            return
        distinct = set(zip(query_result["table_schema"], query_result["table_name"]))
        if len(distinct) > 1:
            raise DatusDbException(
                ErrorCode.COMMON_FIELD_INVALID,
                f"Ambiguous table '{schema_name}.{table_name}': case-insensitive match resolves to "
                f"multiple stored tables {sorted(distinct)}. Pass the exact (case-sensitive) name.",
            )

    # ==================== Database/Schema Management ====================

    @override
    def get_databases(self, catalog_name: str = "", include_sys: bool = False) -> List[str]:
        """Get list of databases."""
        sql = "SELECT datname FROM pg_database WHERE datistemplate = false"
        result = self._execute_pandas(sql)
        databases = result["datname"].tolist()

        if not include_sys:
            sys_dbs = self._sys_databases()
            databases = [db for db in databases if db not in sys_dbs]

        return databases

    @override
    def get_schemas(self, catalog_name: str = "", database_name: str = "", include_sys: bool = False) -> List[str]:
        """Get list of schemas in the current database."""
        database_name = database_name or self.database_name
        safe_db = database_name.replace("'", "''") if database_name else ""
        sql = f"SELECT schema_name FROM information_schema.schemata WHERE catalog_name = '{safe_db}'"
        result = self._execute_pandas(sql, database_name=database_name)
        schemas = result["schema_name"].tolist()

        if not include_sys:
            sys_schemas = self._sys_schemas()
            schemas = [s for s in schemas if s not in sys_schemas]

        return schemas

    @override
    def _sqlalchemy_schema(
        self, catalog_name: str = "", database_name: str = "", schema_name: str = ""
    ) -> Optional[str]:
        """Get schema name for SQLAlchemy Inspector."""
        return schema_name or self.schema_name

    def _get_engine(self, database_name: str = ""):
        """Get or create engine for the given database. Thread-safe.

        PostgreSQL requires different connection strings per database,
        so each database gets its own engine with connection pool.
        Uses LRU eviction (max 8 engines) to avoid holding too many connections.
        """
        if get_active_impersonation() is not None:
            raise DatusDbException(ErrorCode.DB_EXECUTION_ERROR, message="Impersonation cannot use the shared engine")
        db = database_name or self.database_name
        self._prepare_connection()
        with self._engine_lock:
            if db in self._engines:
                self._engines.move_to_end(db)
                return self._engines[db]
            conn_str = self._build_connection_string(db)
            engine = self._create_engine(
                conn_str,
                pool_size=5,
                max_overflow=10,
                pool_timeout=self.timeout_seconds,
                pool_recycle=3600,
                pool_pre_ping=True,
            )
            self._engines[db] = engine
            while len(self._engines) > self._max_engines:
                _, evicted = self._engines.popitem(last=False)
                try:
                    evicted.dispose()
                except Exception as e:
                    logger.warning(f"Error disposing evicted engine: {e}")
            return engine

    @contextmanager
    def impersonated_session(self, impersonation: DbImpersonation):
        """Scope the role to this request; each checkout owns its read-only transaction."""
        with self.impersonation_scope(impersonation):
            yield

    @contextmanager
    def _role_conn(self, identity: DbImpersonation, database: str, schema: str):
        self._require_impersonation_support()
        role = validate_impersonation_target(self.dialect, identity)
        url = make_url(self.connection_string).set(database=database)
        engine = self._create_engine(url, scoped_role=True, poolclass=NullPool, pool_reset_on_return=None)
        try:
            with engine.connect() as conn:
                try:
                    # SQLAlchemy 2.0 autobegins a transaction on first statement;
                    # SET TRANSACTION READ ONLY switches it to read-only without a nested BEGIN.
                    conn.exec_driver_sql("SET TRANSACTION READ ONLY").close()
                    conn.exec_driver_sql(
                        f"SET LOCAL ROLE {self.quote_identifier(role)}", execution_options={"no_parameters": True}
                    ).close()
                    with closing(conn.exec_driver_sql("SELECT CURRENT_USER, SESSION_USER")) as result:
                        current_user, session_user = result.one()
                    if current_user != role or current_user == session_user:
                        raise DatusDbException(
                            ErrorCode.DB_PERMISSION_DENIED, message="PostgreSQL role verification failed"
                        )
                    if schema:
                        conn.exec_driver_sql(
                            f"SET LOCAL search_path TO {self.quote_identifier(schema)}",
                            execution_options={"no_parameters": True},
                        ).close()
                    self._query_timeout_scope(conn, self.config.query_timeout_seconds or self.config.timeout_seconds)

                    @event.listens_for(conn, "before_cursor_execute")
                    def guard_sql(connection, cursor, sql, parameters, context, executemany):
                        if context.execution_options.get("datus_local_timeout") is not _LOCAL_TIMEOUT:
                            validate_impersonation_sql(sql, "postgresql")

                    yield conn
                finally:
                    conn.rollback()
        finally:
            engine.dispose()

    @override
    def _conn(self, catalog_name: str = "", database_name: str = "", schema_name: str = ""):
        """Checkout connection from the correct per-database engine. Thread-safe.

        Overrides base _conn() to avoid writing to shared self.engine.
        Each thread gets a connection from the engine matching its database_name.
        """
        if (identity := get_active_impersonation()) is not None:
            return self._role_conn(identity, database_name or self.database_name, schema_name or self.schema_name)

        @contextmanager
        def _pg_conn():
            effective_database = database_name or self.database_name
            effective_schema = schema_name or self.schema_name
            effective_catalog = catalog_name or self.catalog_name
            engine = self._get_engine(effective_database)
            conn = engine.connect()
            try:
                self.do_switch_context(conn, effective_catalog, effective_database, effective_schema)
                yield conn
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                conn.close()

        return _pg_conn()

    @override
    def close(self):
        """Dispose all engines (per-database pool + parent engine)."""
        with getattr(self, "_engine_lock", nullcontext()):
            engines = list(getattr(self, "_engines", {}).values())
            if hasattr(self, "_engines"):
                self._engines.clear()
        for engine in engines:
            try:
                engine.dispose()
            except Exception as e:
                logger.warning(f"Error disposing engine: {e}")
        # Dispose parent engine that may have been created via connect()/_ensure_engine()
        super().close()

    @override
    def do_switch_context(self, conn, catalog_name: str = "", database_name: str = "", schema_name: str = ""):
        """Apply schema context to a connection.

        Database switching is handled by _conn() which picks the right engine
        based on the effective database_name.
        """
        if schema_name:
            conn.execute(text(f"SET search_path TO {self.quote_identifier(schema_name)}"))
            conn.commit()

    # ==================== Sample Data ====================

    def get_sample_rows(
        self,
        tables: Optional[List[str]] = None,
        top_n: int = 5,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        table_type: TABLE_TYPE = "table",
    ) -> List[Dict[str, str]]:
        """Get sample rows from tables."""
        # Delegate to base class for unsupported table types (e.g., "full")
        if table_type == "full" or table_type not in METADATA_DICT:
            return super().get_sample_rows(
                tables=tables,
                top_n=top_n,
                catalog_name=catalog_name,
                database_name=database_name,
                schema_name=schema_name,
                table_type=table_type,
            )

        self.connect()
        schema_name = schema_name or self.schema_name
        result = []

        # If specific tables provided, query those
        if tables:
            for table_name in tables:
                full_name = self.full_name(
                    database_name=database_name,
                    schema_name=schema_name,
                    table_name=table_name,
                )
                sql = f"SELECT * FROM {full_name} LIMIT {top_n}"
                df = self._execute_pandas(sql, database_name=database_name)
                if not df.empty:
                    result.append(
                        {
                            "identifier": self.identifier(
                                database_name=database_name,
                                schema_name=schema_name,
                                table_name=table_name,
                            ),
                            "catalog_name": "",
                            "database_name": database_name or self.database_name,
                            "schema_name": schema_name,
                            "table_name": table_name,
                            "sample_rows": df.to_csv(index=False),
                        }
                    )
            return result

        # Otherwise get metadata and query all tables
        metadata = self._get_metadata(table_type, "", database_name, schema_name)
        for meta in metadata:
            metadata_database = meta["database_name"]
            full_name = self.full_name(
                database_name=metadata_database,
                schema_name=meta["schema_name"],
                table_name=meta["table_name"],
            )
            sql = f"SELECT * FROM {full_name} LIMIT {top_n}"
            df = self._execute_pandas(sql, database_name=metadata_database)
            if not df.empty:
                result.append(
                    {
                        "identifier": meta["identifier"],
                        "catalog_name": "",
                        "database_name": metadata_database,
                        "schema_name": meta["schema_name"],
                        "table_name": meta["table_name"],
                        "sample_rows": df.to_csv(index=False),
                    }
                )
        return result

    # ==================== Utility Methods ====================

    @override
    def identifier(
        self,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        table_name: str = "",
    ) -> str:
        """Generate a unique identifier for a table."""
        database_name = database_name or self.database_name
        schema_name = schema_name or self.schema_name
        if database_name and schema_name:
            return f"{database_name}.{schema_name}.{table_name}"
        if schema_name:
            return f"{schema_name}.{table_name}"
        return table_name

    @override
    def full_name(
        self,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        table_name: str = "",
    ) -> str:
        """Build fully-qualified table name."""
        database_name = database_name or self.database_name
        schema_name = schema_name or self.schema_name
        if database_name and schema_name:
            return f"{self.quote_identifier(database_name)}.{self.quote_identifier(schema_name)}.{self.quote_identifier(table_name)}"
        if schema_name:
            return f"{self.quote_identifier(schema_name)}.{self.quote_identifier(table_name)}"
        return self.quote_identifier(table_name)

    @override
    def _reset_filter_tables(
        self,
        tables: Optional[List[str]] = None,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
    ) -> List[str]:
        """Reset filter tables with full names."""
        schema_name = schema_name or self.schema_name
        return super()._reset_filter_tables(tables, "", database_name, schema_name)

    # ==================== MigrationTargetMixin ====================

    def describe_migration_capabilities(self) -> Dict[str, Any]:
        return {
            "supported": True,
            "dialect_family": "postgres-like",
            "requires": [],  # OLTP — no distribution/partition required
            "forbids": [
                "DUPLICATE KEY (StarRocks-only)",
                "DISTRIBUTED BY HASH ... BUCKETS (StarRocks-only)",
                "ENGINE = (MySQL/ClickHouse syntax)",
            ],
            "type_hints": {
                "HUGEINT": "NUMERIC(38,0) (Postgres has no HUGEINT/LARGEINT)",
                "LARGEINT": "NUMERIC(38,0)",
                "unbounded VARCHAR": "TEXT (prefer TEXT over unbounded VARCHAR)",
                "TIMESTAMP WITH TIME ZONE": "TIMESTAMPTZ",
                "JSON": "JSONB (prefer for indexing)",
                "BOOLEAN": "BOOLEAN (no TINYINT cast needed)",
            },
            "example_ddl": (
                "CREATE TABLE public.t (\n"
                "  id BIGSERIAL PRIMARY KEY,\n"
                "  name VARCHAR(255),\n"
                "  created_at TIMESTAMPTZ DEFAULT now()\n"
                ")"
            ),
        }

    def suggest_table_layout(self, columns: List[Dict[str, Any]]) -> Dict[str, Any]:
        # Postgres is OLTP — no distribution keys or bucketing required
        return {}

    def validate_ddl(self, ddl: str) -> List[str]:
        errors: List[str] = []
        upper = ddl.upper()

        if "DUPLICATE KEY" in upper:
            errors.append("DUPLICATE KEY is StarRocks-only syntax; Postgres does not support it")
        if "BUCKETS" in upper and "DISTRIBUTED BY" in upper:
            errors.append("DISTRIBUTED BY ... BUCKETS is StarRocks syntax; Postgres does not support it")
        if "ENGINE =" in upper or "ENGINE=" in upper:
            errors.append("ENGINE clause is MySQL/ClickHouse syntax; not supported in Postgres")
        if "ORDER BY" in upper and "CREATE TABLE" in upper:
            # Rough heuristic: top-level ORDER BY inside CREATE TABLE is ClickHouse's
            # MergeTree syntax. Postgres allows ORDER BY inside CTAS SELECT, so this
            # check is intentionally loose (only flags when accompanied by ENGINE).
            if "ENGINE" in upper:
                errors.append("ORDER BY inside CREATE TABLE is ClickHouse syntax; use CREATE INDEX in Postgres")

        return errors

    def map_source_type(self, source_dialect: str, source_type: str) -> Optional[str]:
        import re as _re

        base = _re.sub(r"\(.*\)", "", source_type.strip().upper()).strip()
        overrides = {
            "HUGEINT": "NUMERIC(38,0)",
            "LARGEINT": "NUMERIC(38,0)",
            "DATETIME": "TIMESTAMP",
        }
        return overrides.get(base)
