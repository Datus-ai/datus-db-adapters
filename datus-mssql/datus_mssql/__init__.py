from .config import MSSQLConfig
from .connector import MSSQLConnector


def register():
    from datus_db_core import connector_registry

    from .handlers import build_uri, parse_identifier, resolve_context
    from .skills import sql_generation_notes

    connector_registry.register(
        "mssql",
        MSSQLConnector,
        config_class=MSSQLConfig,
        display_name="Microsoft SQL Server",
        capabilities={"database", "schema"},
        uri_builder=build_uri,
        context_resolver=resolve_context,
        identifier_parser=parse_identifier,
        parser_dialect="tsql",
        sql_generation_notes=sql_generation_notes,
    )
