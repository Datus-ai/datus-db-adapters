# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.
# See http://www.apache.org/licenses/LICENSE-2.0 for details.

import configparser
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Union, override

from pandas import DataFrame
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError

from datus_db_core import (
    TABLE_TYPE,
    CatalogSupportMixin,
    DatusDbException,
    ErrorCode,
    MaterializedViewSupportMixin,
    SchemaNamespaceMixin,
    get_logger,
)
from datus_sqlalchemy import SQLAlchemyConnector

from .config import DatabricksConfig
from .handlers import parse_databricks_identifier

logger = get_logger(__name__)

_SYSTEM_NAMESPACES = {"information_schema", "sys"}
_HIVE_CATALOGS = {"hive_metastore", "spark_catalog"}


def _validate_database_name(database_name: str) -> None:
    if database_name:
        raise ValueError("Databricks does not support database_name. Use schema_name instead.")


def _profile_config(profile: str, host: str):
    """Load a Databricks CLI profile. The token stays in the CLI cache."""
    from databricks.sdk.core import Config

    # The SDK merges DATABRICKS_HOST before reading the profile. Check the named
    # section itself and treat DEFAULT as a separate profile, just like the CLI.
    profiles = configparser.ConfigParser(interpolation=None, default_section="")
    path = Path(os.environ.get("DATABRICKS_CONFIG_FILE") or "~/.databrickscfg").expanduser()
    try:
        with path.open(encoding="utf-8") as stream:
            profiles.read_file(stream)
    except (OSError, UnicodeError, configparser.Error):
        raise ValueError("Could not read Databricks CLI profile configuration") from None
    profile_host = profiles.get(profile, "host", fallback="")
    if not profile_host or DatabricksConfig.normalize_host(profile_host).casefold() != host.casefold():
        raise ValueError("Databricks profile host does not match datasource host")
    return Config(host=f"https://{host}", profile=profile, auth_type="databricks-cli")


class DatabricksConnector(SQLAlchemyConnector, CatalogSupportMixin, SchemaNamespaceMixin, MaterializedViewSupportMixin):
    """Databricks SQL warehouse connector backed by the ``databricks-sqlalchemy`` dialect.

    The engine URL carries the warehouse, catalog, and schema. Credentials are
    attached per physical connection using a PAT or renewable OAuth credentials.
    """

    def __init__(self, config: Union[DatabricksConfig, dict]):
        if isinstance(config, dict):
            config = DatabricksConfig(**config)
        elif not isinstance(config, DatabricksConfig):
            raise TypeError(f"config must be DatabricksConfig or dict, got {type(config)}")

        self.databricks_config = config
        super().__init__(
            self._connection_url(config),
            dialect="databricks",
            timeout_seconds=config.timeout_seconds,
        )
        self._default_catalog = config.catalog or ""
        self._default_schema = config.schema_name or ""
        self._sdk_config = None
        self.configure_connection(
            connect_args={
                "_socket_timeout": config.timeout_seconds,
                "user_agent_entry": "datus-databricks",
            },
            connection_parameters=self._connection_parameters,
        )

    @staticmethod
    def _connection_url(config: DatabricksConfig) -> str:
        query = {"http_path": config.resolved_http_path()}
        # A single-catalog endpoint rejects catalog in the OpenSession request.
        # Select an explicitly requested Hive catalog after opening a neutral session.
        if (config.catalog or "").casefold() in _HIVE_CATALOGS:
            return str(URL.create("databricks", host=config.host, query=query))
        if config.catalog:
            query["catalog"] = config.catalog
        if config.schema_name:
            query["schema"] = config.schema_name
        return str(URL.create("databricks", host=config.host, query=query))

    @override
    def _create_engine(self, connection_string, **options):
        engine = super()._create_engine(connection_string, **options)
        config = self.databricks_config
        explicit_hive = (config.catalog or "").casefold() in _HIVE_CATALOGS
        if explicit_hive or not (config.catalog and config.schema_name):
            # Capture the initial session before the pool is published or a caller can issue USE.
            try:
                with engine.connect() as conn:
                    self._warehouse_catalog, self._warehouse_schema = self._session_namespace(conn)
            except Exception:
                engine.dispose()
                raise
        return engine

    def _session_namespace(self, conn):
        config = self.databricks_config
        try:
            catalog, schema = conn.exec_driver_sql("SELECT current_catalog(), current_schema()").one()
            target = config.catalog or catalog
            if target and target.casefold() in _HIVE_CATALOGS:
                # A UC warehouse can also have Hive as its default. Verify the capability once per pool.
                self._use(conn, "CATALOG", target)
                if config.catalog and target.casefold() != catalog.casefold() and not config.schema_name:
                    schema = conn.exec_driver_sql("SELECT current_schema()").scalar_one()
            return target or "", config.schema_name or schema
        except DBAPIError as exc:
            if "[UC_NOT_ENABLED]" not in str(exc.orig) or (
                config.catalog and config.catalog.casefold() not in _HIVE_CATALOGS
            ):
                raise
            return "", config.schema_name or conn.exec_driver_sql("SELECT current_database()").scalar_one()

    @SQLAlchemyConnector.catalog_name.getter
    def catalog_name(self) -> str:
        return self._effective_catalog()

    def _effective_catalog(self, name: str = "") -> str:
        name = name or super().catalog_name
        default = self.default_catalog()
        if default:
            return name or default
        if name and name.casefold() not in _HIVE_CATALOGS:
            raise ValueError(f"Catalog {name!r} requires Unity Catalog")
        return ""

    @SQLAlchemyConnector.schema_name.getter
    def schema_name(self) -> str:
        if schema := super().schema_name:
            return schema
        self._ensure_engine()
        return self._warehouse_schema

    def _connection_parameters(self) -> Dict[str, Any]:
        config = self.databricks_config
        if config.auth_mode == "access_token":
            return {"access_token": config.access_token.get_secret_value()}
        sdk_config = self._oauth_config()
        return {"credentials_provider": lambda: sdk_config.authenticate}

    def _oauth_config(self):
        if self._sdk_config is None:
            try:
                config = self.databricks_config
                if config.auth_mode == "oauth_m2m":
                    from databricks.sdk.core import Config

                    self._sdk_config = Config(
                        host=f"https://{config.host}",
                        auth_type="oauth-m2m",
                        client_id=config.client_id,
                        client_secret=config.client_secret.get_secret_value(),
                    )
                else:
                    self._sdk_config = _profile_config(config.profile, config.host)
            except Exception as exc:
                raise DatusDbException(
                    ErrorCode.DB_AUTHENTICATION_FAILED,
                    message_args={
                        "error_message": f"Could not initialize Databricks {self.databricks_config.auth_mode} credentials"
                    },
                ) from exc
        return self._sdk_config

    @override
    def quote_identifier(self, name: str) -> str:
        escaped = name.replace("`", "``")
        return f"`{escaped}`"

    def _scope_schema(self, catalog: str, schema: str) -> str:
        if schema:
            return schema
        # USE CATALOG selects its default schema, including on a reused connection.
        if catalog and self._effective_catalog(catalog).casefold() != self.catalog_name.casefold():
            return "default"
        return self.schema_name

    @override
    def switch_context(self, catalog_name: str = "", database_name: str = "", schema_name: Optional[str] = None):
        _validate_database_name(database_name)
        schema = "default" if schema_name == "" else self._scope_schema(catalog_name, schema_name or "")
        super().switch_context(catalog_name=catalog_name, schema_name=schema)

    @override
    def _conn(self, catalog_name: str = "", database_name: str = "", schema_name: str = ""):
        _validate_database_name(database_name)
        return super()._conn(catalog_name=catalog_name, schema_name=self._scope_schema(catalog_name, schema_name))

    @override
    def do_switch_context(self, conn, catalog_name: str = "", database_name: str = "", schema_name: str = ""):
        _validate_database_name(database_name)
        catalog = self._effective_catalog(catalog_name)
        schema = self._scope_schema(catalog, schema_name)
        # A physical connection can return from another request's namespace.
        if catalog:
            self._use(conn, "CATALOG", catalog)
        # USE CATALOG already selected default. Some catalogs (including system)
        # expose that session name even though USE SCHEMA default would fail.
        if not catalog or schema != "default":
            self._use(conn, "SCHEMA", schema)

    def _use(self, conn, kind: str, name: str) -> None:
        conn.exec_driver_sql(
            f"USE {kind} {self.quote_identifier(name)}",
            execution_options={"no_parameters": True},
        )

    @override
    def full_name(
        self,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        table_name: str = "",
    ) -> str:
        catalog, schema, name = self._resolve_table(table_name, catalog_name, database_name, schema_name)
        return ".".join(self.quote_identifier(part) for part in (catalog, schema, name) if part)

    @override
    def identifier(
        self,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        table_name: str = "",
    ) -> str:
        catalog, schema, name = self._resolve_table(table_name, catalog_name, database_name, schema_name)
        return self._object_identifier(catalog, schema, name)

    def _resolve_table(self, table_name: str, catalog_name: str, database_name: str, schema_name: str):
        _validate_database_name(database_name)
        parsed = parse_databricks_identifier(table_name)
        catalog = self._effective_catalog(parsed["catalog_name"] or catalog_name)
        schema = self._scope_schema(catalog, parsed["schema_name"] or schema_name)
        return catalog, schema, parsed["table_name"] or table_name

    @override
    def _sys_schemas(self) -> Set[str]:
        return set(_SYSTEM_NAMESPACES)

    @override
    def get_catalogs(self) -> List[str]:
        if not self.catalog_name:
            return []
        frame = self._execute_pandas("SHOW CATALOGS")
        return self._names(frame, "catalog")

    @override
    def switch_catalog(self, catalog_name: str) -> None:
        self.switch_context(catalog_name=catalog_name)

    @override
    def default_catalog(self) -> str:
        catalog = self.databricks_config.catalog
        if catalog and catalog.casefold() not in _HIVE_CATALOGS:
            return catalog
        self._ensure_engine()
        return self._warehouse_catalog

    @override
    def get_databases(self, catalog_name: str = "", include_sys: bool = False) -> List[str]:
        return []

    @override
    def get_schemas(self, catalog_name: str = "", database_name: str = "", include_sys: bool = False) -> List[str]:
        _validate_database_name(database_name)
        catalog = self._effective_catalog(catalog_name)
        sql = f"SHOW SCHEMAS IN {self.quote_identifier(catalog)}" if catalog else "SHOW SCHEMAS"
        names = self._names(self._execute_pandas(sql), "databaseName", "namespace")
        if include_sys:
            return names
        return [name for name in names if name.lower() not in _SYSTEM_NAMESPACES]

    @override
    def get_tables(self, catalog_name: str = "", database_name: str = "", schema_name: str = "") -> List[str]:
        return self._list_objects("table", catalog_name, database_name, schema_name)

    @override
    def get_views(self, catalog_name: str = "", database_name: str = "", schema_name: str = "") -> List[str]:
        return self._list_objects("view", catalog_name, database_name, schema_name)

    @override
    def get_materialized_views(
        self, catalog_name: str = "", database_name: str = "", schema_name: str = ""
    ) -> List[str]:
        return self._list_objects("mv", catalog_name, database_name, schema_name)

    def _object_identifier(self, *parts: str) -> str:
        # Keep simple identifiers readable and escape components that need to round-trip.
        return ".".join(self.quote_identifier(p) if "." in p or "`" in p or '"' in p else p for p in parts if p)

    def _list_objects(self, kind: str, catalog_name: str, database_name: str, schema_name: str) -> List[str]:
        _validate_database_name(database_name)
        catalog = self._effective_catalog(catalog_name)
        schema = self._scope_schema(catalog, schema_name)
        if not catalog or catalog.casefold() in _HIVE_CATALOGS:
            names = self._hive_objects(kind, catalog, schema)
            return [self._object_identifier(catalog, schema, name) for name in names]
        # Unity Catalog distinguishes native metric views here. They support MEASURE(), not SELECT *.
        predicates = {
            "sample_view": "table_type = 'VIEW'",
            "metric_view": "table_type = 'METRIC_VIEW'",
            "table": "table_type NOT IN ('VIEW', 'METRIC_VIEW', 'MATERIALIZED_VIEW')",
            "view": "table_type IN ('VIEW', 'METRIC_VIEW')",
            "mv": "table_type = 'MATERIALIZED_VIEW'",
        }
        statement = text(
            f"SELECT table_name FROM {self.quote_identifier(catalog)}.information_schema.tables "
            f"WHERE table_schema = lower(:schema) AND {predicates[kind]} ORDER BY table_name"
        )
        with self._conn() as connection:
            names = connection.execute(statement, {"schema": schema}).scalars()
            return [self._object_identifier(catalog, schema, name) for name in names]

    def _hive_objects(self, kind: str, catalog: str, schema: str) -> List[str]:
        if kind in ("mv", "metric_view"):
            return []
        namespace = ".".join(self.quote_identifier(p) for p in (catalog, schema) if p)

        def permanent_names(command: str, column: str) -> List[str]:
            frame = self._execute_pandas(f"SHOW {command} IN {namespace}")
            if frame.empty:
                return []
            return self._names(frame.loc[~frame["isTemporary"]], column)

        views = permanent_names("VIEWS", "viewName")
        if kind != "table":
            return views
        view_names = set(views)
        return [name for name in permanent_names("TABLES", "tableName") if name not in view_names]

    @override
    def get_schema(
        self,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        table_name: str = "",
    ) -> List[Dict[str, Any]]:
        if not table_name:
            _validate_database_name(database_name)
            return []
        full_name = self.full_name(catalog_name, database_name, schema_name, table_name)
        frame = self._execute_pandas(f"DESCRIBE TABLE {full_name}")
        columns: List[Dict[str, Any]] = []
        for _, row in frame.iterrows():
            name = str(row.iloc[0] or "").strip()
            if not name or (name.startswith("#") and not row.iloc[1]):
                break
            columns.append(
                {
                    "cid": len(columns),
                    "name": name,
                    "type": str(row.iloc[1]) if len(row) > 1 else "",
                    "comment": str(row.iloc[2]) if len(row) > 2 and row.iloc[2] is not None else None,
                    "nullable": True,
                    "pk": False,
                    "default_value": None,
                }
            )
        return columns

    @override
    def get_tables_with_ddl(
        self,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        tables: Optional[List[str]] = None,
    ) -> List[Dict[str, str]]:
        return self._objects_with_ddl("table", catalog_name, database_name, schema_name, tables)

    @override
    def get_views_with_ddl(
        self, catalog_name: str = "", database_name: str = "", schema_name: str = ""
    ) -> List[Dict[str, str]]:
        return self._objects_with_ddl("view", catalog_name, database_name, schema_name, None)

    @override
    def get_materialized_views_with_ddl(self, catalog_name: str = "", database_name: str = "", schema_name: str = ""):
        return self._objects_with_ddl("mv", catalog_name, database_name, schema_name, None)

    def _objects_with_ddl(
        self,
        object_type: str,
        catalog_name: str,
        database_name: str,
        schema_name: str,
        tables: Optional[List[str]],
    ) -> List[Dict[str, str]]:
        if tables:
            names = tables
        else:
            names = self._list_objects(object_type, catalog_name, database_name, schema_name)
        entries = []
        for name in names:
            catalog, schema, bare = self._resolve_table(name, catalog_name, database_name, schema_name)
            full = ".".join(self.quote_identifier(p) for p in (catalog, schema, bare) if p)
            try:
                frame = self._execute_pandas(f"SHOW CREATE TABLE {full}")
                if frame.empty or not frame.iloc[0, 0]:
                    raise DatusDbException(ErrorCode.DB_FAILED, message_args={"error_message": f"No DDL for {full}"})
            except Exception as exc:
                if tables:
                    raise
                logger.warning("Could not read DDL for %s: %s", full, exc)
                continue
            entries.append(
                {
                    "identifier": self._object_identifier(catalog, schema, bare),
                    "catalog_name": catalog,
                    "database_name": "",
                    "schema_name": schema,
                    "table_name": bare,
                    "table_type": object_type,
                    "definition": str(frame.iloc[0, 0]),
                }
            )
        return entries

    @override
    def get_sample_rows(
        self,
        tables: Optional[List[str]] = None,
        top_n: int = 5,
        catalog_name: str = "",
        database_name: str = "",
        schema_name: str = "",
        table_type: TABLE_TYPE = "table",
    ) -> List[Dict[str, Any]]:
        limit = self._sample_limit(top_n)
        if table_type not in ("table", "view", "mv", "full"):
            raise DatusDbException(ErrorCode.COMMON_FIELD_INVALID, f"Unsupported table_type: {table_type}")
        samples = []
        targets = self._sample_targets(tables, table_type, catalog_name, database_name, schema_name)
        for table_name, object_type in targets:
            catalog, schema, bare = self._resolve_table(table_name, catalog_name, database_name, schema_name)
            full = ".".join(self.quote_identifier(p) for p in (catalog, schema, bare) if p)
            frame = self._execute_pandas(f"SELECT * FROM {full} LIMIT {limit}")
            if frame.empty:
                continue
            samples.append(self._sample_entry(catalog, schema, bare, object_type, frame))
        return samples

    @staticmethod
    def _sample_limit(top_n: int) -> int:
        try:
            limit = int(top_n)
        except (TypeError, ValueError) as exc:
            raise DatusDbException(ErrorCode.COMMON_FIELD_INVALID, "top_n must be a positive integer") from exc
        if limit <= 0:
            raise DatusDbException(ErrorCode.COMMON_FIELD_INVALID, "top_n must be a positive integer")
        return limit

    def _sample_targets(
        self,
        tables: Optional[List[str]],
        table_type: str,
        catalog_name: str,
        database_name: str,
        schema_name: str,
    ) -> List[tuple]:
        if tables:
            label = "table" if table_type == "full" else table_type
            targets = []
            metric_views_by_schema = {}
            for name in tables:
                catalog, schema, bare = self._resolve_table(name, catalog_name, database_name, schema_name)
                scope = (catalog.casefold(), schema.casefold())
                if scope not in metric_views_by_schema:
                    metric_views_by_schema[scope] = {
                        view.casefold() for view in self._list_objects("metric_view", catalog, "", schema)
                    }
                if self._object_identifier(catalog, schema, bare).casefold() not in metric_views_by_schema[scope]:
                    targets.append((name, label))
            return targets
        targets = []
        if table_type in ("table", "full"):
            targets.extend(self._named(self.get_tables(catalog_name, database_name, schema_name), "table"))
        if table_type in ("view", "full"):
            targets.extend(
                self._named(self._list_objects("sample_view", catalog_name, database_name, schema_name), "view")
            )
        if table_type in ("mv", "full"):
            targets.extend(self._named(self.get_materialized_views(catalog_name, database_name, schema_name), "mv"))
        return targets

    def _named(self, names: List[str], object_type: str) -> List[tuple]:
        return [(name, object_type) for name in names]

    def _sample_entry(self, catalog: str, schema: str, table_name: str, object_type: str, frame: DataFrame):
        return {
            "identifier": self._object_identifier(catalog, schema, table_name),
            "catalog_name": catalog,
            "database_name": "",
            "schema_name": schema,
            "table_name": table_name,
            "table_type": object_type,
            "sample_rows": frame.to_csv(index=False),
        }

    @staticmethod
    def _names(frame: DataFrame, *preferred: str) -> List[str]:
        if frame.empty:
            return []
        for name in preferred:
            if name in frame.columns:
                return [str(value) for value in frame[name].tolist()]
        return [str(value) for value in frame.iloc[:, 0].tolist()]

    @override
    def get_type(self) -> str:
        return "databricks"

    def to_dict(self) -> Dict[str, Any]:
        config = self.databricks_config
        return {
            "db_type": "databricks",
            "host": config.host,
            "http_path": config.resolved_http_path(),
            "catalog": super().catalog_name or None,
            "schema": super().schema_name or None,
            "auth_mode": config.auth_mode,
            "profile": config.profile,
        }

    @override
    def describe_migration_capabilities(self) -> Dict[str, Any]:
        return {
            "supported": True,
            "dialect_family": "databricks",
            "requires": [],
            "forbids": [
                "ENGINE= (MySQL)",
                "AUTO_INCREMENT (MySQL)",
                "DISTRIBUTED BY ... BUCKETS (StarRocks)",
            ],
            "type_hints": {
                "VARCHAR": "STRING",
                "TEXT": "STRING",
                "BLOB": "BINARY",
            },
            "example_ddl": "CREATE TABLE t (id BIGINT, name STRING) USING DELTA",
        }

    @override
    def map_source_type(self, source_dialect: str, source_type: str) -> Optional[str]:
        base = re.sub(r"\(.*\)", "", source_type.strip().upper()).strip()
        return {
            "VARCHAR": "STRING",
            "NVARCHAR": "STRING",
            "CHAR": "STRING",
            "TEXT": "STRING",
            "BLOB": "BINARY",
            "BYTEA": "BINARY",
            "JSONB": "STRING",
            "HUGEINT": "DECIMAL(38,0)",
            "LARGEINT": "DECIMAL(38,0)",
        }.get(base)

    @override
    def validate_ddl(self, ddl: str) -> List[str]:
        errors = super().validate_ddl(ddl)
        upper = ddl.upper()
        if "AUTO_INCREMENT" in upper:
            errors.append("AUTO_INCREMENT is MySQL syntax; Databricks uses GENERATED ALWAYS AS IDENTITY")
        if re.search(r"\bENGINE\s*=", upper):
            errors.append("ENGINE= is MySQL syntax and is not valid Databricks DDL")
        return errors
