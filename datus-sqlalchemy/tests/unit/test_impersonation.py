from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from datus_db_core import DatusDbException, DbImpersonation, impersonation_scope
from datus_sqlalchemy import SQLAlchemyConnector


class UnsupportedConnector(SQLAlchemyConnector):
    def get_databases(self, catalog_name="", include_sys=False):
        return []


class RoleConnector(UnsupportedConnector):
    """Exercise the shared entry points with an instrumented driver boundary."""

    supports_impersonation = True

    @contextmanager
    def _conn(self, *args, **kwargs):
        self.checkout()
        yield Mock(**{"exec_driver_sql.return_value.rowcount": 1})


def test_sqlalchemy_default_has_no_impersonation_capability():
    connector = UnsupportedConnector("sqlite://", dialect="postgresql")
    assert connector.supports_impersonation is False
    with pytest.raises(DatusDbException, match="does not support impersonation"):
        with connector.impersonation_scope(DbImpersonation("role", "reader")):
            pytest.fail("An adapter without role support accepted the scope")


@pytest.mark.parametrize(
    ("dialect", "identity"),
    [
        ("postgresql", DbImpersonation("role", "reader")),
        ("bigquery", DbImpersonation("service_account", "reader@project.iam.gserviceaccount.com")),
    ],
)
def test_impersonation_rejects_write_entry_points_before_checkout(dialect, identity):
    connector = RoleConnector("sqlite://", dialect=dialect)
    connector.checkout = Mock()
    with impersonation_scope(identity):
        for method in ("execute_insert", "execute_update", "execute_delete", "execute_ddl", "execute_content_set"):
            # Even a SELECT must not reach an entry point that would commit.
            result = getattr(connector, method)("SELECT 1")
            assert not result.success
            assert "impersonation" in result.error.lower()
        with pytest.raises(DatusDbException, match="(?i)impersonation"):
            connector.execute_queries(["SELECT 1"])
    connector.checkout.assert_not_called()


@pytest.mark.parametrize("method", ["execute_arrow", "execute_csv_iterator", "iter_query_batches"])
def test_role_impersonation_validates_reads_before_checkout(method):
    connector = RoleConnector("sqlite://", dialect="postgresql")
    connector.checkout = Mock()
    with connector.impersonation_scope(DbImpersonation("role", "reader")):
        sql = "SELECT set_config('application_name', 'changed', false)"
        if method == "execute_arrow":
            result = connector.execute_arrow(sql)
            assert not result.success
            assert "read-only" in result.error
        else:
            with pytest.raises(DatusDbException, match="read-only"):
                next(getattr(connector, method)(sql))
    connector.checkout.assert_not_called()
