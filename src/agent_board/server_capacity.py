"""Validate listener capacity against the process's open-file limits."""

from errno import EBADF
import os
import resource

from .errors import InvalidInput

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
    required = _open_fd_count() + waiters + requests + _FD_HEADROOM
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
