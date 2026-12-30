from dataclasses import FrozenInstanceError

import pytest

from datus_db_core import DatusDbException


@pytest.mark.parametrize(
    "dialect",
    [
        "mysql",
        "doris",
        "tidb",
        "snowflake",
        "duckdb",
        "sqlite",
        "hive",
        "spark",
        "redshift",
        "oracle",
        "athena",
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
    "target", [".ab", "'alice'", 'a"b', "a b", "@host", "a@", "a@b@c", "a@b c", "a@b'c", "a@b\\c", "a@*", "a@host/path"]
)
def test_impersonation_rejects_invalid_starrocks_identity(target):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    with pytest.raises(DatusDbException, match="impersonation target"):
        validate_impersonation_target("starrocks", DbImpersonation("user", target))


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("alice", ("alice", "%")),
        ("alice.wang", ("alice.wang", "%")),
        ("sales.east.reader@192.%", ("sales.east.reader", "192.%")),
        ("A_12@%.example.com", ("A_12", "%.example.com")),
        ("alice@127.0.0.1", ("alice", "127.0.0.1")),
    ],
)
def test_impersonation_parses_starrocks_identity(target, expected):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    assert validate_impersonation_target("starrocks", DbImpersonation("user", target)) == expected


@pytest.mark.parametrize("target", ["alice", "alice.wang", "alice+team@example.com"])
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


@pytest.mark.parametrize(
    ("dialect", "target"),
    [
        ("postgresql", 'Reader "A"'),
        ("postgresql", "warehouse.reader"),
        ("postgres", "数" * 21),
        ("postgresql", "a" * 63),
        ("clickhouse", "Reader-A.+@%/"),
    ],
)
def test_role_impersonation_preserves_valid_target(dialect, target):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    assert validate_impersonation_target(dialect, DbImpersonation("role", target)) == target


@pytest.mark.parametrize("target", ["", "*", "a\0b", "a\tb", "a\x7fb", "a\x85b", "none", "NoNe", "a" * 64, "数" * 22])
def test_postgresql_rejects_invalid_role(target):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    with pytest.raises(DatusDbException, match="impersonation target"):
        validate_impersonation_target("postgresql", DbImpersonation("role", target))


@pytest.mark.parametrize("target", ["", "a b", "é", *[f"a{char}b" for char in "\0\t\x7f*,'\"`;\\?&="]])
def test_clickhouse_rejects_invalid_role(target):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    with pytest.raises(DatusDbException, match="impersonation target"):
        validate_impersonation_target("clickhouse", DbImpersonation("role", target))


@pytest.mark.parametrize(
    ("dialect", "mode"),
    [
        ("postgres", "user"),
        ("postgresql", "user"),
        ("clickhouse", "user"),
        ("starrocks", "role"),
        ("bigquery", "user"),
        ("bigquery", "role"),
    ],
)
def test_impersonation_mode_is_specific_to_dialect(dialect, mode):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    with pytest.raises(DatusDbException, match="impersonation mode"):
        validate_impersonation_target(dialect, DbImpersonation(mode, "reader"))


@pytest.mark.parametrize("name", ["abcde1", "reader-1", "a" * 30])
def test_bigquery_accepts_user_managed_service_account(name):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    target = f"{name}@{name}.iam.gserviceaccount.com"
    assert validate_impersonation_target("bigquery", DbImpersonation("service_account", target)) == target


@pytest.mark.parametrize(
    "target",
    [
        " reader@project.iam.gserviceaccount.com",
        "reader@project.iam.gserviceaccount.com ",
        "reader@project.iam.gserviceaccount.com\n",
        "read\x00er@project.iam.gserviceaccount.com",
        "Reader@project.iam.gserviceaccount.com",
        "reader@Project.iam.gserviceaccount.com",
        "abcde@project.iam.gserviceaccount.com",
        "reader@abcde.iam.gserviceaccount.com",
        f"{'a' * 31}@project.iam.gserviceaccount.com",
        f"reader@{'a' * 31}.iam.gserviceaccount.com",
        "1reader@project.iam.gserviceaccount.com",
        "reader-@project.iam.gserviceaccount.com",
        "reader@project-.iam.gserviceaccount.com",
        "reader@domain:project.iam.gserviceaccount.com",
        "reader@project..iam.gserviceaccount.com",
        "reader@project.iam.gserviceaccount.com?x=1",
        "reader@project.iam.gserviceaccount.com/path",
        "read%2Fer@project.iam.gserviceaccount.com",
        "read*er@project.iam.gserviceaccount.com",
        "123456-compute@developer.gserviceaccount.com",
        "project@appspot.gserviceaccount.com",
    ],
)
def test_bigquery_rejects_invalid_service_account(target):
    from datus_db_core import DbImpersonation, validate_impersonation_target

    with pytest.raises(DatusDbException, match="impersonation target"):
        validate_impersonation_target("bigquery", DbImpersonation("service_account", target))
