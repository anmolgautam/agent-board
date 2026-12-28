"""Versioned, read-only resources for the local owner UI."""

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from ..doc_reads import InconsistentDocument, InvalidCursor
from ..errors import AttachmentUnavailable, Busy, InvalidInput, NotFound
from ..web_runtime import AttachmentSendDeadline

from .context import ApiState, OwnerContext, owner_context, reject_query
from .errors import ApiError, ErrorCode, ErrorResponse


class SessionStatus(BaseModel):
    """Current owner authentication status and server generation."""

    model_config = ConfigDict(extra="forbid")
    authenticated: Literal[True]
    generation: str


async def _reject_repeated_keys(request: Request) -> None:
    values = request.query_params
    if len(values.multi_items()) != len(values):
        raise ApiError("invalid_input")


_STATUS_CODES: dict[int, ErrorCode] = {
    400: "invalid_input",
    401: "unauthorized",
    403: "not_allowed",
    404: "not_found",
    405: "method_not_allowed",
    406: "not_acceptable",
    410: "attachment_unavailable",
    413: "response_too_large",
    503: "unavailable",
}


async def _error(request: Request, error: Exception) -> JSONResponse:
    if isinstance(error, ApiError):
        public = error
    elif isinstance(error, RequestValidationError):
        issues = error.errors()
        unknown_parameter = any(issue["type"] == "extra_forbidden" for issue in issues)
        cursor_error = any(issue["loc"] == ("query", "before") for issue in issues)
        public = ApiError("invalid_cursor" if cursor_error and not unknown_parameter else "invalid_input")
    elif isinstance(error, Busy):
        public = ApiError("busy")
    elif isinstance(error, InvalidCursor):
        public = ApiError("invalid_cursor")
    elif isinstance(error, AttachmentUnavailable):
        public = ApiError("attachment_unavailable")
    elif isinstance(error, NotFound):
        public = ApiError("not_found")
    elif isinstance(error, InvalidInput):
        public = ApiError("invalid_input")
    elif isinstance(error, HTTPException):
        fallback: ErrorCode = "invalid_input" if 400 <= error.status_code < 500 else "internal_error"
        public = ApiError(_STATUS_CODES.get(error.status_code, fallback))
    else:
        public = ApiError("internal_error")
    if public.code == "internal_error" and type(error) is not AttachmentSendDeadline:
        logging.getLogger(__name__).error("internal_error")
    headers = {"Cache-Control": "no-store"}
    if public.status == 503:
        headers["Retry-After"] = "2"
    if public.status == 405:
        headers["Allow"] = "GET"
    return JSONResponse(
        {"error": {"code": public.code, "message": public.message}},
        status_code=public.status,
        headers=headers,
    )


def dispatch(legacy: ASGIApp, api: ASGIApp) -> ASGIApp:
    """Choose the application by path while preserving its complete ASGI scope."""

    async def application(scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] == "lifespan" and isinstance(api, FastAPI) and isinstance(api.state.read_api, ApiState):
            closing = scope.get("board.closing", asyncio.Event())
            async with api.state.read_api.live.running(closing):
                await legacy(scope, receive, send)
        elif scope["type"] == "http" and (path == "/api/v1" or path.startswith("/api/v1/")):
            await api(scope, receive, send)
        else:
            await legacy(scope, receive, send)

    return application


def create_api_app(state: ApiState | None = None) -> FastAPI:
    """Build the public API, with its schema available to the offline generator."""
    from . import attachments, boards, commit_links, docs, live, task_catalog, tasks

    app = FastAPI(
        telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
        title="Agent Board read API",
        version="1",
        description="Read resources require a current owner cookie for the bound local port.",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.state.read_api = state
    for error in (ApiError, AttachmentUnavailable, Busy, InconsistentDocument, InvalidCursor, InvalidInput, NotFound, RequestValidationError, HTTPException, Exception):
        app.add_exception_handler(error, _error)
    router = APIRouter(
        dependencies=[Depends(owner_context), Depends(_reject_repeated_keys)],
        prefix="/api/v1",
        responses={
            **{code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 405, 500, 503, "default")},
            413: {"model": ErrorResponse, "description": "Content Too Large"},
        },
    )

    @router.get("/session", operation_id="getSession", dependencies=[Depends(reject_query)])
    async def session(context: OwnerContext) -> SessionStatus:
        return SessionStatus(authenticated=True, generation=context.generation)

    router.include_router(live.router)
    router.include_router(boards.router)
    router.include_router(tasks.router)
    router.include_router(task_catalog.router)
    router.include_router(docs.router)
    router.include_router(attachments.router)
    router.include_router(commit_links.router)
    app.include_router(router)
    return app
