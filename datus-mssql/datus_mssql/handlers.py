import re

from sqlalchemy.engine import URL, make_url

DRIVER = "ODBC Driver 18 for SQL Server"
_PART = re.compile(r'\s*(\[(?:[^\]]|\]\])+\]|"(?:[^"]|"")+"|[\w@$#*?]+)\s*')


def parse_identifier(value):
    names = []
    offset = 0
    while True:
        match = _PART.match(value, offset)
        if not match:
            raise ValueError("Expected a SQL Server identifier")
        name = match[1]
        if name.startswith("["):
            name = name[1:-1].replace("]]", "]")
        elif name.startswith('"'):
            name = name[1:-1].replace('""', '"')
        names.append(name)
        offset = match.end()
        if offset == len(value):
            break
        if value[offset] != "." or len(names) == 3:
            raise ValueError("Expected [database.][schema.]table")
        offset += 1
        if len(names) == 1 and value[offset : offset + 1] == ".":
            names.append("")
            offset += 1
    database, schema, table = [""] * (3 - len(names)) + names
    return dict(catalog_name="", database_name=database, schema_name=schema, table_name=table)


def connection_url(config):
    options = {
        "driver": DRIVER,
        "Encrypt": "yes",
        "TrustServerCertificate": "yes" if getattr(config, "trust_server_certificate", False) else "no",
    }
    certificate_host = getattr(config, "hostname_in_certificate", None)
    if certificate_host is not None:
        options["HostnameInCertificate"] = certificate_host
    return URL.create(
        "mssql+pyodbc",
        username=config.username,
        password=config.password,
        host=config.host,
        port=config.port or 1433,
        database=config.database or "master",
        query=options,
    )


def build_uri(config):
    return connection_url(config).render_as_string(hide_password=True)


def resolve_context(config, uri):
    return (
        "mssql",
        "",
        make_url(uri).database or config.database or "master",
        getattr(config, "schema_name", None) or "dbo",
    )
