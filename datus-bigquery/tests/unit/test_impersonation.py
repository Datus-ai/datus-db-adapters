import base64
import json
import logging
import runpy
import ssl
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import pytest
from google.auth import impersonated_credentials
from google.auth.exceptions import RefreshError
from google.cloud.bigquery import dbapi
from requests import Response, Session
from requests.adapters import HTTPAdapter
from sqlalchemy import create_engine, event
from sqlalchemy.pool import NullPool

from datus_bigquery import BigQueryConnector
from datus_bigquery.timeouts import BoundedBigQueryClient
from datus_db_core import DatusDbException, DbImpersonation, ErrorCode, get_active_impersonation, impersonation_scope

TARGET = "reader@my-project.iam.gserviceaccount.com"
IDENTITY = DbImpersonation("service_account", TARGET)
SOURCE = {"type": "service_account", "client_email": "source@my-project.iam.gserviceaccount.com"}
TOKEN_URI = "https://oauth2.googleapis.com/token"
SECRET = "synthetic-secret-must-never-escape"


@pytest.fixture
def connector():
    with closing(
        BigQueryConnector(
            {
                "project": "my-project",
                "dataset": "sales",
                "credentials_info": SOURCE,
                "timeout_seconds": 7,
                "query_timeout_seconds": 11,
            }
        )
    ) as conn:
        yield conn


@pytest.fixture
def transport(monkeypatch):
    """Keep both credential refreshes, the dialect, and the DBAPI real."""
    signer = Mock(key_id="test-key")
    signer.sign.return_value = b"signature"
    monkeypatch.setattr("google.auth.crypt.RSASigner.from_service_account_info", Mock(return_value=signer))
    calls = []
    failures = {}
    real_send = HTTPAdapter.send

    def send(self, request, **kwargs):
        url = urlsplit(request.url)
        calls.append((url, request, kwargs))
        response = Response()
        response.request = request
        response.url = request.url
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        if url.hostname in failures and url.path != "/redirected":
            failure = failures[url.hostname]
            if callable(failure):
                return failure(real_send, self, request, kwargs)
            if isinstance(failure, dict):
                data = failure
            else:
                response.status_code = failure
                if failure == 302:
                    response.headers["Location"] = "/redirected"
                data = {"accessToken": SECRET, "error": {"message": SECRET, "code": failure}}
        elif url.hostname == "oauth2.googleapis.com":
            data = {"access_token": "source-token", "expires_in": 3600}
        elif url.hostname == "iamcredentials.googleapis.com":
            data = {"accessToken": "target-token", "expireTime": "2099-01-01T00:00:00Z"}
        elif url.path.endswith("/datasets"):
            data = {
                "datasets": [
                    {"datasetReference": {"projectId": "other-project", "datasetId": name}}
                    for name in ("sales", "INFORMATION_SCHEMA")
                ]
            }
        elif url.path.endswith("/queries"):
            data = {
                "jobComplete": True,
                "jobReference": {"projectId": "my-project", "jobId": "test"},
                "schema": {"fields": [{"name": "table_name", "type": "STRING"}]},
                "totalRows": "1",
                "rows": [{"f": [{"v": "orders"}]}],
            }
        else:
            pytest.fail(f"Unexpected request to {url.hostname}{url.path}")
        response._content = json.dumps(data).encode()
        response._content_consumed = True
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    return calls, failures


def test_impersonation_never_uses_shared_engine_or_streaming(connector):
    assert connector.supports_impersonation is True
    with impersonation_scope(IDENTITY), patch("google.auth.default") as adc:
        assert connector.supports_streaming_read is False
        with pytest.raises(DatusDbException, match="Impersonation cannot use the shared engine") as error:
            connector._get_engine("my-project")
        assert error.value.code == ErrorCode.DB_EXECUTION_ERROR
        adc.assert_not_called()


@pytest.mark.parametrize("field", ["credentials_path", "credentials_info", "credentials_base64"])
def test_source_scopes_and_isolated_dbapi(field, tmp_path, transport):
    info = {**SOURCE, "token_uri": TOKEN_URI, "universe_domain": "googleapis.com"}
    path = tmp_path / "account.json"
    path.write_text(json.dumps(info))
    values = {
        "credentials_path": str(path),
        "credentials_info": info,
        "credentials_base64": base64.b64encode(path.read_bytes()).decode(),
    }
    config = {"project": "my-project", "billing_project_id": "billing-project", field: values[field]}
    disposed = []
    with (
        closing(BigQueryConnector(config)) as connector,
        patch("datus_bigquery.connector.create_engine", wraps=create_engine) as create,
        patch.object(dbapi, "connect", wraps=dbapi.connect) as connect,
        patch.object(BoundedBigQueryClient, "_ensure_bqstorage_client") as storage,
        patch.object(BoundedBigQueryClient, "close", autospec=True, side_effect=BoundedBigQueryClient.close) as close,
        connector.impersonated_session(IDENTITY),
    ):
        with connector._conn("other-project", "analytics") as conn:
            event.listen(conn.engine, "engine_disposed", disposed.append)
            client = conn.connection.driver_connection._client
            assert isinstance(client, BoundedBigQueryClient)
            assert client.project == "billing-project"
            assert str(client.default_query_job_config.default_dataset) == "other-project.analytics"
            assert client.default_query_job_config.use_query_cache is None
            assert client._credentials._source_credentials.scopes == ["https://www.googleapis.com/auth/iam"]
            assert isinstance(conn.engine.pool, NullPool)
            assert create.call_args.kwargs == {
                "poolclass": NullPool,
                "connect_args": {"client": client, "prefer_bqstorage_client": False},
            }
            connect.assert_called_once_with(client=client, prefer_bqstorage_client=False)
            storage.assert_not_called()
            with pytest.raises(DatusDbException, match="read-only"):
                conn.exec_driver_sql("EXPLAIN SELECT 1")
        assert disposed == [conn.engine]
        close.assert_called_once_with(client)
        assert connector._engines == {}
        assert transport[0] == []


def test_metadata_and_query_share_only_request_credentials(connector, transport):
    calls, _ = transport
    with connector.impersonated_session(IDENTITY):
        assert get_active_impersonation() == IDENTITY
        assert connector.get_databases("other-project") == ["sales"]
        assert connector.get_tables("other-project", "sales") == ["orders"]
        result = connector.execute_query("SELECT * FROM orders LIMIT 1", "arrow")
        assert result.success, result.error
        assert result.sql_return.to_pylist() == [{"table_name": "orders"}]
    assert get_active_impersonation() is None
    assert [url.hostname for url, _, _ in calls] == [
        "oauth2.googleapis.com",
        "iamcredentials.googleapis.com",
        *(["bigquery.googleapis.com"] * 3),
    ]
    assert calls[0][1].url == TOKEN_URI
    assert calls[1][0].path.endswith(f"/serviceAccounts/{TARGET}:generateAccessToken")
    assert calls[1][1].headers["Authorization"] == "Bearer source-token"
    payload = json.loads(calls[1][1].body)
    assert payload["scope"] == ["https://www.googleapis.com/auth/bigquery"]
    assert payload["lifetime"] == "3600s"
    assert calls[2][0].path.endswith("/projects/other-project/datasets")
    assert calls[3][0].path.endswith("/projects/other-project/queries")
    assert "INFORMATION_SCHEMA.TABLES" in json.loads(calls[3][1].body)["query"]
    assert json.loads(calls[4][1].body).get("useQueryCache") is None
    for _, request, options in calls:
        assert options["timeout"] == 7
        assert options["verify"] is True
    assert all(request.headers["Authorization"] == "Bearer target-token" for _, request, _ in calls[2:])
    with connector.impersonated_session(IDENTITY):
        assert connector.get_databases("other-project", include_sys=True) == ["sales", "INFORMATION_SCHEMA"]
    assert len(calls) == 8


def test_credential_scope_isolation_and_cleanup_on_error(connector, transport):
    other = DbImpersonation("service_account", "second@my-project.iam.gserviceaccount.com")
    with pytest.raises(RuntimeError, match="cancelled"), connector.impersonated_session(IDENTITY):
        with connector._conn() as first:
            client = first.connection.driver_connection._client
            assert int(client.default_query_job_config.job_timeout_ms) == 11000
        with impersonation_scope(other), connector._conn() as second:
            assert second.connection.driver_connection._client._credentials.service_account_email == other.target
        with connector._conn() as third:
            next_client = third.connection.driver_connection._client
            assert next_client is not client
            assert next_client._credentials is client._credentials
        raise RuntimeError("cancelled")
    assert get_active_impersonation() is None
    with impersonation_scope(IDENTITY), connector._conn() as fresh:
        assert fresh.connection.driver_connection._client._credentials is not client._credentials


@pytest.mark.parametrize(
    "config",
    [
        {},
        {"credentials_base64": "not-json"},
        {"credentials_info": {**SOURCE, "type": "authorized_user"}},
        {"credentials_info": {**SOURCE, "client_email": " "}},
        {"credentials_info": {**SOURCE, "client_email": TARGET.upper()}},
        {"credentials_info": {**SOURCE, "token_uri": "https://untrusted.example/token"}},
        {"credentials_info": {**SOURCE, "token_uri": None}},
        {"credentials_info": {**SOURCE, "universe_domain": "untrusted.example"}},
    ],
)
def test_rejects_invalid_source_before_authentication(config, transport):
    with (
        closing(BigQueryConnector({"project": "my-project", **config})) as connector,
        patch("google.auth.default", side_effect=lambda **kw: pytest.fail("Unexpected ADC fallback")) as adc,
        patch(
            "google.oauth2.service_account.Credentials.from_service_account_info",
            side_effect=lambda *a, **kw: pytest.fail("Invalid source reached Google Auth"),
        ),
        impersonation_scope(IDENTITY),
        pytest.raises(DatusDbException) as error,
    ):
        connector.get_databases()
    assert error.value.code in {ErrorCode.DB_CONNECTION_FAILED, ErrorCode.COMMON_INVALID_PARAMETER}
    adc.assert_not_called()
    assert transport[0] == []


@pytest.mark.parametrize("host", ["oauth2.googleapis.com", "iamcredentials.googleapis.com", "bigquery.googleapis.com"])
def test_redirects_never_replayed(connector, transport, host):
    calls, failures = transport
    failures[host] = 302
    reason = "redirect blocked" if host == "bigquery.googleapis.com" else "credential refresh failed"
    with connector.impersonation_scope(IDENTITY), pytest.raises(DatusDbException, match=reason) as error:
        connector.get_databases()
    assert error.value.code == ErrorCode.DB_CONNECTION_FAILED
    assert calls[-1][0].hostname == host
    assert sum(url.hostname == host for url, _, _ in calls) == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://bigquery.googleapis.com/",
        "https://bigquery.googleapis.com:444/",
        "https://bigquery.googleapis.com.example/",
        "https://user@bigquery.googleapis.com/",
    ],
)
def test_rejects_untrusted_origin(connector, transport, url):
    with connector.impersonation_scope(IDENTITY), connector._conn() as conn:
        http = conn.connection.driver_connection._client._http
        with pytest.raises(DatusDbException):
            http.get(url)
        with pytest.raises(DatusDbException):
            http._auth_request(url=url)
    assert all(item[0].hostname in {"iamcredentials.googleapis.com", "oauth2.googleapis.com"} for item in transport[0])


@pytest.mark.parametrize(
    "failure",
    [
        "oauth2.googleapis.com",
        "iamcredentials.googleapis.com",
        "refresh",
        "before_request",
        "malformed_token",
        "source",
        "sdk",
    ],
)
def test_auth_failures_are_sanitized(connector, transport, caplog, monkeypatch, failure):
    caplog.set_level(logging.DEBUG)
    _, failures = transport

    def fail(*args, **kwargs):
        raise RefreshError("token exchange failed", {"accessToken": SECRET})

    if failure in {"refresh", "before_request"}:
        monkeypatch.setattr(impersonated_credentials.Credentials, failure, fail)
    elif failure == "malformed_token":
        failures["iamcredentials.googleapis.com"] = {
            "accessToken": SECRET + "\ninvalid",
            "expireTime": "2099-01-01T00:00:00Z",
        }
    elif failure == "sdk":
        monkeypatch.setattr(BoundedBigQueryClient, "query_and_wait", fail)
        monkeypatch.setattr(BoundedBigQueryClient, "list_datasets", fail)
    elif failure == "source":
        monkeypatch.setattr("google.oauth2.service_account.Credentials.from_service_account_info", fail)
    else:
        failures[failure] = 403
    result = connector.execute_query("SELECT 1", impersonation=IDENTITY)
    assert not result.success
    assert SECRET not in result.error
    with connector.impersonation_scope(IDENTITY), pytest.raises(DatusDbException) as error:
        connector.get_databases()
    assert error.value.code == ErrorCode.DB_CONNECTION_FAILED
    assert SECRET not in "".join(traceback.format_exception(error.value))
    assert SECRET not in caplog.text
    assert SECRET not in repr([record.__dict__ for record in caplog.records])


def test_engine_setup_failure_closes_impersonated_client(connector, transport):
    def fail(*args, **kwargs):
        raise RuntimeError("engine setup failed")

    with (
        connector.impersonation_scope(IDENTITY),
        patch("datus_bigquery.connector.create_engine", side_effect=fail),
        patch.object(BoundedBigQueryClient, "close", autospec=True, side_effect=BoundedBigQueryClient.close) as close,
        pytest.raises(RuntimeError, match="engine setup failed"),
        connector._conn(),
    ):
        pytest.fail("Connection unexpectedly succeeded")
    close.assert_called_once()
    assert connector._engines == {}


def test_raw_bytes_reach_bigquery_unchanged(connector, transport):
    sql = """(SELECT BR'''a;b''' AS note) UNION ALL SELECT rb'a;b'"""
    result = connector.execute_query(sql, impersonation=IDENTITY)
    assert result.success, result.error
    assert json.loads(transport[0][-1][1].body)["query"] == sql


@pytest.mark.parametrize("status,code", [(401, ErrorCode.DB_CONNECTION_FAILED), (403, ErrorCode.DB_PERMISSION_DENIED)])
@pytest.mark.parametrize("operation", ["execute_query", "get_databases"])
def test_bigquery_rejections_are_sanitized_before_sdk(connector, transport, caplog, status, code, operation):
    calls, failures = transport
    failures["bigquery.googleapis.com"] = status
    caplog.set_level(logging.DEBUG)
    safe = DatusDbException(code, message=f"BigQuery request rejected (HTTP {status})")
    with (
        connector.impersonation_scope(IDENTITY),
        patch.object(Response, "close", autospec=True, side_effect=Response.close) as close,
    ):
        if operation == "execute_query":
            result = connector.execute_query("SELECT 1")
            assert not result.success
            assert result.error == str(safe)
        else:
            with pytest.raises(DatusDbException) as error:
                connector.get_databases()
            assert error.value.code == code
            assert str(error.value) == str(safe)
            assert SECRET not in "".join(traceback.format_exception(error.value))
    assert SECRET not in caplog.text
    assert SECRET not in repr([record.__dict__ for record in caplog.records])
    assert [url.hostname for url, _, _ in calls] == [
        "oauth2.googleapis.com",
        "iamcredentials.googleapis.com",
        "bigquery.googleapis.com",
    ]
    assert [call.args[0].status_code for call in close.call_args_list] == [200, 200, status]


@pytest.mark.parametrize(
    "overrides",
    [
        {"accessToken": ""},
        {"accessToken": None},
        {"accessToken": "a b"},
        {"accessToken": "a\x7f"},
        {"accessToken": "é"},
        {"accessToken": 123},
        {"expireTime": "2001-01-01T00:00:00Z"},
        {"expireTime": "2099-01-01T00:00:00"},
        {"expireTime": "2099-01-01 00:00:00Z"},
        {"expireTime": "2099-01-01T00:00:00.1234567890Z"},
        {"expireTime": "2099-01-01T00:00:00+00:60"},
        {"expireTime": "2099-02-29T00:00:00Z"},
    ],
)
def test_invalid_iam_success_never_reaches_bigquery(connector, transport, overrides, caplog):
    caplog.set_level(logging.DEBUG)
    calls, failures = transport
    failures["iamcredentials.googleapis.com"] = {
        "accessToken": SECRET,
        "expireTime": "2099-01-01T00:00:00Z",
        "detail": SECRET,
        **overrides,
    }
    with (
        connector.impersonation_scope(IDENTITY),
        pytest.raises(DatusDbException, match="credential refresh failed") as error,
    ):
        connector.get_databases()
    assert error.value.code == ErrorCode.DB_CONNECTION_FAILED
    assert SECRET not in "".join(traceback.format_exception(error.value))
    assert SECRET not in repr([record.__dict__ for record in caplog.records])
    assert [url.hostname for url, _, _ in calls] == ["oauth2.googleapis.com", "iamcredentials.googleapis.com"]


@pytest.mark.parametrize(
    "expiry",
    [
        "2099-01-01T00:00:00.123Z",
        "2099-01-01T00:00:00.123456Z",
        "2099-01-01T00:00:00.123456789Z",
        "2099-01-01T05:30:00.1+05:30",
        "2098-12-31T20:00:00-04:00",
    ],
)
def test_iam_expiry_is_normalized_for_google_auth(connector, transport, expiry):
    calls, failures = transport
    failures["iamcredentials.googleapis.com"] = {"accessToken": "valid-token", "expireTime": expiry}
    with connector.impersonation_scope(IDENTITY), connector._conn() as conn:
        client = conn.connection.driver_connection._client
        assert [item.dataset_id for item in client.list_datasets()] == ["sales", "INFORMATION_SCHEMA"]
        assert client._credentials.expiry == datetime(2099, 1, 1)
    assert calls[-1][1].headers["Authorization"] == "Bearer valid-token"


@pytest.mark.parametrize("fraction", ["6", "500000001"])
def test_iam_subsecond_remaining_lifetime_is_not_lost(transport, fraction):
    from datus_bigquery.timeouts import _TokenRequest

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2099, 1, 1, microsecond=500000, tzinfo=UTC)

    transport[1]["iamcredentials.googleapis.com"] = {
        "accessToken": "valid-token",
        "expireTime": f"2099-01-01T00:00:00.{fraction}Z",
    }
    request = _TokenRequest(1)
    with closing(request.session), patch("datus_bigquery.timeouts.datetime", Clock):
        response = request(
            "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/test:generateAccessToken"
        )
    assert json.loads(response.data)["expireTime"] == "2099-01-01T00:00:01Z"


@pytest.mark.parametrize("host", ["oauth2.googleapis.com", "iamcredentials.googleapis.com"])
def test_stalled_refresh_closes_sessions_and_recovers(host, transport, tmp_path):
    calls, failures = transport
    closed = Event()

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            # The peer's independent deadline bounds a lost client timeout.
            if self.connection.recv(1) == b"":
                closed.set()

    generator = Path(__file__).resolve().parents[3] / "ci/integration/generate_tls.py"
    runpy.run_path(str(generator))["generate"](tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "server.crt", tmp_path / "server.key")
    config = {"project": "my-project", "credentials_info": SOURCE, "timeout_seconds": 1}
    with (
        closing(BigQueryConnector(config)) as connector,
        HTTPServer(("127.0.0.1", 0), Handler) as peer,
        ThreadPoolExecutor(max_workers=1) as worker,
        patch.object(Session, "close", autospec=True, side_effect=Session.close) as close,
    ):
        peer.timeout = 5
        peer.socket = context.wrap_socket(peer.socket, server_side=True)

        def stall(real_send, adapter, request, options):
            # Route just this exchange to a verified TLS peer at the adapter boundary.
            request.url = f"https://localhost:{peer.server_port}/token"
            return real_send(adapter, request, **{**options, "verify": str(tmp_path / "ca.crt")})

        failures[host] = stall
        pending = worker.submit(peer.handle_request)
        with connector.impersonation_scope(IDENTITY), pytest.raises(DatusDbException) as error:
            connector.get_databases()
        pending.result(timeout=6)
        assert closed.is_set()
        assert [options["timeout"] for url, _, options in calls if url.hostname == host] == [1]
        assert len({call.args[0] for call in close.call_args_list}) == 2
        assert error.value.code == ErrorCode.DB_EXECUTION_TIMEOUT
        assert "BigQuery credential refresh timed out" in str(error.value)
        assert all(url.hostname != "bigquery.googleapis.com" for url, _, _ in calls)
        failures.clear()
        result = connector.execute_query("SELECT 1", "list", impersonation=IDENTITY)
        assert result.success, result.error
        assert result.sql_return == [{"table_name": "orders"}]


@pytest.mark.parametrize("typed", [True, False])
def test_refresh_timeout_classification_is_preserved_without_payload(connector, transport, typed):
    def fail(*args):
        if typed:
            raise DatusDbException(ErrorCode.DB_EXECUTION_TIMEOUT, message=SECRET)
        raise TimeoutError(SECRET)

    transport[1]["iamcredentials.googleapis.com"] = fail
    with connector.impersonation_scope(IDENTITY), pytest.raises(DatusDbException) as error:
        connector.test_connection()
    assert error.value.code == ErrorCode.DB_EXECUTION_TIMEOUT
    assert "BigQuery credential refresh timed out" in str(error.value)
    assert SECRET not in "".join(traceback.format_exception(error.value))
