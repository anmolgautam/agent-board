"""Shared startup deadlines and safe failure reasons for the owner listener."""

from enum import IntEnum

from .errors import BoardError

WEB_START_SECONDS = 6.0
OWNER_READY_SECONDS = 8.0
DEFAULT_PORT = 7400


class WebStartupReason(IntEnum):
    """Static failure reasons, also used as detached child exit statuses."""

    READ_WORKER_START_FAILED = 20
    READ_CONNECTION_OPEN_FAILED = 21
    READ_POOL_START_TIMEOUT = 22
    WEB_START_TIMEOUT = 23
    WEB_START_FAILED = 24

    @property
    def code(self) -> str:
        """Return the safe reason string used in startup diagnostics."""
        return self.name.lower()


class PortInUse(BoardError):
    """Another program already listens on the board's port."""

    code = "port_in_use"


class WebRuntimeStartFailed(BoardError):
    """The web runtime stopped or timed out before it could accept requests."""

    code = "web_runtime_start_failed"

    def __init__(self, reason: WebStartupReason = WebStartupReason.WEB_START_FAILED) -> None:
        self.reason = reason
        super().__init__(reason=reason.code)
