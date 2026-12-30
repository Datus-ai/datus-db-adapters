"""Request-local database identity for adapters with native impersonation."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal
from unicodedata import category

from .exceptions import DatusDbException, ErrorCode


@dataclass(frozen=True)
class DbImpersonation:
    mode: Literal["user", "role", "service_account"]
    target: str


_active_impersonation = ContextVar[DbImpersonation | None]("db_impersonation", default=None)
_STARROCKS_USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.]*")
_STARROCKS_HOST = re.compile(r"[A-Za-z0-9_.:%-]+")
_TRINO_USER = re.compile(r"[!-~]+")
_CLICKHOUSE_ROLE_FORBIDDEN = frozenset("*,`'\";\\?&=")
_BIGQUERY_SERVICE_ACCOUNT = re.compile(
    r"[a-z][a-z0-9-]{4,28}[a-z0-9]@[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com"
)
_IMPERSONATION_MODES = {
    "bigquery": "service_account",
    "trino": "user",
    "starrocks": "user",
    "postgresql": "role",
    "clickhouse": "role",
}


def impersonation_dialect(dialect: str) -> str:
    """Resolve the explicit impersonation allowlist independently of parser aliases."""
    dialect = "postgresql" if dialect == "postgres" else dialect
    if dialect not in _IMPERSONATION_MODES:
        raise DatusDbException(ErrorCode.COMMON_UNSUPPORTED, message=f"{dialect} does not support impersonation")
    return dialect


def validate_impersonation_target(dialect: str, impersonation: DbImpersonation) -> tuple[str, str] | str | None:
    """Validate a target and return the role, service account, or the StarRocks user/host pair."""
    dialect = impersonation_dialect(dialect)
    if impersonation.mode != _IMPERSONATION_MODES[dialect]:
        raise DatusDbException(ErrorCode.COMMON_INVALID_PARAMETER, message="Invalid impersonation mode")

    target = impersonation.target
    invalid_target = DatusDbException(
        ErrorCode.COMMON_INVALID_PARAMETER, message=f"Invalid {dialect} impersonation target"
    )
    if not isinstance(target, str) or not target or "*" in target:
        raise invalid_target
    if dialect == "bigquery":
        if not _BIGQUERY_SERVICE_ACCOUNT.fullmatch(target):
            raise invalid_target
        return target
    if dialect == "postgresql":
        if target.casefold() == "none" or any(category(char) in {"Cc", "Cs"} for char in target):
            raise invalid_target
        if len(target.encode("utf-8")) > 63:
            raise invalid_target
        return target
    if dialect == "clickhouse":
        if not _TRINO_USER.fullmatch(target) or _CLICKHOUSE_ROLE_FORBIDDEN.intersection(target):
            raise invalid_target
        return target
    if not target.strip() or any(ord(char) < 32 or ord(char) == 127 for char in target):
        raise invalid_target
    if dialect == "trino":
        if not _TRINO_USER.fullmatch(target):
            raise invalid_target
        return None

    user, separator, host = target.partition("@")
    if not separator:
        host = "%"
    if not _STARROCKS_USER.fullmatch(user) or not _STARROCKS_HOST.fullmatch(host):
        raise invalid_target
    return user, host


def get_active_impersonation() -> DbImpersonation | None:
    return _active_impersonation.get()


@contextmanager
def impersonation_scope(impersonation: DbImpersonation | None) -> Iterator[None]:
    token = _active_impersonation.set(impersonation)
    try:
        yield
    finally:
        _active_impersonation.reset(token)
