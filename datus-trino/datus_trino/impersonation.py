"""HTTP transport for an impersonated Trino connection."""

from contextlib import contextmanager
from urllib.parse import urlsplit

from requests import Session
from requests.exceptions import RequestException
from trino.constants import HEADER_USER


def _origin(url: str) -> tuple[str, str | None, int]:
    parts = urlsplit(url)
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    return parts.scheme, parts.hostname, port


class CoordinatorSession(Session):
    """Send coordinator credentials and identity headers only to the configured origin."""

    def __init__(self, origin: str, verify: bool | str, user: str):
        super().__init__()
        self._origin = _origin(origin)
        self.verify = verify
        self._user = user
        self._timeout_override: int | None = None
        # Avoid credentials and proxy routing from ambient requests/netrc settings.
        self.trust_env = False

    @contextmanager
    def query_timeout(self, seconds: int):
        previous = self._timeout_override
        self._timeout_override = seconds
        try:
            yield
        finally:
            self._timeout_override = previous

    def send(self, request, **kwargs):
        if _origin(request.url) != self._origin:
            raise RequestException("Trino impersonation request blocked outside the coordinator origin")
        # Do not replay SQL or forward headers through an HTTP redirect.
        kwargs["allow_redirects"] = False
        request.headers[HEADER_USER] = self._user
        request.headers.pop("X-Trino-Original-User", None)
        if self._timeout_override is not None:
            properties = request.headers.get("X-Trino-Session", "").split(",")
            properties = [p for p in properties if p and not p.lstrip().startswith("query_max_run_time=")]
            properties.append(f"query_max_run_time={self._timeout_override}s")
            request.headers["X-Trino-Session"] = ",".join(properties)
        # Spooled results would use a second HTTP transport outside this origin check.
        request.headers.pop("X-Trino-Query-Data-Encoding", None)
        response = super().send(request, **kwargs)
        if response.is_redirect:
            response.close()
            raise RequestException("Trino impersonation redirect blocked at the coordinator origin")
        if request.method in {"GET", "POST"} and response.status_code == 200:
            # Also fail closed if the coordinator sends spool descriptors anyway.
            payload = response.json()
            if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
                response.close()
                raise RequestException("Trino impersonation requires direct coordinator results")
        return response
