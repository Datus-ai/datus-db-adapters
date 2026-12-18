"""Request-local database identity for adapters with native impersonation."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

from .exceptions import DatusDbException, ErrorCode


@dataclass(frozen=True)
class DbImpersonation:
    mode: Literal["user"]
    target: str


_active_impersonation = ContextVar[DbImpersonation | None]("db_impersonation", default=None)
_STARROCKS_USER = re.compile(r"[A-Za-z0-9_]+")
_STARROCKS_HOST = re.compile(r"[A-Za-z0-9_.:%-]+")
_TRINO_USER = re.compile(r"[!-~]+")


def validate_impersonation_target(dialect: str, impersonation: DbImpersonation) -> tuple[str, str] | None:
    """Validate a target and return the StarRocks user/host pair when applicable."""
    if dialect not in {"trino", "starrocks"}:
        raise DatusDbException(ErrorCode.COMMON_UNSUPPORTED, message=f"{dialect} does not support impersonation")
    if impersonation.mode != "user":
        raise DatusDbException(ErrorCode.COMMON_INVALID_PARAMETER, message="Invalid impersonation mode")

    target = impersonation.target
    invalid_target = DatusDbException(
        ErrorCode.COMMON_INVALID_PARAMETER, message=f"Invalid {dialect} impersonation target"
    )
    if not isinstance(target, str) or not target.strip() or "*" in target:
        raise invalid_target
    if any(ord(char) < 32 or ord(char) == 127 for char in target):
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
