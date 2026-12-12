"""Stable public error codes and messages for read requests."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

ErrorCode = Literal[
    "invalid_input", "invalid_cursor", "invalid_host", "unauthorized", "not_allowed",
    "not_found", "attachment_unavailable", "method_not_allowed", "not_acceptable", "response_too_large", "busy",
    "unavailable", "internal_error",
]


class ErrorMessage(BaseModel):
    """A static public explanation of a request failure."""

    model_config = ConfigDict(extra="forbid")
    code: ErrorCode
    message: str


class ErrorResponse(BaseModel):
    """Error body shared by all API routes."""

    model_config = ConfigDict(extra="forbid")
    error: ErrorMessage


_ERRORS: dict[ErrorCode, tuple[int, str]] = {
    "invalid_input": (400, "Invalid request."),
    "invalid_cursor": (400, "Invalid page cursor."),
    "invalid_host": (400, "Invalid host."),
    "unauthorized": (401, "Sign in to the board."),
    "not_allowed": (403, "Request not allowed."),
    "not_found": (404, "Resource not found."),
    "attachment_unavailable": (410, "Attachment unavailable."),
    "method_not_allowed": (405, "Method not allowed."),
    "not_acceptable": (406, "Unsupported response format."),
    "response_too_large": (413, "Response too large."),
    "busy": (503, "Try again shortly."),
    "unavailable": (503, "Service unavailable."),
    "internal_error": (500, "Internal error."),
}


class ApiError(Exception):
    """A read failure with safe static public text."""

    def __init__(self, code: ErrorCode) -> None:
        self.code = code
        self.status, self.message = _ERRORS[code]
        super().__init__(self.message)
