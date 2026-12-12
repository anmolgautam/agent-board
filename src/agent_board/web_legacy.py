"""ASGI routes for the legacy owner pages."""

from collections.abc import Awaitable, Callable
from email.message import Message
from http import HTTPStatus
import re
import logging
import sqlite3

from fastapi import FastAPI, Request
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import web, web_static
from .auth import Unauthorized
from .errors import BoardError, Busy, InvalidInput, NotAllowed, NotATask, NotFound, error_reason
from .server import BoardService, _query
from .server_errors import STATUS_BY_CODE
from .web_policy import busy_response, canonical_request_path

_LOG = logging.getLogger(__name__)
_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _redirect(path: str, *, cookie: str | None = None) -> Response:
    headers = dict(_HEADERS)
    if cookie is not None:
        headers["Set-Cookie"] = cookie
    return RedirectResponse(path, status_code=HTTPStatus.SEE_OTHER, headers=headers)


def _html(content: str, status: int = HTTPStatus.OK) -> Response:
    return HTMLResponse(content, status_code=status, headers={**_HEADERS, **web.SECURITY_HEADERS})


def _error(code: str, status: int, *, reason: str | None = None) -> Response:
    payload = {"error": code}
    if reason is not None:
        payload["reason"] = reason
    headers = dict(_HEADERS)
    if status == HTTPStatus.UNAUTHORIZED:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(payload, status_code=status, headers=headers)


def _login(service: BoardService, raw_query: str) -> Response:
    try:
        query = _query(raw_query)
        if query.keys() != {"code"}:
            raise InvalidInput()
        cookie = service.auth.exchange(query["code"], port=service.port)
    except (InvalidInput, Unauthorized):
        return _redirect("/login-required")
    return _redirect("/", cookie=cookie)


def _owner_page(service: BoardService, headers: Message, path: str, query: dict[str, str]) -> Response:
    if path == "/login-required":
        if query:
            raise InvalidInput()
        return _html(web.login_required())

    parts = path.split("/")
    item = parts[2] if len(parts) == 3 and parts[1] in {"tasks", "rooms"} else None
    if path != "/" and item is None:
        raise NotAllowed()

    try:
        owner = service.auth.browser_owner(headers, service.port)
    except Unauthorized:
        return _redirect("/login-required")

    if item is None:
        if query:
            raise InvalidInput()
        return _html(web.inbox(service.store, service.task_lists, owner.channels))

    if query.keys() - {"full", "before"} or (
        query and (query.get("full") != "1" or query.get("before") == "")
    ):
        raise InvalidInput()
    try:
        if parts[1] == "rooms" and not item.startswith("R"):
            raise InvalidInput()
        return _html(web.thread(service.store, item, service.task_lists, full=bool(query), before=query.get("before")))
    except (InvalidInput, NotFound, NotATask) as error:
        return _html(web.task_error(missing=isinstance(error, NotFound)), STATUS_BY_CODE[error.code])


def render_owner_page(service: BoardService, headers: Message, path: str, raw_query: str) -> Response:
    """Render or redirect a legacy owner GET request for either HTTP adapter."""
    if path == "/login":
        return _login(service, raw_query)
    return _owner_page(service, headers, path, _query(raw_query))


def _mounted_legacy(service: BoardService, headers: Message, path: str, raw_query: str) -> Response:
    page = _owner_page(service, headers, path, _query(raw_query))
    if isinstance(page, HTMLResponse):
        # Only generated root-relative hrefs change. Hash links, relative refresh
        # requests and the CSP-hashed script remain identical.
        html = bytes(page.body).decode("utf-8")
        html = re.sub(r'href="/(?=[#"?])', 'href="/legacy', html)
        html = re.sub(r'href="/(?=(?:rooms|tasks)/)', 'href="/legacy/', html)
        return _html(html, page.status_code)
    return page


def _browser_page(
    service: BoardService, headers: Message, path: str, raw_query: str, build: dict[str, web_static.Asset],
) -> Response:
    if path in {"/login", "/login-required"}:
        return render_owner_page(service, headers, path, raw_query)
    if path == "/legacy" or path.startswith("/legacy/"):
        return _mounted_legacy(service, headers, path.removeprefix("/legacy") or "/", raw_query)
    if path.startswith("/login") or path.split("/", 2)[1].lower() == "api":
        raise NotAllowed()
    # Keep the existing Unix-only reads distinct from browser documents.
    if path in {"/tasks", "/whoami", "/who", "/wait", "/wake"} or re.fullmatch(r"/tasks/[^/]+/(?:handoff|thread)", path):
        raise NotAllowed()
    if not build:
        return render_owner_page(service, headers, path, raw_query)
    try:
        service.auth.browser_owner(headers, service.port)
    except Unauthorized:
        return _redirect("/login-required")
    if asset := build.get(path):
        return asset.response()
    if web_static.asset_path(path):
        raise NotFound()
    thread = re.fullmatch(r"/(rooms|tasks)/[^/]+", path)
    if thread and (thread[1] == "rooms" or _query(raw_query).keys() & {"full", "before"}):
        return _redirect("/legacy" + path + ("?" + raw_query if raw_query else ""))
    return build["/index.html"].response()


def create_legacy_app(
    service: BoardService, *, run_legacy: Callable[[Callable[[], Response]], Awaitable[Response]],
) -> FastAPI:
    """Create the legacy browser application for use behind the request policy."""
    build = web_static.load_build() if getattr(service, "_database_path", None) is not None else {}
    app = FastAPI(
        docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False,
        telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
    )

    @app.exception_handler(HTTPStatus.METHOD_NOT_ALLOWED)
    async def method_not_allowed(request: Request, error: HTTPException) -> Response:
        return JSONResponse(
            {"error": "method_not_allowed"}, status_code=error.status_code,
            headers={**_HEADERS, "Allow": "GET"},
        )

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    async def legacy_page(request: Request) -> Response:
        path = canonical_request_path(request.scope)
        if path is None:
            return _error(InvalidInput.code, HTTPStatus.BAD_REQUEST)
        try:
            run = service.run_login if path == "/login" and request.method == "GET" else run_legacy
            return await run(lambda: render(request, path))
        except Busy:
            response = busy_response(path)
            response.headers.update(_HEADERS)
            return response

    def render(request: Request, path: str) -> Response:
        raw_query = request.scope["query_string"].decode("latin-1")
        try:
            if request.method == "POST":
                _query(raw_query)
                raise NotAllowed()
            headers = Message()
            for cookie in request.headers.getlist("cookie"):
                headers["Cookie"] = cookie
            return _browser_page(service, headers, path, raw_query, build)
        except BoardError as error:
            status = STATUS_BY_CODE.get(error.code, HTTPStatus.INTERNAL_SERVER_ERROR)
            return _error(error.code, status, reason=error_reason(error.code, error.details.get("reason")))
        except sqlite3.Error:
            _LOG.error("storage_error")
            return _error("storage_error", HTTPStatus.INTERNAL_SERVER_ERROR)

    return app
