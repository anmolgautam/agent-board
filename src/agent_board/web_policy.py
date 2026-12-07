from __future__ import annotations

from collections.abc import Set
from dataclasses import dataclass
from http import HTTPStatus
import logging
from time import monotonic
from typing import Protocol

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


_LOG = logging.getLogger(__name__)
_MAX_QUERY_BYTES = 2 * 1024
_MAX_ACTIVE_REQUESTS = 64
_MAX_BODY_BYTES = 64 * 1024
_MAX_TASK_BODY_BYTES = 160 * 1024
DEFAULT_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'none'; "
    "connect-src 'self'; img-src 'self'; font-src 'self'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'self'"
)


class _Listener(Protocol):
    @property
    def port(self) -> int: ...

    @property
    def allowed_hosts(self) -> Set[str]: ...


@dataclass(frozen=True)
class _Denial:
    status: HTTPStatus
    code: str
    message: str


_INVALID_HOST = _Denial(HTTPStatus.BAD_REQUEST, "invalid_host", "Invalid request.")
_INVALID_INPUT = _Denial(HTTPStatus.BAD_REQUEST, "invalid_input", "Invalid request.")
_NOT_ALLOWED = _Denial(HTTPStatus.FORBIDDEN, "not_allowed", "Request is not allowed.")
_TOO_LARGE = _Denial(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too_large", "Request is too large.")
_BUSY = _Denial(HTTPStatus.SERVICE_UNAVAILABLE, "busy", "Try again shortly.")


def canonical_request_path(scope: Scope) -> str | None:
    """Return the shared HTTP path if the request uses a canonical spelling."""
    path: str = scope["path"]
    raw_path = scope.get("raw_path")
    if raw_path is not None and raw_path.decode("latin-1") != path:
        return None
    if path in {"/", "/legacy/"}:
        return path
    if not path.startswith("/") or "%" in path or "\\" in path:
        return None
    if any(part in {"", ".", ".."} for part in path[1:].split("/")):
        return None
    return path


def _is_owner_document(path: str) -> bool:
    if path in {"/legacy", "/legacy/", "/dashboard", "/agents", "/docs"}:
        return True
    if path.startswith("/legacy/"):
        path = path.removeprefix("/legacy")
    elif path.startswith(("/agents/", "/docs/")):
        return path.count("/") == 2
    page, _, key = path.removeprefix("/").partition("/")
    return path in {"/", "/login-required"} or (page in {"tasks", "rooms"} and bool(key) and "/" not in key)


def _allows_navigation(scope: Scope, headers: Headers, path: str) -> bool:
    if scope["method"] not in {"GET", "HEAD"}:
        return False
    if headers.getlist("sec-fetch-mode") != ["navigate"] or headers.getlist("sec-fetch-dest") != ["document"]:
        return False
    return _is_owner_document(path)


def _check_fetch_metadata(scope: Scope, headers: Headers, path: str) -> bool:
    sites = headers.getlist("sec-fetch-site")
    if not sites:
        return True
    if path == "/login":
        return sites == ["none"]
    if sites in (["none"], ["same-origin"]):
        return True
    return sites in (["same-site"], ["cross-site"]) and _allows_navigation(scope, headers, path)


def _check_framing(scope: Scope, headers: Headers, path: str) -> _Denial | None:
    if "transfer-encoding" in headers or "upgrade" in headers:
        return _INVALID_INPUT
    lengths = headers.getlist("content-length")
    if not lengths:
        return None
    if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
        return _INVALID_INPUT
    significant = lengths[0].lstrip("0")
    limit = _MAX_TASK_BODY_BYTES if scope["method"] == "POST" and path == "/tasks" else _MAX_BODY_BYTES
    if len(significant) > len(str(limit)) or int(significant or "0") > limit:
        return _TOO_LARGE
    if significant and scope["method"] in {"GET", "HEAD"}:
        return _INVALID_INPUT
    return None


def _error_payload(path: str, denial: _Denial) -> dict[str, object]:
    if _is_owner_document(path) or path in {"/login", "/health", "/api/v1"} or path.startswith(("/api/v1/", "/assets/")):
        return {"error": {"code": denial.code, "message": denial.message}}
    # Preserve the legacy protocol's error format on agent paths.
    return {"error": "invalid_input" if denial is _INVALID_HOST else denial.code}


def _error_response(path: str, denial: _Denial) -> JSONResponse:
    return JSONResponse(
        _error_payload(path, denial), status_code=denial.status,
        headers={"Retry-After": "2"} if denial is _BUSY else None,
    )


def busy_response(path: str) -> JSONResponse:
    """Return a retryable admission denial with the route's error format."""
    return _error_response(path, _BUSY)


class RequestPolicy:
    """Apply listener policy before invoking any route."""

    def __init__(self, app: ASGIApp, *, service: _Listener) -> None:
        self._app = app
        self._allowed_hosts = service.allowed_hosts
        self._port = service.port
        self._active = 0

    def _check(self, scope: Scope, path: str | None) -> _Denial | None:
        headers = Headers(raw=scope["headers"])
        hosts = headers.getlist("host")
        if len(hosts) != 1:
            return _INVALID_HOST
        host = hosts[0].lower()
        if self._port == 80 and not host.endswith(":80"):
            host += ":80"
        if host not in self._allowed_hosts:
            return _INVALID_HOST
        origins = headers.getlist("origin")
        allowed_origins = {f"http://{host}"}
        if self._port == 80:
            allowed_origins.add(f"http://{host.removesuffix(':80')}")
        if origins and (len(origins) != 1 or origins[0].lower() not in allowed_origins):
            return _NOT_ALLOWED
        if path is None:
            return _INVALID_INPUT
        if not _check_fetch_metadata(scope, headers, path):
            return _NOT_ALLOWED
        if len(scope["query_string"]) > _MAX_QUERY_BYTES:
            return _INVALID_INPUT
        return _check_framing(scope, headers, path)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Validate, admit, and protect a response on the HTTP listener."""
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started = monotonic()
        path = canonical_request_path(scope)
        denial = self._check(scope, path)
        if denial is None and self._active >= _MAX_ACTIVE_REQUESTS:
            denial = _BUSY

        async def send_secured(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("cache-control", "no-store")
                headers.setdefault("referrer-policy", "no-referrer")
                headers.setdefault("x-content-type-options", "nosniff")
                headers.setdefault("content-security-policy", DEFAULT_CSP)
            await send(message)

        if denial is not None:
            _LOG.info("web_request_denied code=%s active=%s duration_ms=%.2f", denial.code, self._active, (monotonic() - started) * 1000)
            response = _error_response(path or "", denial)
            await response(scope, receive, send_secured)
            return
        self._active += 1
        try:
            await self._app(scope, receive, send_secured)
        finally:
            self._active -= 1
