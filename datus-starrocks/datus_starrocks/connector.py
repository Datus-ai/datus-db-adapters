# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.
# See http://www.apache.org/licenses/LICENSE-2.0 for details.

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Set, Union, override

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from datus_db_core import (
    CatalogSupportMixin,
    DatusDbException,
    DbImpersonation,
    ErrorCode,
    ExecuteSQLResult,
    MaterializedViewSupportMixin,
    MigrationTargetMixin,
    get_active_impersonation,
    get_logger,
    list_to_in_str,
    parse_context_switch,
    to_sql_literal,
    validate_impersonation_target,
)
from datus_mysql import MySQLConnector

from .config import StarRocksConfig
from .impersonation import ImpersonatedConnection, ImpersonatedSession

logger = get_logger(__name__)

_INTEGER_TYPES = frozenset({"INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "INT2", "INT4", "INT8", "LARGEINT"})


class StarRocksConnector(MySQLConnector, CatalogSupportMixin, MaterializedViewSupportMixin, MigrationTargetMixin):
    """
    StarRocks database connector.

    StarRocks uses MySQL protocol but adds multi-catalog support and materialized views.
    Database-scoped table listings prefer SHOW FULL TABLES. Other metadata listings
    start with catalog-qualified information_schema (e.g. `catalog.information_schema.TABLES`).
    """

    supports_impersonation = True
    supports_strict_view_listing = True

    def __init__(self, config: Union[StarRocksConfig, dict]):
        """
        Initialize StarRocks connector.

        Args:
            config: StarRocksConfig object or dict with configuration
        """
        # Handle config object or dict
        if isinstance(config, dict):
            config = StarRocksConfig(**config)
        elif not isinstance(config, StarRocksConfig):
            raise TypeError(f"config must be StarRocksConfig or dict, got {type(config)}")

        self.starrocks_config = config
        self._impersonated_session = ContextVar[ImpersonatedSession | None](
            f"starrocks_impersonated_session_{id(self)}", default=None
        )

        # Pass MySQL config to parent connector
        from datus_mysql import MySQLConfig

        # When using a non-default catalog, don't put database in the connection
        # string — it would fail because the database doesn't exist under
        # default_catalog.  We switch catalog and USE database in connect().
        needs_catalog_switch = config.catalog and config.catalog not in ("default_catalog", "def")
        mysql_database = "" if needs_catalog_switch else (config.database or "")

        mysql_config = MySQLConfig(
            host=config.host,
            port=config.port,
            username=config.username,
            password=config.password,
            database=mysql_database,
            charset=config.charset,
            autocommit=config.autocommit,
            timeout_seconds=config.timeout_seconds,
            connect_timeout_seconds=config.connect_timeout_seconds,
            read_timeout_seconds=config.read_timeout_seconds,
            write_timeout_seconds=config.write_timeout_seconds,
            query_timeout_seconds=config.query_timeout_seconds,
        )
        super().__init__(mysql_config)
        self._deferred_database = config.database if needs_catalog_switch else ""
        self._default_catalog = self.default_catalog() if config.catalog in ("", None, "def") else config.catalog
        self._default_database = config.database or ""

        # Override dialect to StarRocks
        self.dialect = "starrocks"

    _query_timeout_variable = "query_timeout"

    def _query_timeout_sql(self, seconds: int | None = None) -> str:
        effective = self.config.query_timeout_seconds if seconds is None else seconds
        return f"SET query_timeout = {effective}"

    # ==================== Context Manager Support ====================

    def __enter__(self):
        """Context manager entry."""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit with cleanup."""
        self.close()
        return False  # Don't suppress exceptions

    # ==================== Catalog Management (CatalogSupportMixin) ====================

    @override
    def default_catalog(self) -> str:
        """StarRocks default catalog."""
        return "default_catalog"

    @override
    def get_catalogs(self) -> List[str]:
        """Get list of catalogs."""
        result = self._execute_pandas("SHOW CATALOGS")
        if result.empty:
            return []
        return result["Catalog"].tolist()

    @override
    def switch_catalog(self, catalog_name: str) -> None:
        """Switch to a different catalog.

        Clears database_name because the old database may not exist
        in the new catalog.

        Args:
            catalog_name: Name of the catalog to switch to
        """
        self.switch_context(catalog_name=catalog_name)
        self.database_name = ""

    def _resolve_catalog(self, catalog_name: str = "") -> str:
        """Resolve the effective catalog name, falling back to configured or default."""
        catalog = catalog_name or self.catalog_name
        if not catalog or catalog == "def":
            return self.default_catalog()
        return catalog

    @override
    def get_current_context(self) -> Dict[str, str]:
        """Return StarRocks SQL coordinates with the effective catalog resolved."""
        return {
            "catalog_name": self._resolve_catalog(),
            "database_name": self.database_name or "",
            "schema_name": "",
        }

    @override
    def do_switch_context(self, conn, catalog_name: str = "", database_name: str = "", schema_name: str = ""):
        """Apply catalog and/or database context to a connection."""
        if catalog_name:
            conn.execute(text(f"SET CATALOG {self.quote_identifier(catalog_name)}"))
            conn.commit()
            logger.debug(f"Switched catalog to: {catalog_name}")
        if database_name:
            conn.execute(text(f"USE {self.quote_identifier(database_name)}"))
            conn.commit()
            logger.debug(f"Switched database to: {database_name}")

    @contextmanager
    def impersonated_session(self, impersonation: DbImpersonation):
        """Keep metadata and query operations on one exclusive, request-local socket."""
        user, host = validate_impersonation_target(self.dialect, impersonation)
        if self._impersonated_session.get() is not None:
            raise DatusDbException(
                ErrorCode.DB_EXECUTION_ERROR, message="A StarRocks impersonated session is already active"
            )

        config = self.starrocks_config
        raw = ImpersonatedConnection(
            user,
            host,
            host=config.host,
            port=config.port,
            user=config.username,
            password=config.password,
            charset=config.charset,
            autocommit=config.autocommit,
            **{
                name: getattr(config, f"{name}_seconds") or config.timeout_seconds
                for name in ("connect_timeout", "read_timeout", "write_timeout")
            },
        )
        session = ImpersonatedSession(raw, impersonation)
        try:
            if config.query_timeout_seconds is not None:
                session.execute_control(self._query_timeout_sql())
            with self.impersonation_scope(impersonation):
                token = self._impersonated_session.set(session)
                try:
                    yield
                finally:
                    self._impersonated_session.reset(token)
        finally:
            session.close()

    @contextmanager
    def _use_impersonated_session(self, session, identity, catalog_name, database_name):
        if session.identity != identity or session.invalidated:
            raise DatusDbException(
                ErrorCode.DB_EXECUTION_ERROR,
                message="StarRocks impersonated session is closed or has a different identity",
            )
        if not session.in_use.acquire(blocking=False):
            raise DatusDbException(ErrorCode.DB_EXECUTION_ERROR, message="StarRocks impersonated session is in use")
        try:
            if session.invalidated:
                raise DatusDbException(ErrorCode.DB_EXECUTION_ERROR, message="StarRocks impersonated session is closed")
            if session.context != (catalog_name, database_name):
                if (
                    session.context is None
                    or session.context[0] != catalog_name
                    or (session.context[1] and not database_name)
                ):
                    session.execute_control(f"SET CATALOG {self.quote_identifier(catalog_name)}")
                if database_name:
                    session.execute_control(f"USE {self.quote_identifier(database_name)}")
                session.context = catalog_name, database_name
            yield session
        except BaseException:
            session.close()
            raise
        finally:
            session.in_use.release()

    @contextmanager
    def _query_timeout_scope(self, conn, seconds: int):
        if not isinstance(conn, ImpersonatedSession):
            with super()._query_timeout_scope(conn, seconds):
                yield
            return
        previous = conn.exec_driver_sql("SELECT @@SESSION.query_timeout").scalar_one()
        conn.execute_control(self._query_timeout_sql(seconds))
        yield
        conn.execute_control(f"SET SESSION query_timeout = {int(previous)}")

    @contextmanager
    @override
    def _conn(self, catalog_name: str = "", database_name: str = "", schema_name: str = ""):
        """Checkout a connection with catalog-aware context.

        When a per-call ``catalog_name`` override targets a catalog different
        from the stored thread-local catalog and no ``database_name`` is
        passed explicitly, the stored ``self.database_name`` is NOT carried
        over: it belongs to the old catalog and may not exist in the new
        one, which would fail ``USE <db>`` after ``SET CATALOG <new>``.

        The per-call ``catalog_name`` is normalized via ``_resolve_catalog``
        (e.g. the ``"def"`` alias → ``default_catalog``) before both the
        divergence check and the downstream ``SET CATALOG``, so aliases are
        compared and applied consistently.
        """
        resolved_catalog = self._resolve_catalog(catalog_name) if catalog_name else ""
        identity = get_active_impersonation()
        session = self._impersonated_session.get()
        if session is not None or identity is not None:
            if identity is None:
                raise DatusDbException(
                    ErrorCode.DB_EXECUTION_ERROR, message="StarRocks session requires its impersonated identity"
                )
            catalog = resolved_catalog or self._resolve_catalog()
            database = database_name or (
                self.database_name if not resolved_catalog or catalog == self.catalog_name else ""
            )
            if session is None:
                with self.impersonated_session(identity):
                    exclusive = self._impersonated_session.get()
                    assert exclusive is not None
                    with self._use_impersonated_session(exclusive, identity, catalog, database) as connection:
                        yield connection
            else:
                with self._use_impersonated_session(session, identity, catalog, database) as connection:
                    yield connection
            return
        if resolved_catalog and not database_name and resolved_catalog != self.catalog_name:
            effective_database = ""
            effective_schema = schema_name or self.schema_name
            engine = self._ensure_engine()
            conn = engine.connect()
            try:
                self.do_switch_context(
                    conn,
                    catalog_name=resolved_catalog,
                    database_name=effective_database,
                    schema_name=effective_schema,
                )
                yield conn
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                conn.close()
        else:
            with super()._conn(
                catalog_name=resolved_catalog or catalog_name,
                database_name=database_name,
                schema_name=schema_name,
            ) as conn:
                yield conn

    @override
    def execute_content_set(self, sql: str) -> ExecuteSQLResult:
        """Execute USE/SET, clearing stored database on SET CATALOG.

        Mirrors ``switch_catalog()``: when the catalog changes, the stored
        ``database_name`` no longer refers to a valid database under the
        new catalog, so it is cleared to avoid a stale ``USE`` on the next
        checkout.
        """
        result = super().execute_content_set(sql)
        if result.success:
            context = parse_context_switch(sql=sql, dialect=self.dialect)
            if context and context.get("target") == "catalog" and context.get("catalog_name"):
                self.database_name = ""
        return result

    # ==================== Metadata Retrieval (Stateless, Catalog-Qualified) ====================

    def _get_metadata(
        self,
        table_type: str = "table",
        catalog_name: str = "",
        database_name: str = "",
        tables: Optional[List[str]] = None,
        *,
        allow_show_fallback: bool = True,
    ) -> List[Dict[str, str]]:
        """
        Get metadata for tables/views using catalog-qualified information_schema.

        Uses `catalog.information_schema.TABLES` syntax so no SET CATALOG is needed.
        This makes metadata queries stateless and thread-safe.
        """
        self.connect()
        current_catalog = self._resolve_catalog(catalog_name)
        database_name = database_name or self.database_name

        from datus_mysql.connector import _get_metadata_config

        metadata_config = _get_metadata_config(table_type)

        # Build WHERE clause
        if database_name:
            safe_db = database_name.replace("'", "''")
            where = f"TABLE_SCHEMA = '{safe_db}'"
        else:
            where = list_to_in_str("TABLE_SCHEMA NOT IN", list(self._sys_databases()))

        type_filter = list_to_in_str("AND TABLE_TYPE IN", metadata_config.table_types)
        name_filter = list_to_in_str("AND TABLE_NAME IN", tables, escape_backslash=True)

        # Use catalog-qualified information_schema — no SET CATALOG needed
        query = (
            f"SELECT TABLE_SCHEMA, TABLE_NAME "
            f"FROM {self.quote_identifier(current_catalog)}.information_schema.{metadata_config.info_table} "
            f"WHERE {where} {type_filter} {name_filter}"
        )

        try:
            query_result = self._execute_pandas(query)
        except Exception as e:
            if not allow_show_fallback or get_active_impersonation() is not None:
                raise
            # A lost socket is not an information_schema compatibility error.
            # Preserve the timeout and avoid another request on a fresh connection.
            cause = e.__cause__
            if isinstance(cause, DBAPIError) and cause.connection_invalidated:
                raise
            # information_schema is scanned by the BE through a thrift call back to the FE,
            # which times out (THRIFT_EAGAIN) once a database holds enough objects. SHOW is
            # answered by the FE directly, so it still works when this query does not.
            fallback = self._show_metadata(table_type, current_catalog, database_name, tables=tables)
            if fallback is None:
                raise
            logger.warning(f"information_schema listing failed ({e}); fell back to SHOW for {table_type}")
            return fallback

        result = []
        for i in range(len(query_result)):
            db_name = query_result["TABLE_SCHEMA"][i]
            tb_name = query_result["TABLE_NAME"][i]
            result.append(self._metadata_row(current_catalog, db_name, tb_name, table_type))
        return result

    def _metadata_row(self, catalog_name: str, database_name: str, table_name: str, table_type: str) -> Dict[str, str]:
        """Build one metadata entry in the shape callers of ``_get_metadata`` expect."""
        return {
            "identifier": self.identifier(
                catalog_name=catalog_name, database_name=database_name, table_name=table_name
            ),
            "catalog_name": catalog_name,
            "schema_name": "",
            "database_name": database_name,
            "table_name": table_name,
            "table_type": table_type,
        }

    def _show_metadata(
        self, table_type: str, catalog_name: str, database_name: str, tables: Optional[List[str]] = None
    ) -> Optional[List[Dict[str, str]]]:
        """Enumerate objects with SHOW.

        Returns None when SHOW cannot answer the request — a database-less listing, an
        unsupported object type, or a cluster that rejects every SHOW variant.
        """
        if not database_name:
            return None

        # Catalog-qualified SHOW is only understood by newer versions; retry bare.
        targets = [
            f"{self.quote_identifier(catalog_name)}.{self.quote_identifier(database_name)}",
            self.quote_identifier(database_name),
        ]

        if table_type == "mv":
            rows = self._try_show(targets, "SHOW MATERIALIZED VIEWS FROM", catalog_name)
            if rows is None:
                return None
            names = self._pick_name_column(rows)
            return [
                self._metadata_row(catalog_name, database_name, name, "mv")
                for name in names
                if not tables or name in tables
            ]

        if table_type not in ("table", "view"):
            return None

        # Only SHOW FULL TABLES carries a Table_type column. Plain SHOW TABLES lumps views
        # in with tables, so there is no honest way to answer either request from it.
        # WHERE is rewritten to information_schema by StarRocks, defeating this
        # fallback. LIKE stays on the FE SHOW path and bounds each returned list.
        suffixes = [""]
        if tables:
            suffixes = []
            for name in dict.fromkeys(tables):
                pattern = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                suffixes.append("LIKE " + to_sql_literal(pattern.replace("\\", "\\\\"), True))
        wanted = {"VIEW"} if table_type == "view" else {"BASE TABLE", "TABLE"}
        names = set()
        for suffix in suffixes:
            rows = self._try_show(targets, "SHOW FULL TABLES FROM", catalog_name, suffix=suffix)
            if rows is None:
                return None
            if rows.empty:
                continue
            if len(rows.columns) < 2:
                return None
            name_col, type_col = rows.columns[0], rows.columns[1]
            names.update(
                str(rows[name_col][i])
                for i in range(len(rows))
                if str(rows[type_col][i]).upper() in wanted and (not tables or str(rows[name_col][i]) in tables)
            )

        if table_type == "view":
            # SHOW FULL TABLES reports materialized views as VIEW too (they are absent
            # from information_schema.views but carry Table_type='VIEW' here), so a plain
            # VIEW filter would leak MVs into get_views(). Subtract them — and when they
            # cannot be enumerated there is no honest answer to the view request, so give
            # up and let the caller re-raise the original information_schema error.
            mv_rows = self._try_show(targets, "SHOW MATERIALIZED VIEWS FROM", catalog_name)
            if mv_rows is None:
                return None
            mv_names = set(self._pick_name_column(mv_rows))
            names.difference_update(mv_names)

        return [self._metadata_row(catalog_name, database_name, name, table_type) for name in sorted(names)]

    def _try_show(self, targets: List[str], statement: str, catalog_name: str = "", suffix: str = ""):
        """Run ``statement`` against each target until one succeeds; None if all fail.

        ``catalog_name`` is applied to the connection, so the unqualified spellings
        resolve in the requested catalog rather than whatever the session is on.
        """
        for target in targets:
            try:
                sql = f"{statement} {target}" + (f" {suffix}" if suffix else "")
                return self._execute_pandas(sql, catalog_name=catalog_name)
            except Exception as e:
                if get_active_impersonation() is not None:
                    raise
                if any(isinstance(error, DBAPIError) and error.connection_invalidated for error in (e, e.__cause__)):
                    raise
                logger.debug(f"'{statement} {target}' failed: {e}")
        return None

    @override
    def get_schema(
        self,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        table_name: str = "",
    ) -> List[Dict[str, Any]]:
        """Column metadata, falling back to SHOW when information_schema fails.

        The MySQL base implementation queries a bare INFORMATION_SCHEMA, which the
        server resolves in the *session* catalog — an explicit ``catalog_name``
        argument would be silently ignored (empty or wrong columns whenever the
        session sits on another catalog). Qualify the query like every other
        metadata lookup in this class so it stays stateless.

        Column lookups reach the FE through the same thrift call as the object
        listing above, so they time out under the same conditions.
        """
        if not table_name:
            return []

        current_catalog = self._resolve_catalog(catalog_name)
        database_name = database_name or self.database_name
        sql = f"""
            SELECT
                COLUMN_NAME as Field,
                COLUMN_TYPE as Type,
                IS_NULLABLE as `Null`,
                COLUMN_KEY as `Key`,
                COLUMN_DEFAULT as `Default`,
                COLUMN_COMMENT as Comment
            FROM {self.quote_identifier(current_catalog)}.information_schema.columns
            WHERE TABLE_SCHEMA = '{database_name.replace("'", "''")}'
              AND TABLE_NAME = '{table_name.replace("'", "''")}'
            ORDER BY ORDINAL_POSITION
        """
        try:
            query_result = self._execute_pandas(sql)
        except Exception as e:
            if get_active_impersonation() is not None:
                raise
            columns = self._show_columns(current_catalog, database_name, table_name)
            if columns is None:
                raise
            logger.warning(f"information_schema columns failed ({e}); fell back to SHOW for {table_name}")
            return columns

        return [
            {
                "cid": i,
                "name": query_result["Field"][i],
                "type": query_result["Type"][i],
                "nullable": query_result["Null"][i] == "YES",
                "default_value": query_result["Default"][i],
                "pk": query_result["Key"][i] == "PRI",
                "comment": query_result["Comment"][i],
            }
            for i in range(len(query_result))
        ]

    def _show_columns(self, catalog_name: str, database_name: str, table_name: str) -> Optional[List[Dict[str, Any]]]:
        """Describe one table with SHOW FULL COLUMNS; None when SHOW cannot answer."""
        if not (database_name and table_name):
            return None

        quoted_table = self.quote_identifier(table_name)
        quoted_db = self.quote_identifier(database_name)
        # The catalog-qualified and `FROM <table> FROM <db>` spellings are both
        # version-dependent, so try each until one is accepted.
        targets = [
            f"{self.quote_identifier(catalog_name)}.{quoted_db}.{quoted_table}",
            f"{quoted_db}.{quoted_table}",
            f"{quoted_table} FROM {quoted_db}",
        ]
        rows = self._try_show(targets, "SHOW FULL COLUMNS FROM", catalog_name)
        if rows is None:
            return None

        by_name = {str(column).lower(): column for column in rows.columns}
        if "field" not in by_name or "type" not in by_name:
            return None

        def cell(row: int, key: str, default=None):
            column = by_name.get(key)
            return rows[column][row] if column is not None else default

        return [
            {
                "cid": i,
                "name": cell(i, "field"),
                "type": cell(i, "type"),
                "nullable": str(cell(i, "null", "YES")).upper() == "YES",
                "default_value": cell(i, "default"),
                "pk": str(cell(i, "key", "")).upper() == "PRI",
                "comment": cell(i, "comment"),
            }
            for i in range(len(rows))
        ]

    @staticmethod
    def _pick_name_column(rows) -> List[str]:
        """Extract object names from a SHOW result whose column order is version-dependent."""
        for column in rows.columns:
            if str(column).lower() in ("name", "table_name"):
                return [str(v) for v in rows[column].tolist()]
        return [str(v) for v in rows.iloc[:, 0].tolist()] if len(rows.columns) else []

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

    @override
    def get_tables(self, catalog_name: str = "", database_name: str = "", schema_name: str = "") -> List[str]:
        """List tables, preferring SHOW FULL TABLES when a database is known."""
        current_catalog = self._resolve_catalog(catalog_name)
        effective_db = database_name or self.database_name
        rows = None
        if effective_db:
            self.connect()
            rows = self._show_metadata("table", current_catalog, effective_db)
        if rows is None:
            rows = self._get_metadata("table", current_catalog, effective_db, allow_show_fallback=not effective_db)
        return [self._qualify_name(table, database_name, schema_name) for table in rows]

    @override
    def get_views(
        self, catalog_name: str = "", database_name: str = "", schema_name: str = "", *, strict: bool = False
    ) -> List[str]:
        """List views. With strict=True, raise if enumeration cannot complete."""
        return self._get_view_names("view", catalog_name, database_name, schema_name, strict=strict)

    def get_materialized_views(
        self, catalog_name: str = "", database_name: str = "", schema_name: str = "", *, strict: bool = False
    ) -> List[str]:
        """List materialized views. With strict=True, raise if enumeration cannot complete."""
        return self._get_view_names("mv", catalog_name, database_name, schema_name, strict=strict)

    def _get_view_names(
        self, table_type: str, catalog_name: str, database_name: str, schema_name: str, *, strict: bool
    ) -> List[str]:
        try:
            rows = self._get_metadata(table_type=table_type, catalog_name=catalog_name, database_name=database_name)
            return [self._qualify_name(row, database_name, schema_name) for row in rows]
        except Exception as exc:
            if strict or get_active_impersonation() is not None:
                raise
            kind = "materialized views" if table_type == "mv" else "views"
            logger.warning(f"Failed to get {kind}: {exc}")
            return []

    def get_materialized_views_with_ddl(
        self, catalog_name: str = "", database_name: str = "", schema_name: str = ""
    ) -> List[Dict[str, str]]:
        """
        Get materialized views with DDL definitions.

        Uses catalog-qualified information_schema query.
        """
        self.connect()
        current_catalog = self._resolve_catalog(catalog_name)
        database_name = database_name or self.database_name

        # Use catalog-qualified information_schema
        query_sql = (
            f"SELECT TABLE_SCHEMA, TABLE_NAME, MATERIALIZED_VIEW_DEFINITION "
            f"FROM {self.quote_identifier(current_catalog)}.information_schema.materialized_views"
        )

        if database_name:
            safe_db = database_name.replace("'", "''")
            query_sql = f"{query_sql} WHERE TABLE_SCHEMA = '{safe_db}'"
        else:
            ignore_dbs = list(self._sys_databases())
            query_sql = f"{query_sql} {list_to_in_str('WHERE TABLE_SCHEMA NOT IN', ignore_dbs)}"

        result = self._execute_pandas(query_sql)

        mv_list = []
        for i in range(len(result)):
            mv_list.append(
                {
                    "identifier": self.identifier(
                        catalog_name=current_catalog,
                        database_name=str(result["TABLE_SCHEMA"][i]),
                        table_name=str(result["TABLE_NAME"][i]),
                    ),
                    "catalog_name": current_catalog,
                    "database_name": result["TABLE_SCHEMA"][i],
                    "schema_name": "",
                    "table_name": result["TABLE_NAME"][i],
                    "definition": result["MATERIALIZED_VIEW_DEFINITION"][i],
                    "table_type": "mv",
                }
            )

        return mv_list

    # ==================== Database Management ====================

    def _sys_databases(self) -> Set[str]:
        """System databases to filter out (StarRocks-specific)."""
        # Include MySQL system databases plus StarRocks-specific ones
        mysql_sys = super()._sys_databases()
        starrocks_sys = {"_statistics_"}
        return mysql_sys | starrocks_sys

    @override
    def get_databases(self, catalog_name: str = "", include_sys: bool = False) -> List[str]:
        """Get list of databases using catalog-qualified SHOW DATABASES."""
        current_catalog = self._resolve_catalog(catalog_name)
        result = self._execute_pandas(f"SHOW DATABASES FROM {self.quote_identifier(current_catalog)}")
        if result.empty:
            return []
        databases = result.iloc[:, 0].tolist()
        if not include_sys:
            sys_dbs = self._sys_databases()
            databases = [db for db in databases if db not in sys_dbs]
        return databases

    # ==================== Full Name Construction ====================

    @override
    def full_name(
        self,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        table_name: str = "",
    ) -> str:
        """
        Build fully-qualified table name with catalog support.

        StarRocks format: `catalog`.`database`.`table`
        """
        catalog_name = self._resolve_catalog(catalog_name)

        parts = [table_name]
        if database_name:
            parts.insert(0, database_name)
            if catalog_name:
                parts.insert(0, catalog_name)
        return ".".join(self.quote_identifier(part) for part in parts)

    @override
    def _sqlalchemy_schema(self, catalog_name: str = "", database_name: str = "", schema_name: str = "") -> str:
        """Get schema name for SQLAlchemy Inspector with catalog support."""
        database_name = database_name or self.database_name

        catalog_name = catalog_name or self.catalog_name or self.default_catalog()
        if database_name:
            return f"{catalog_name}.{database_name}"
        return None

    # ==================== Connection Cleanup ====================

    @override
    def close(self):
        """
        Close engine with special handling for PyMySQL cleanup errors.

        StarRocks may trigger PyMySQL struct.pack errors during cleanup,
        which we safely ignore.
        """
        try:
            super().close()
        except Exception as e:
            error_str = str(e)

            # Check for known PyMySQL cleanup errors
            pymysql_errors = [
                "struct.error",
                "struct.pack",
                "COMMAND.COM_QUIT",
                "required argument is not an integer",
            ]

            if any(err in error_str for err in pymysql_errors):
                logger.debug(f"Ignoring PyMySQL cleanup error: {e}")
                if hasattr(self, "engine"):
                    try:
                        if self.engine:
                            self.engine.dispose()
                    except Exception:
                        pass
                    finally:
                        self.engine = None
                self._owns_engine = False
            else:
                logger.error(f"Unexpected close error: {e}")
                raise

    # ==================== Utility Methods ====================

    def to_dict(self) -> Dict[str, Any]:
        """Convert connector to serializable dictionary."""
        return {
            "db_type": "starrocks",
            "host": self.host,
            "port": self.port,
            "user": self.username,
            "catalog": self.catalog_name,
            "database": self.database_name,
        }

    def get_type(self) -> str:
        """Return the database type."""
        return "starrocks"

    @override
    def test_connection(self) -> bool:
        """Test the database connection, leaving an existing engine untouched.

        Connectors are cached and shared across callers, so disposing the engine here
        would drop the pool other threads are using. Only an engine this probe itself
        brought up gets torn down — ownership is deliberately not consulted, since an
        engine attached from elsewhere is even less ours to dispose.
        """
        engine_was_live = self.engine is not None
        try:
            return super().test_connection()
        finally:
            if not engine_was_live:
                try:
                    self.close()
                except Exception as e:
                    logger.debug(f"Ignoring cleanup error during test: {e}")

    # ==================== MigrationTargetMixin ====================

    def describe_migration_capabilities(self) -> Dict[str, Any]:
        return {
            "supported": True,
            "dialect_family": "mysql-like",
            "requires": [
                "One of DUPLICATE KEY / PRIMARY KEY / UNIQUE KEY / AGGREGATE KEY",
                "DISTRIBUTED BY HASH(cols) BUCKETS N",
            ],
            "forbids": ["AUTO_INCREMENT", "FOREIGN KEY", "FULLTEXT INDEX", "CHECK"],
            "type_hints": {
                "unbounded VARCHAR": "VARCHAR(65533)",
                "TEXT": "STRING",
                "TIMESTAMP": "DATETIME",
                "TIMESTAMPTZ": "DATETIME",
                "TIME": "VARCHAR(20) (StarRocks has no native TIME)",
                "UUID": "VARCHAR(36)",
                "HUGEINT": "LARGEINT",
            },
            "example_ddl": (
                "CREATE TABLE db.t (\n"
                "  id BIGINT NOT NULL,\n"
                "  name VARCHAR(255)\n"
                ") ENGINE=OLAP\n"
                "DUPLICATE KEY(id)\n"
                "DISTRIBUTED BY HASH(id) BUCKETS 10\n"
                'PROPERTIES ("replication_num" = "1")'
            ),
        }

    def suggest_table_layout(self, columns: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not columns:
            return {"duplicate_key": [], "distributed_by": [], "buckets": 10}

        keys = self._score_keys(columns, max_keys=3)
        return {"duplicate_key": keys, "distributed_by": keys, "buckets": 10}

    @staticmethod
    def _score_keys(columns: List[Dict[str, Any]], max_keys: int = 3) -> List[str]:
        """Select key columns using priority rules.

        Priority:
          1. Columns with 'id' or '_id' suffix (+100)
          2. INT/BIGINT type columns (+50)
          3. Non-nullable columns preferred (+10)
          4. Fallback to first column
        """
        import re as _re

        scored = []
        for col in columns:
            name = col["name"]
            col_type = str(col.get("type", "")).upper()
            base_type = _re.sub(r"\(.*\)", "", col_type).strip()
            nullable = col.get("nullable", True)

            score = 0
            if name.lower() == "id" or name.lower().endswith("_id"):
                score += 100
            if base_type in _INTEGER_TYPES:
                score += 50
            if not nullable:
                score += 10

            scored.append((score, name))

        scored.sort(key=lambda x: (-x[0], x[1]))

        if scored[0][0] == 0:
            return [columns[0]["name"]]

        return [name for score, name in scored[:max_keys] if score > 0] or [columns[0]["name"]]

    def validate_ddl(self, ddl: str) -> List[str]:
        errors: List[str] = []
        upper = ddl.upper()

        has_duplicate_key = "DUPLICATE KEY" in upper and "ON DUPLICATE KEY" not in upper
        if not (has_duplicate_key or any(k in upper for k in ("PRIMARY KEY", "UNIQUE KEY", "AGGREGATE KEY"))):
            errors.append("StarRocks DDL must define one of: DUPLICATE KEY / PRIMARY KEY / UNIQUE KEY / AGGREGATE KEY")

        if "DISTRIBUTED BY" not in upper:
            errors.append("StarRocks DDL must include a DISTRIBUTED BY clause")

        if "AUTO_INCREMENT" in upper:
            errors.append("StarRocks does not support AUTO_INCREMENT")

        if "FOREIGN KEY" in upper:
            errors.append("StarRocks does not support FOREIGN KEY")

        if "FULLTEXT" in upper:
            errors.append("StarRocks does not support FULLTEXT indexes")

        return errors

    def map_source_type(self, source_dialect: str, source_type: str) -> str | None:
        base = source_type.strip().upper()
        # Strip params for matching
        import re as _re

        base_noparam = _re.sub(r"\(.*\)", "", base).strip()
        # Deterministic overrides for well-known pairings
        overrides = {
            "HUGEINT": "LARGEINT",
            "TIMESTAMP": "DATETIME",
            "TIMESTAMPTZ": "DATETIME",
            "TIMESTAMP WITH TIME ZONE": "DATETIME",
            "TEXT": "STRING",
            "TIME": "VARCHAR(20)",
            "UUID": "VARCHAR(36)",
        }
        return overrides.get(base_noparam)
