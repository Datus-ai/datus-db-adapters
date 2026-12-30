"""BigQuery SDK client with bounded REST retries and foreground query waits."""

import base64
import json
import re
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import google.auth
from google.api_core.retry import Retry
from google.auth import impersonated_credentials
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.cloud import bigquery
from google.cloud.bigquery.table import RowIterator
from google.oauth2 import service_account
from requests import Session
from requests.exceptions import InvalidHeader, Timeout

from datus_db_core import DatusDbException, DbImpersonation, ErrorCode, validate_impersonation_target

from .config import BigQueryConfig

_TOKEN_URI = "https://oauth2.googleapis.com/token"
_IAM_EXPIRY = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.(?P<fraction>\d{1,9}))?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
    re.ASCII,
)


def bounded_timeout(value: Any, seconds: float) -> float | tuple[Any, ...]:
    """Clamp an SDK scalar or connect/read tuple to a finite fallback budget.

    Args:
        value: Caller-supplied timeout; absent or nonpositive values use seconds.
        seconds: Positive maximum in seconds.

    Returns:
        Bounded scalar or tuple preserving any tighter caller limit.
    """
    if isinstance(value, (int, float)) and value > 0:
        return min(value, seconds)
    if isinstance(value, tuple):
        return tuple(bounded_timeout(part, seconds) for part in value)
    return seconds


class BoundedBigQueryClient(bigquery.Client):
    """BigQuery client with per-request, retry and foreground wait budgets.

    Args:
        timeout_seconds: Maximum REST call and retry budget.
        query_timeout_seconds: Maximum foreground query wait.
        **kwargs: Native BigQuery client arguments, including authentication.
    """

    def __init__(self, *, timeout_seconds: int, query_timeout_seconds: int, **kwargs: Any) -> None:
        self.timeout_seconds = timeout_seconds
        self.query_timeout_seconds = query_timeout_seconds
        super().__init__(**kwargs)

    def _call_api(self, retry: Retry | None, *args: Any, **kwargs: Any) -> Any:
        # Includes metadata and paginated result requests, not only query submit.
        kwargs["timeout"] = bounded_timeout(kwargs.get("timeout"), self.timeout_seconds)
        if retry is not None:
            retry = retry.with_timeout(self.timeout_seconds)
        return super()._call_api(retry, *args, **kwargs)

    def query_and_wait(self, query: str, **kwargs: Any) -> RowIterator:
        """Run a foreground query with bounded API and result-wait budgets.

        Args:
            query: SQL to execute.
            **kwargs: Native query options; tighter caller limits are preserved.

        Returns:
            Query result rows from the native SDK.
        """
        kwargs["api_timeout"] = bounded_timeout(kwargs.get("api_timeout"), self.timeout_seconds)
        kwargs["wait_timeout"] = bounded_timeout(kwargs.get("wait_timeout"), self.query_timeout_seconds)
        kwargs["job_retry"] = None
        return super().query_and_wait(query, **kwargs)


def create_client(config: BigQueryConfig) -> BoundedBigQueryClient:
    """Create an owned, bounded client while preserving dialect auth semantics.

    Args:
        config: Validated project, credentials, dataset and timeout settings.

    Returns:
        Client whose HTTP session must be closed by its owning engine.
    """
    # Preserve the dialect's scopes, including Drive-backed external tables.
    scopes = [
        "https://www.googleapis.com/auth/bigquery",
        "https://www.googleapis.com/auth/cloud-platform",
        "https://www.googleapis.com/auth/drive",
    ]
    if config.credentials_path:
        credentials = service_account.Credentials.from_service_account_file(config.credentials_path, scopes=scopes)
    elif config.credentials_info or config.credentials_base64:
        info = (
            config.credentials_info.get_secret_value()
            if config.credentials_info
            else json.loads(base64.b64decode(config.credentials_base64.get_secret_value()))
        )
        credentials = service_account.Credentials.from_service_account_info(info, scopes=scopes)
    else:
        credentials, _ = google.auth.default(scopes=scopes)
    http = AuthorizedSession(credentials, refresh_timeout=config.timeout_seconds, max_refresh_attempts=1)
    return _build_client(config, http)


def _build_client(config: BigQueryConfig, http: AuthorizedSession) -> BoundedBigQueryClient:
    query_seconds = config.query_timeout_seconds or config.timeout_seconds
    job_config = bigquery.QueryJobConfig(job_timeout_ms=query_seconds * 1000)
    if config.dataset:
        job_config.default_dataset = f"{config.project}.{config.dataset}"
    return BoundedBigQueryClient(
        project=config.billing_project_id or config.project,
        credentials=http.credentials,
        location=config.location,
        default_query_job_config=job_config,
        timeout_seconds=config.timeout_seconds,
        query_timeout_seconds=query_seconds,
        _http=http,
    )


class _ImpersonatedCredentials(impersonated_credentials.Credentials):
    def refresh(self, request):
        # RefreshError can include the entire OAuth or IAM response, even on a 200.
        try:
            super().refresh(request)
        except Exception as exc:
            code = exc.code if isinstance(exc, DatusDbException) else ErrorCode.DB_CONNECTION_FAILED
            if isinstance(exc, (Timeout, TimeoutError)) or code == ErrorCode.DB_EXECUTION_TIMEOUT:
                raise DatusDbException(
                    ErrorCode.DB_EXECUTION_TIMEOUT, message="BigQuery credential refresh timed out"
                ) from None
            raise DatusDbException(code, message="BigQuery credential refresh failed") from None


def _source_info(config: BigQueryConfig) -> dict[str, Any]:
    if config.credentials_path:
        return json.loads(Path(config.credentials_path).read_bytes())
    if config.credentials_info is not None:
        return config.credentials_info.get_secret_value()
    if config.credentials_base64 is not None:
        return json.loads(base64.b64decode(config.credentials_base64.get_secret_value(), validate=True))
    raise DatusDbException(
        ErrorCode.COMMON_INVALID_PARAMETER,
        message="BigQuery impersonation requires explicit service account credentials",
    )


def create_impersonated_credentials(
    config: BigQueryConfig, impersonation: DbImpersonation
) -> impersonated_credentials.Credentials:
    """Load only an explicit service account and restrict each credential to its own API."""
    validate_impersonation_target("bigquery", impersonation)
    target = impersonation.target
    try:
        info = _source_info(config)
        email = info.get("client_email")
        if (
            info.get("type") != "service_account"
            or not isinstance(email, str)
            or not email
            or email != email.strip()
            or email.casefold() == target.casefold()
            or info.get("token_uri", _TOKEN_URI) != _TOKEN_URI
            or info.get("universe_domain", "googleapis.com") != "googleapis.com"
        ):
            raise ValueError("Invalid source service account")
        source = service_account.Credentials.from_service_account_info(
            {**info, "token_uri": _TOKEN_URI}, scopes=["https://www.googleapis.com/auth/iam"]
        )
        return _ImpersonatedCredentials(
            source_credentials=source,
            target_principal=target,
            target_scopes=["https://www.googleapis.com/auth/bigquery"],
            lifetime=3600,
        )
    except DatusDbException:
        raise
    except Exception:
        raise DatusDbException(
            ErrorCode.DB_CONNECTION_FAILED, message="Invalid BigQuery impersonation credentials"
        ) from None


class _TrustedSession(Session):
    """Check the final prepared URL before sending any credentials."""

    def __init__(self, hosts: set[str], seconds: int, **kwargs):
        super().__init__(**kwargs)
        self.trust_env = False
        self._hosts = hosts
        self._seconds = seconds

    def send(self, request, **kwargs):
        url = urlsplit(request.url)
        if url.scheme != "https" or url.netloc not in self._hosts:
            raise DatusDbException(ErrorCode.DB_CONNECTION_FAILED, message="Untrusted BigQuery impersonation origin")
        kwargs["timeout"] = bounded_timeout(kwargs.get("timeout"), self._seconds)
        kwargs["allow_redirects"] = False
        response = super().send(request, **kwargs)
        # Reject before AuthorizedSession can replay a 401 or the SDK can log the error body.
        if url.netloc == "bigquery.googleapis.com" and response.status_code in {401, 403}:
            response.close()
            code = ErrorCode.DB_CONNECTION_FAILED if response.status_code == 401 else ErrorCode.DB_PERMISSION_DENIED
            raise DatusDbException(code, message=f"BigQuery request rejected (HTTP {response.status_code})") from None
        if response.is_redirect:
            response.close()
            raise DatusDbException(ErrorCode.DB_CONNECTION_FAILED, message="BigQuery impersonation redirect blocked")
        return response


def _normalize_iam_token(data: bytes) -> bytes:
    """Validate an IAM success response before google-auth installs the token."""
    try:
        payload = json.loads(data)
        token = payload["accessToken"]
        if not isinstance(token, str) or not token or not all(0x21 <= ord(c) <= 0x7E for c in token):
            raise ValueError
        timestamp = payload["expireTime"]
        match = _IAM_EXPIRY.fullmatch(timestamp)
        if not match:
            raise ValueError
        expiry = datetime.fromisoformat(timestamp).astimezone(UTC)
        now = datetime.now(UTC)
        # fromisoformat truncates after six digits. Keep the remainder for the exact expiry comparison.
        nanos = int((match["fraction"] or "")[6:] or "0")
        if expiry < now or (expiry == now and not nanos):
            raise ValueError
        # google-auth accepts only whole UTC seconds. Avoid truncating into the past.
        if expiry.replace(microsecond=0) <= now:
            expiry += timedelta(seconds=1)
        payload["expireTime"] = expiry.strftime("%Y-%m-%dT%H:%M:%SZ")
        return json.dumps(payload).encode()
    except (KeyError, TypeError, ValueError, OverflowError):
        raise DatusDbException(ErrorCode.DB_CONNECTION_FAILED, message="BigQuery credential refresh failed") from None


class _TokenRequest:
    """Avoid google-auth debug logging of token exchange headers and bodies."""

    def __init__(self, seconds: int):
        self.session = _TrustedSession({"oauth2.googleapis.com", "iamcredentials.googleapis.com"}, seconds)

    def __call__(self, url, method="GET", body=None, headers=None, **kwargs):
        with self.session.request(method, url, data=body, headers=headers, **kwargs) as response:
            status, data = response.status_code, response.content
            if urlsplit(url).hostname == "iamcredentials.googleapis.com" and 200 <= status < 300:
                data = _normalize_iam_token(data)
                status = 200
            return SimpleNamespace(status=status, data=data, headers=response.headers)


class _BigQuerySession(_TrustedSession, AuthorizedSession):
    """Sanitize authentication errors before the BigQuery retry layer logs them."""

    def request(self, *args, **kwargs):
        try:
            return super().request(*args, **kwargs)
        except (GoogleAuthError, InvalidHeader):
            raise DatusDbException(ErrorCode.DB_CONNECTION_FAILED, message="BigQuery authentication failed") from None


def create_impersonated_client(
    config: BigQueryConfig, credentials: impersonated_credentials.Credentials
) -> BoundedBigQueryClient:
    """Give each client its own HTTP sessions, including the token exchange."""
    seconds = config.timeout_seconds
    try:
        with ExitStack() as cleanup:
            auth_request = _TokenRequest(seconds)
            cleanup.callback(auth_request.session.close)
            http = _BigQuerySession(
                {"bigquery.googleapis.com"},
                seconds,
                credentials=credentials,
                auth_request=auth_request,
                refresh_timeout=seconds,
                max_refresh_attempts=1,
            )
            cleanup.callback(http.close)
            client = _build_client(config, http)
            # BigQuery Client.close() owns both _http and _http._auth_request.session.
            cleanup.pop_all()
            return client
    except Exception:
        raise DatusDbException(
            ErrorCode.DB_CONNECTION_FAILED, message="BigQuery impersonated client setup failed"
        ) from None
