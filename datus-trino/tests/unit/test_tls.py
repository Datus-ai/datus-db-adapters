# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.

"""TLS configuration reaches the published driver's real DBAPI boundary."""

import shutil
from pathlib import Path
from unittest.mock import patch

import certifi
import pytest
from pydantic import ValidationError

from datus_trino import TrinoConfig, TrinoConnector


@pytest.fixture
def ca_file(tmp_path):
    path = tmp_path / "trusted-ca.pem"
    shutil.copyfile(certifi.where(), path)
    return path


@pytest.mark.parametrize(
    "options,message",
    [
        ({"http_scheme": "native"}, "http_scheme"),
        ({"ca_cert": "/missing.pem"}, "ca_cert requires"),
        ({"http_scheme": "https", "verify": False, "ca_cert": "/missing.pem"}, "ca_cert requires"),
        ({"http_scheme": "https", "ca_cert": ""}, "readable PEM"),
        ({"http_scheme": "https", "ca_cert": "/nonexistent-datus-ca.pem"}, "readable PEM"),
    ],
)
def test_tls_config_rejects_unusable_settings_without_password(options, message):
    with pytest.raises(ValidationError, match=message) as exc:
        TrinoConfig(username="u", password="do-not-log-this-password", **options)
    assert "do-not-log-this-password" not in str(exc.value)


@pytest.mark.parametrize("kind", ["directory", "invalid-pem"])
def test_ca_must_be_a_certificate_file(tmp_path, kind):
    path = tmp_path
    if kind == "invalid-pem":
        path = tmp_path / "invalid.pem"
        path.write_text("not a certificate")
    with pytest.raises(ValidationError, match="readable PEM"):
        TrinoConfig(username="u", http_scheme="https", ca_cert=str(path))


def test_ca_relative_paths_are_resolved(ca_file, monkeypatch):
    monkeypatch.chdir(ca_file.parent)
    config = TrinoConfig(username="u", http_scheme="https", ca_cert="trusted-ca.pem")
    assert config.ca_cert == str(ca_file.resolve())
    assert "password=" not in repr(config)


@pytest.mark.parametrize(
    "http_scheme,verify,use_ca",
    [("http", True, False), ("https", True, False), ("https", False, False), ("https", True, True)],
)
@pytest.mark.parametrize("password", ["", "p+%2F@ss:/?# 中文"])
@pytest.mark.parametrize("catalog,schema", [("hive", "analytics"), ("padded + catalog", "schema/+中文")])
def test_final_dbapi_arguments(ca_file, http_scheme, verify, use_ca, password, catalog, schema):
    """Keep URL/dialect/hooks real; intercept only the driver's connect call."""
    config = TrinoConfig(
        host="localhost",
        port=18443,
        username="u+%2F@中文",
        password=password,
        catalog=catalog,
        schema_name=schema,
        http_scheme=http_scheme,
        verify=verify,
        ca_cert=str(ca_file) if use_ca else None,
    )
    connector = TrinoConnector(config)
    engine = connector._ensure_engine()

    class StopBeforeNetwork(Exception):
        pass

    try:
        with patch.object(engine.dialect.loaded_dbapi, "connect", side_effect=StopBeforeNetwork) as connect:
            with pytest.raises(StopBeforeNetwork):
                engine.connect()
        assert connect.call_args.args == ()
        args = connect.call_args.kwargs
        assert args["host"] == "localhost"
        assert args["port"] == 18443
        assert args["http_scheme"] == http_scheme
        assert args["catalog"] == catalog
        assert args["schema"] == schema
        assert args["user"] == config.username
        if password:
            from trino.auth import BasicAuthentication

            assert args["auth"] == BasicAuthentication(config.username, password)
        else:
            assert "auth" not in args
        assert connect.call_args.kwargs["verify"] == (str(ca_file) if use_ca else verify)
        assert "timeout" not in connect.call_args.kwargs  # TLS does not change query timeout semantics.
        assert Path(ca_file).name not in connector.connection_string
    finally:
        connector.close()


def test_environment_and_readiness_retain_tls(monkeypatch, ca_file):
    from datus_trino.testing import config_from_env

    for key, value in {
        "TRINO_HTTP_SCHEME": "https",
        "TRINO_PORT": "18443",
        "TRINO_VERIFY": "true",
        "TRINO_CA_CERT": str(ca_file),
    }.items():
        monkeypatch.setenv(key, value)
    config = config_from_env()
    assert config.http_scheme == "https"
    assert config.port == 18443
    assert config.verify is True
    assert config.ca_cert == str(ca_file)

    import runpy
    import sys

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    sys.modules.pop("ci.integration.readiness.trino", None)
    with patch("ci.integration.readiness._common.require_connection") as ready:
        runpy.run_module("ci.integration.readiness.trino", run_name="__main__")
    conn = ready.call_args.args[1]
    assert ready.call_args.args[0] == "trino"
    assert conn.trino_config.ca_cert == str(ca_file)
    assert conn.trino_config.verify is True
    assert conn.trino_config.http_scheme == "https"
    conn.close()


@pytest.fixture(scope="module")
def impersonation_certificates(tmp_path_factory):
    import runpy

    directory = tmp_path_factory.mktemp("trino-certificates")
    generator = Path(__file__).resolve().parents[3] / "ci/integration/generate_tls.py"
    runpy.run_path(str(generator))["generate"](directory)
    return directory


@pytest.fixture
def impersonation_https(impersonation_certificates):
    import json
    import ssl
    import threading
    from contextlib import ExitStack
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(impersonation_certificates / "server.crt", impersonation_certificates / "server.key")
    settings = {"mode": "success", "barrier": None, "observe": None, "stalled_socket_closed": threading.Event()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status=200, content=None, headers=None):
            body = b"" if content is None else json.dumps(content).encode()
            self.send_response(status)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def handle_request(self):
            sql = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
            self.server.requests.append((self.command, self.path, sql, dict(self.headers)))
            if self.server is untrusted:
                self.respond(403)
                return
            if settings["observe"] is not None:
                settings["observe"]()
            user = self.headers.get("X-Trino-User")
            mode = settings["mode"]
            stat = {"id": user, "infoUri": trusted.origin + "/query", "stats": {}}
            if self.command == "DELETE":
                self.respond(204)
            elif self.command == "GET":
                if mode == "pagination":
                    self.respond(503)
                else:
                    self.respond(content={**stat, "data": [[user]]})
            elif mode in (401, 403):
                self.respond(mode)
            elif mode == "stall":
                # Bound the peer independently even if the client read timeout is lost.
                self.connection.settimeout(0.75)
                try:
                    if self.rfile.read(1) == b"":
                        settings["stalled_socket_closed"].set()
                except TimeoutError:
                    pass
            elif mode == "spooled":
                self.respond(content={**stat, "data": {"segments": [{"uri": untrusted.origin + "/spool"}]}})
            elif mode == "redirect":
                self.respond(307, headers={"Location": untrusted.origin + "/v1/statement"})
            elif sql.startswith("SELECT 'concurrent'") or mode in ("nextUri", "pagination"):
                if settings["barrier"] is not None:
                    settings["barrier"].wait(4)
                origin = untrusted.origin if mode == "nextUri" else trusted.origin
                self.respond(
                    content={
                        **stat,
                        "nextUri": origin + "/page",
                        "data": [[user]] if mode == "pagination" else [],
                        "columns": [
                            {
                                "name": "value",
                                "type": "varchar",
                                "typeSignature": {"rawType": "varchar", "arguments": [{"kind": "LONG", "value": 128}]},
                            }
                        ],
                    }
                )
            else:
                names, data = (
                    (
                        ["column_name", "data_type", "is_nullable", "column_default", "comment"],
                        ["id", "bigint", "NO", None, "identifier"],
                    )
                    if "information_schema.columns" in sql
                    else (["value"], [user])
                )
                self.respond(
                    content={
                        **stat,
                        "columns": [
                            {
                                "name": name,
                                "type": "varchar",
                                "typeSignature": {"rawType": "varchar", "arguments": [{"kind": "LONG", "value": 128}]},
                            }
                            for name in names
                        ],
                        "data": [data],
                    }
                )

        do_POST = do_GET = do_DELETE = handle_request

    with ExitStack() as stack:

        def listen():
            server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
            server.socket = context.wrap_socket(server.socket, server_side=True)
            server.origin = f"https://localhost:{server.server_port}"
            server.requests = []
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            stack.callback(thread.join, 2)
            stack.callback(server.shutdown)
            return server

        untrusted = listen()
        trusted = listen()
        config = {
            "host": "localhost",
            "port": trusted.server_port,
            "http_scheme": "https",
            "ca_cert": str(impersonation_certificates / "ca.crt"),
            "username": "service",
            "password": "service-pass",
            "catalog": "lake",
            "schema_name": "analytics",
            "timeout_seconds": 6,
            "query_timeout_seconds": 13,
        }
        yield trusted, untrusted, settings, config


def test_impersonation_trino_concurrent_queries_and_metadata(impersonation_https):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from datus_db_core import DbImpersonation

    trusted, untrusted, settings, config = impersonation_https
    connector = TrinoConnector(config)
    engine = connector._ensure_engine()
    settings["barrier"] = Barrier(2)
    observed_state = []
    settings["observe"] = lambda: observed_state.append((connector.user, connector.engine))

    def run(user):
        return connector.execute_query("SELECT 'concurrent'", "list", impersonation=DbImpersonation("user", user))

    try:
        with patch.object(engine, "connect", side_effect=AssertionError("shared pool checkout")) as checkout:
            with ThreadPoolExecutor(max_workers=2) as executor:
                alice = executor.submit(run, "alice")
                bob = executor.submit(run, "bob")
                assert alice.result(timeout=10).sql_return == [{"value": "alice"}]
                assert bob.result(timeout=10).sql_return == [{"value": "bob"}]

            with connector.impersonation_scope(DbImpersonation("user", "alice")):
                assert connector.get_catalogs() == ["alice"]
                assert connector.get_schemas() == ["alice"]
                assert connector.get_tables() == ["lake.analytics.alice"]
                assert connector.get_views() == ["lake.analytics.alice"]
                assert connector.get_schema(table_name="t") == [
                    {
                        "cid": 0,
                        "name": "id",
                        "type": "bigint",
                        "nullable": False,
                        "default_value": None,
                        "pk": False,
                        "comment": "identifier",
                    }
                ]
            checkout.assert_not_called()
        assert connector.user == "service"
        assert connector.engine is engine
        assert untrusted.requests == []
        assert len(trusted.requests) == 9
        assert observed_state == [("service", engine)] * 9
        assert sorted((method, headers["X-Trino-User"]) for method, _, sql, headers in trusted.requests[:4]) == [
            ("GET", "alice"),
            ("GET", "bob"),
            ("POST", "alice"),
            ("POST", "bob"),
        ]
        assert [headers["X-Trino-User"] for _, _, _, headers in trusted.requests[4:]] == ["alice"] * 5
        for _, _, _, headers in trusted.requests:
            assert headers["Authorization"] == "Basic c2VydmljZTpzZXJ2aWNlLXBhc3M="
            assert headers["X-Trino-Catalog"] == "lake"
            assert headers["X-Trino-Schema"] == "analytics"
            assert headers["X-Trino-Session"] == "query_max_run_time=13s"
    finally:
        connector.close()


def test_impersonated_sample_rows_use_scoped_connection(impersonation_https):
    from datus_db_core import DbImpersonation

    trusted, _, _, config = impersonation_https
    connector = TrinoConnector(config)
    try:
        with (
            patch.object(connector, "_inspector", side_effect=AssertionError("shared inspector")),
            patch.object(connector, "_ensure_engine", side_effect=AssertionError("shared engine")),
            connector.impersonation_scope(DbImpersonation("user", "alice")),
        ):
            samples = connector.get_sample_rows(["lake.analytics.events"], 2, "lake", schema_name="analytics")
        assert [sample["sample_rows"] for sample in samples] == ["value\nalice\n"]
        assert [(method, sql, headers["X-Trino-User"]) for method, _, sql, headers in trusted.requests] == [
            ("POST", 'SELECT * FROM "lake"."analytics"."events" LIMIT 2', "alice")
        ]
    finally:
        connector.close()


@pytest.mark.parametrize("mode", [401, 403, "redirect", "nextUri", "pagination", "wrong-ca", "spooled"])
def test_impersonation_trino_fails_closed(impersonation_https, impersonation_certificates, mode):
    from datus_db_core import DbImpersonation

    trusted, untrusted, settings, config = impersonation_https
    settings["mode"] = mode
    if mode == "wrong-ca":
        config["ca_cert"] = str(impersonation_certificates / "wrong-ca.crt")
    connector = TrinoConnector(config)
    try:
        result = connector.execute_query("SELECT 42", impersonation=DbImpersonation("user", "alice"))
        assert not result.success
        expected = {
            401: "401",
            403: "403",
            "redirect": "origin",
            "nextUri": "origin",
            "pagination": "503",
            "wrong-ca": "CERTIFICATE_VERIFY_FAILED",
            "spooled": "direct coordinator results",
        }
        assert expected[mode].lower() in result.error.lower()
        assert untrusted.requests == []
        assert [(method, path, sql) for method, path, sql, _ in trusted.requests] == {
            "wrong-ca": [],
            "pagination": [("POST", "/v1/statement", "SELECT 42"), ("GET", "/page", ""), ("DELETE", "/page", "")],
        }.get(mode, [("POST", "/v1/statement", "SELECT 42")])
        assert [headers["X-Trino-User"] for _, _, _, headers in trusted.requests] == ["alice"] * len(trusted.requests)
        assert connector.engine is None
    finally:
        connector.close()


def test_impersonation_trino_per_query_timeout_uses_request_header(impersonation_https):
    from datus_db_core import DbImpersonation

    trusted, _, _, config = impersonation_https
    connector = TrinoConnector(config)
    try:
        with connector.impersonation_scope(DbImpersonation("user", "alice")):
            assert connector.execute_query("SELECT 42", "list", query_timeout_seconds=4).sql_return == [
                {"value": "alice"}
            ]
            assert connector.execute_query("SELECT 42", "list").sql_return == [{"value": "alice"}]
        assert [(method, sql, headers["X-Trino-Session"]) for method, _, sql, headers in trusted.requests] == [
            ("POST", "SELECT 42", "query_max_run_time=4s"),
            ("POST", "SELECT 42", "query_max_run_time=13s"),
        ]
    finally:
        connector.close()


def test_impersonated_trino_read_timeout_closes_connection_and_allows_explicit_recovery(impersonation_https):
    import time

    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import NullPool

    from datus_db_core import DbImpersonation

    trusted, untrusted, settings, config = impersonation_https
    connector = TrinoConnector(config)
    # The config accepts whole seconds. Use the driver's fractional timeout for this test.
    connector._connect_args["request_timeout"] = 0.1
    settings["mode"] = "stall"
    engines, closed, disposed = [], [], []

    def track_engine(*args, **kwargs):
        engine = create_engine(*args, **kwargs)
        assert isinstance(engine.pool, NullPool)
        engines.append(engine)
        event.listen(engine, "close", lambda *_: closed.append(engine))
        event.listen(engine, "engine_disposed", disposed.append)
        return engine

    try:
        with patch("datus_trino.connector.create_engine", side_effect=track_engine):
            started = time.monotonic()
            result = connector.execute_query("SELECT 42", impersonation=DbImpersonation("user", "alice"))
            assert time.monotonic() - started < 0.75
            assert not result.success
            assert "read timed out" in result.error.lower()
            assert settings["stalled_socket_closed"].wait(0.75)
            assert len(engines) == 1
            assert closed == disposed == engines
            assert [(method, sql) for method, _, sql, _ in trusted.requests] == [("POST", "SELECT 42")]

            settings["mode"] = "success"
            recovery = connector.execute_query("SELECT 1", "list", impersonation=DbImpersonation("user", "bob"))
            assert recovery.success, recovery.error
            assert recovery.sql_return == [{"value": "bob"}]
            assert len(engines) == 2
            assert closed == disposed == engines
        assert [(method, sql, headers["X-Trino-User"]) for method, _, sql, headers in trusted.requests] == [
            ("POST", "SELECT 42", "alice"),
            ("POST", "SELECT 1", "bob"),
        ]
        assert untrusted.requests == []
        assert connector.engine is None
    finally:
        connector.close()
