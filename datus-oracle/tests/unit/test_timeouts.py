from types import SimpleNamespace
from unittest.mock import Mock, patch

import oracledb
import pytest

from datus_db_core import DatusDbException
from datus_oracle import OracleConnector

EASY_CONNECT_DSN = "db.example.com:1521/FREEPDB1?transport_connect_timeout=9&retry_count=20&retry_delay=3"
DESCRIPTOR_DSN = (
    "(DESCRIPTION=(TRANSPORT_CONNECT_TIMEOUT=9)(RETRY_COUNT=20)(RETRY_DELAY=3)"
    "(ADDRESS=(PROTOCOL=TCP)(HOST=db.example.com)(PORT=1521))"
    "(CONNECT_DATA=(SERVICE_NAME=FREEPDB1)))"
)
LEGACY_DSN_OVERRIDES = tuple(int(part) for part in oracledb.__version__.split(".")[:2]) < (2, 3)


def test_timeout_reaches_actual_driver():
    connector = OracleConnector({"username": "test", "service_name": "FREEPDB1", "timeout_seconds": 7})
    try:
        engine = connector._ensure_engine()
        with patch("oracledb.connect", side_effect=RuntimeError("DBAPI boundary")) as connect:
            with pytest.raises(RuntimeError, match="DBAPI boundary"):
                engine.pool._creator()
        for key, value in {"tcp_connect_timeout": 7}.items():
            assert connect.call_args.kwargs.get(key) == value
    finally:
        connector.close()


@pytest.mark.skipif(LEGACY_DSN_OVERRIDES, reason="Driver cannot update parsed descriptors before 2.3")
@pytest.mark.parametrize("dsn", [EASY_CONNECT_DSN, DESCRIPTOR_DSN, "prod_alias"])
def test_dsn_cannot_override_connection_timeout_or_retry_count(dsn, tmp_path, monkeypatch):
    (tmp_path / "tnsnames.ora").write_text(f"prod_alias = {DESCRIPTOR_DSN}\n", encoding="utf-8")
    monkeypatch.setattr(oracledb.defaults, "config_dir", str(tmp_path))
    connector = OracleConnector({"username": "test", "password": "p%40ss", "dsn": dsn, "timeout_seconds": 1})
    try:
        engine = connector._ensure_engine()
        with patch("oracledb.connect", side_effect=RuntimeError("DBAPI boundary")) as connect:
            with pytest.raises(RuntimeError, match="DBAPI boundary"):
                engine.pool._creator()

        driver_args = connect.call_args.kwargs
        assert driver_args.get("dsn") is None
        assert driver_args["user"] == "test"
        assert driver_args["password"] == "p%40ss"
        params = driver_args["params"]
        assert (params.host, params.port, params.service_name) == ("db.example.com", 1521, "FREEPDB1")
        assert (params.tcp_connect_timeout, params.retry_count, params.retry_delay) == (1, 0, 3)
    finally:
        connector.close()


def test_dsn_without_timeout_options_uses_configured_driver_timeout():
    connector = OracleConnector({"username": "test", "dsn": "db.example.com:1521/FREEPDB1", "timeout_seconds": 7})
    try:
        engine = connector._ensure_engine()
        with patch("oracledb.connect", side_effect=RuntimeError("DBAPI boundary")) as connect:
            with pytest.raises(RuntimeError, match="DBAPI boundary"):
                engine.pool._creator()

        driver_args = connect.call_args.kwargs
        assert driver_args.get("dsn") is None
        params = driver_args["params"]
        assert (params.host, params.service_name, params.tcp_connect_timeout, params.retry_count) == (
            "db.example.com",
            "FREEPDB1",
            7,
            0,
        )
    finally:
        connector.close()


@pytest.mark.skipif(not LEGACY_DSN_OVERRIDES, reason="Driver can update parsed descriptors from 2.3")
def test_legacy_driver_rejects_conflicting_dsn_options_before_connect():
    connector = OracleConnector({"username": "test", "dsn": EASY_CONNECT_DSN, "timeout_seconds": 1})
    try:
        engine = connector._ensure_engine()
        with patch("oracledb.connect") as connect:
            with pytest.raises(DatusDbException, match="Remove the conflicting DSN settings"):
                engine.pool._creator()
        connect.assert_not_called()
    finally:
        connector.close()


@pytest.mark.parametrize("field", ["timeout_seconds", "call_timeout_seconds"])
@pytest.mark.parametrize("value", [0, -1])
def test_timeout_cannot_disable_bound(field, value):
    from pydantic import ValidationError

    from datus_oracle import OracleConfig

    with pytest.raises(ValidationError):
        OracleConfig(**{"username": "test", "service_name": "FREEPDB1"}, **{field: value})


@pytest.mark.parametrize("override, milliseconds", [(None, 7000), (3, 3000)])
def test_call_timeout_is_set_before_initialization_and_on_replacements(override, milliseconds):
    connector = OracleConnector(
        {"username": "test", "service_name": "FREEPDB1", "timeout_seconds": 7, "call_timeout_seconds": override}
    )
    try:
        engine = connector._ensure_engine()
        observed = []
        with patch.object(
            engine.dialect,
            "initialize",
            side_effect=lambda conn: observed.append(conn.connection.dbapi_connection.call_timeout),
        ):
            for _ in range(2):
                connection = Mock()
                engine.pool.dispatch.connect(connection, None)
                assert connection.call_timeout == milliseconds
        assert observed == [milliseconds]
    finally:
        connector.close()


@pytest.mark.parametrize(
    "reason, invalidated",
    [
        ("DPY-4024: timeout", True),
        ("DPI-1067: timeout", True),
        ("DPI-1080: connection closed", True),
        ("ORA-00900: invalid SQL statement", False),
    ],
)
def test_oracle_timeout_error_invalidates_connection(reason, invalidated):
    connector = OracleConnector({"username": "test", "service_name": "FREEPDB1"})
    try:
        engine = connector._ensure_engine()
        context = SimpleNamespace(original_exception=Exception(reason), is_disconnect=False)
        for handler in engine.dialect.dispatch.handle_error:
            handler(context)
        assert context.is_disconnect is invalidated
    finally:
        connector.close()
