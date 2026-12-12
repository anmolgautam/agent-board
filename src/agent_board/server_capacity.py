"""Bound listener admission and validate capacity against process open-file limits."""

from dataclasses import dataclass
from errno import EBADF
import logging
import os
import resource
import socket
from socketserver import ThreadingMixIn
import sys
from threading import BoundedSemaphore
from typing import TYPE_CHECKING, Protocol, cast

from .errors import InvalidInput

if TYPE_CHECKING:
    from .server import BoardService

_LOG = logging.getLogger("agent_board.server")
_REQUEST_ADMISSION_SECONDS = 0.5
_OVERLOAD_BODY = b'{"error":"too_many_connections"}'
_OVERLOAD_RESPONSE = (
    b"HTTP/1.0 503 Service Unavailable\r\n"
    b"Content-Type: application/json\r\n"
    b"Cache-Control: no-store\r\n"
    b"Connection: close\r\n"
    + f"Content-Length: {len(_OVERLOAD_BODY)}\r\n\r\n".encode("ascii")
    + _OVERLOAD_BODY
)

MAX_ATTACHMENT_UPLOADS = 4
MAX_ATTACHMENT_DOWNLOADS = 8
MAX_OWNER_ATTACHMENT_DOWNLOADS = 4

# Each waiter needs a socket and may hold a short-lived SQLite WAL reader.
_FDS_PER_WAITER = 3
# Each transfer may hold a socket and two file descriptors.
_FDS_PER_TRANSFER = 3
# Each owner transfer may hold its socket, three SQLite descriptors, four
# directory descriptors during blob lookup, and the blob descriptor.
_FDS_PER_OWNER_TRANSFER = 9
_FD_HEADROOM = 64
_FD_DIRECTORIES = ("/proc/self/fd", "/dev/fd")


def _capacity(setting: str, default: int, maximum: int) -> int:
    raw = os.environ.get(setting)
    if raw is None:
        return default
    if len(raw) <= 19 and raw.isascii() and raw.isdecimal() and 1 <= (value := int(raw)) <= maximum:
        return value
    raise InvalidInput("Invalid connection limit", why="invalid_connection_limit", setting=setting, minimum=1, maximum=maximum)


def _open_fd_count() -> int:
    for directory in _FD_DIRECTORIES:
        try:
            entries = os.listdir(directory)
        except OSError:
            continue
        # listdir closes its directory descriptor before returning, so skip
        # vanished entries rather than charging the probe against the budget.
        count = 0
        for name in entries:
            if not (name.isascii() and name.isdecimal()):
                continue
            try:
                os.fstat(int(name))
            except OSError as error:
                if error.errno != EBADF:
                    raise InvalidInput("Open-file usage unavailable", why="fd_limit_unavailable") from None
            else:
                count += 1
        return count
    raise InvalidInput("Open-file usage unavailable", why="fd_limit_unavailable")


def _fd_limit_error(required: int, soft: int, hard: int) -> InvalidInput:
    return InvalidInput(
        "Open-file limit is too low", why="fd_limit_too_low", required=required,
        soft=None if soft == resource.RLIM_INFINITY else soft,
        hard=None if hard == resource.RLIM_INFINITY else hard,
    )


def connection_limits() -> tuple[int, int]:
    """Return the waiter and request caps after reserving descriptor headroom."""
    waiters = _capacity("BOARD_MAX_WAITERS", 128, 1024)
    requests = _capacity("BOARD_MAX_REQUESTS", 32, 256)
    transfer_fds = (MAX_ATTACHMENT_UPLOADS + MAX_ATTACHMENT_DOWNLOADS) * _FDS_PER_TRANSFER
    transfer_fds += MAX_OWNER_ATTACHMENT_DOWNLOADS * _FDS_PER_OWNER_TRANSFER
    required = _open_fd_count() + waiters * _FDS_PER_WAITER + requests + transfer_fds + _FD_HEADROOM
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard != resource.RLIM_INFINITY and hard < required:
        raise _fd_limit_error(required, soft, hard)
    if soft != resource.RLIM_INFINITY and soft < required:
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (required, hard))
        except (OSError, ValueError):
            # A platform may enforce a lower per-process ceiling than its
            # advertised hard limit (including an unlimited hard limit).
            raise _fd_limit_error(required, soft, hard) from None
    return waiters, requests


class _Permit(Protocol):
    def release(self) -> None: ...


@dataclass(slots=True)
class ConnectionSlot:
    """Track the permit held by a connection as its request enters or leaves a wait."""

    pool: _Permit


class BoundedThreads(ThreadingMixIn):
    """Admit a bounded number of request workers across the board listeners."""

    daemon_threads = True
    board: "BoardService"
    _slots: BoundedSemaphore

    def process_request(self, request: socket.socket | tuple[bytes, socket.socket],
                        client_address: tuple[str, int]) -> None:
        # Hold at most one accepted connection per listener while the bounded
        # kernel backlog absorbs the burst. No worker starts without a permit.
        if self.board._stopping() or not self._slots.acquire(timeout=_REQUEST_ADMISSION_SECONDS):
            connection = cast(socket.socket, request)
            try:
                connection.setblocking(False)
                connection.sendall(_OVERLOAD_RESPONSE)
            except OSError:
                # Best-effort overload reply; the client may already be gone. No log: it would flood under overload.
                pass
            finally:
                connection.close()
            return
        with self.board._requests:
            self.board._active += 1
        try:
            super().process_request(request, client_address)
        except RuntimeError:
            self._release_request()
            raise

    def process_request_thread(self, request: socket.socket | tuple[bytes, socket.socket],
                               client_address: tuple[str, int]) -> None:
        self.board._worker_slot.current = ConnectionSlot(self._slots)
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release_request()

    def _release_request(self) -> None:
        # Admission failures are released by the listener before a worker exists.
        with self.board._changed:
            slot: ConnectionSlot | None = getattr(self.board._worker_slot, "current", None)
            if slot is None:
                self._slots.release()
            else:
                slot.pool.release()
                del self.board._worker_slot.current
        with self.board._requests:
            self.board._active -= 1
            if self.board._active == 0:
                self.board._requests.notify_all()

    def handle_error(self, request: socket.socket | tuple[bytes, socket.socket],
                     client_address: tuple[str, int]) -> None:
        if not isinstance(sys.exception(), (ConnectionError, TimeoutError)):
            _LOG.error("request_failed")
