from dataclasses import FrozenInstanceError

import pytest

from datus_db_core import DatusDbException


@pytest.mark.parametrize(
    "dialect",
    [
        "mysql",
        "doris",
        "tidb",
        "postgresql",
        "clickhouse",
        "snowflake",
        "duckdb",
        "sqlite",
        "hive",
        "spark",
        "redshift",
        "oracle",
        "athena",
        "bigquery",
        "mssql",
        "hana",
        "databricks",
        "mongodb",
        "greenplum",
        "hologres",
        "dws",
        "gaussdb",
        "clickzetta",
        "maxcompute",
        "",
        "unknown",
    ],
)
def test_impersonation_rejects_every_other_dialect(dialect):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    with pytest.raises(DatusDbException, match="does not support impersonation"):
        validate_impersonation_target(dialect, DbImpersonation("user", "alice"))


@pytest.mark.parametrize("dialect", ["trino", "starrocks"])
@pytest.mark.parametrize("target", ["", " ", "alice\x00", "alice\r", "alice\n", "alice\t", "a\x1fb", "a\x7fb", "*"])
def test_impersonation_rejects_empty_control_and_wildcard(dialect, target):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    with pytest.raises(DatusDbException, match="impersonation target"):
        validate_impersonation_target(dialect, DbImpersonation("user", target))


@pytest.mark.parametrize(
    "target", ["a.b", "'alice'", 'a"b', "a b", "@host", "a@", "a@b@c", "a@b c", "a@b'c", "a@b\\c", "a@*", "a@host/path"]
)
def test_impersonation_rejects_invalid_starrocks_identity(target):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    with pytest.raises(DatusDbException, match="impersonation target"):
        validate_impersonation_target("starrocks", DbImpersonation("user", target))


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("alice", ("alice", "%")),
        ("A_12@%.example.com", ("A_12", "%.example.com")),
        ("alice@127.0.0.1", ("alice", "127.0.0.1")),
    ],
)
def test_impersonation_parses_starrocks_identity(target, expected):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    assert validate_impersonation_target("starrocks", DbImpersonation("user", target)) == expected


@pytest.mark.parametrize("target", ["alice", "alice+team@example.com"])
def test_impersonation_accepts_trino_user_and_email(target):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    validate_impersonation_target("trino", DbImpersonation("user", target))


@pytest.mark.parametrize("target", [" alice", "alice ", "a b", "alice☃", "a*b"])
def test_impersonation_rejects_invalid_trino_header_value(target):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    with pytest.raises(DatusDbException, match="impersonation target"):
        validate_impersonation_target("trino", DbImpersonation("user", target))


def test_impersonation_rejects_non_user_mode_and_is_immutable():
    from datus_db_core import DbImpersonation, validate_impersonation_target

    impersonation = DbImpersonation("role", "alice")
    with pytest.raises(DatusDbException, match="impersonation mode"):
        validate_impersonation_target("trino", impersonation)
    with pytest.raises(FrozenInstanceError):
        impersonation.target = "bob"


def test_impersonation_scope_restores_outer_identity_after_error():
    from datus_db_core import DbImpersonation, get_active_impersonation, impersonation_scope

    alice = DbImpersonation("user", "alice")
    bob = DbImpersonation("user", "bob")
    assert get_active_impersonation() is None
    with impersonation_scope(alice):
        assert get_active_impersonation() == alice
        with pytest.raises(RuntimeError, match="cancelled"), impersonation_scope(bob):
            assert get_active_impersonation() == bob
            raise RuntimeError("cancelled")
        assert get_active_impersonation() == alice
        with impersonation_scope(None):
            assert get_active_impersonation() is None
    assert get_active_impersonation() is None
