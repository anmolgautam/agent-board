"""HTTP client for the local Agent Board."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from errno import ECONNREFUSED, ENOENT
from http.client import HTTPConnection, HTTPException, HTTPResponse
import json
from pathlib import Path
import re
import socket
import sys
from time import monotonic, sleep
from typing import IO, BinaryIO, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener

from . import BUILD_HEADER, build_id
from .auth import RotationFailed, RotationPending, Unauthorized
from .errors import (
    WrongRepo, WrongBranch, BranchRequired, NotGitRoot,
    LeadTaken, TeamTaken, RoleChanged, NotInTeam, LeadCannotBuild, HoldsClaim, FilesOverlap, ClaimChanged,
    NoRoute, NoTeam, NotATask, UseDocCommand, error_reason,
    AlreadyClaimed, AlreadyExists, BlankText, BoardError, Busy, CauseReused, ClaimLost, CoordinatorTaken, InvalidInput,
    InvalidTransition, NameTaken, NoClaim, NoReviewer, NoSession, NotAllowed, NotFound, SandboxDenied, SessionReplaced,
    StalePass, StalePickup, StaleVerdict, TooLarge, TooManyQuestions, WorktreeInUse, WorktreeMismatch,
)
from .paths import LocalFiles, OwnerFilePermissions, Paths
from .release import ReleaseStatus, check_release, response_build
from .store_identity import Session

_RETRY_DELAYS = (0.05, 0.1)
_check_build: ContextVar[bool | None] = ContextVar("check_build", default=None)
_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_TAKEOVER = re.compile(r"/tasks/T[1-9][0-9]*/takeover")
_RECLAIM = re.compile(r"/tasks/[^/]+/reclaim")
_CANCEL = re.compile(r"/tasks/T[1-9][0-9]*/cancel")
_PICKUP = re.compile(r"/events/e-[1-9][0-9]*/pickup")
_CLAIM_CHECK_OR_RENEW = re.compile(r"/tasks/T[1-9][0-9]*/(?:renew|claim/check|claim/status)")


@contextmanager
def check_server_build(*, check_skills: bool = False) -> Iterator[None]:
    """Check the first server build reply and optionally compare the local skill."""
    token = _check_build.set(check_skills)
    try:
        yield
    finally:
        _check_build.reset(token)


def _compare_build(remote: str | None, *, successful: bool = True) -> None:
    check_skills = _check_build.get()
    if check_skills is None:
        return
    _check_build.set(None)
    local, server = build_id(), response_build(remote)
    status = check_release(server, cli=local) if check_skills and successful else ReleaseStatus(local, server, (), ())
    warning = status.warning()
    if warning:
        print(warning, file=sys.stderr)


class InvalidResponse(BoardError):
    """The server returned an unrecognized response."""

    code = "invalid_response"


class Unreachable(BoardError):
    """The client could not reach the board."""

    code = "unreachable"


def _unreachable(error: object) -> Unreachable:
    if isinstance(error, OSError) and error.errno in {ENOENT, ECONNREFUSED}:
        return Unreachable(socket_absent=True)
    return Unreachable()


class StorageError(BoardError):
    """The server reported a storage error."""

    code = "storage_error"


class MethodNotAllowed(BoardError):
    """The server rejected the HTTP method."""

    code = "method_not_allowed"


class _Overloaded(Busy):
    pass


_ERRORS = {
    error.code: error for error in (
        LocalFiles, OwnerFilePermissions, RotationFailed, RotationPending,
        AlreadyClaimed, AlreadyExists, BlankText, BoardError, Busy, CauseReused, ClaimLost, CoordinatorTaken, InvalidInput,
        InvalidTransition, MethodNotAllowed, NameTaken, NoClaim, NoReviewer, NoSession, NotAllowed, NotFound,
        NotATask, UseDocCommand, NoRoute, NoTeam, WrongRepo, WrongBranch, BranchRequired, NotGitRoot,
        LeadTaken, TeamTaken, RoleChanged, NotInTeam, LeadCannotBuild, HoldsClaim, FilesOverlap, ClaimChanged,
        SessionReplaced, StalePass, StalePickup, StaleVerdict, StorageError, TooLarge, TooManyQuestions, Unauthorized, WorktreeInUse, WorktreeMismatch,
    )
}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: IO[bytes], code: int, msg: str,
        headers: object, newurl: str,
    ) -> Request | None:
        return None


def _json_object(stream: BinaryIO) -> dict[str, object]:
    data = stream.read(_MAX_RESPONSE_BYTES + 1)
    if len(data) > _MAX_RESPONSE_BYTES:
        raise InvalidResponse()
    try:
        value: object = json.loads(data)
    except (ValueError, RecursionError):
        raise InvalidResponse() from None
    if not isinstance(value, dict):
        raise InvalidResponse()
    return value


class UnixConnection(HTTPConnection):
    """Speak HTTP over the private board socket."""

    def __init__(self, path: Path, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self) -> None:
        try:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(self.timeout)
            self.sock.connect(str(self.path))
        except PermissionError:
            raise SandboxDenied() from None


class _UnixHandler(HTTPHandler):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path

    def http_open(self, req: Request) -> HTTPResponse:
        def connection(host: str, /, *, port: int | None = None, timeout: float = 10.0,
                       source_address: tuple[str, int] | None = None, blocksize: int = 8192) -> UnixConnection:
            return UnixConnection(self.path, timeout)
        return self.do_open(connection, req)


class Client:
    """Call the local Unix API using a selected window's credential."""

    def __init__(
        self, path: Path | None = None, session: Session | None = None, *, owner_token: str | None = None,
    ) -> None:
        if session is not None and owner_token is not None:
            raise InvalidInput()
        self._session = session
        self._owner_token = owner_token
        self._opener = build_opener(ProxyHandler({}), _UnixHandler(path or Paths().socket), _NoRedirect())

    def request(
        self, method: str, path: str, /, *, deadline: float | None = None, **fields: object,
    ) -> dict[str, object]:
        """Send a request, bounding attempts by the optional monotonic deadline."""
        fields = {name: value for name, value in fields.items() if value is not None}
        url = "http://localhost" + path
        headers = {}
        if self._session is not None:
            window = self._session
            headers["Authorization"] = f"Bearer {window.name}@{window.handle}.{window.secret}"
        elif self._owner_token is not None:
            if method != "POST" or path not in {"/owner/open", "/down"}:
                raise InvalidInput()
            headers["Authorization"] = f"Owner {self._owner_token}"
        data = None
        if method == "GET" and fields:
            url += "?" + urlencode(fields)
        if method == "POST":
            headers["Content-Type"] = "application/json"
            data = json.dumps(fields, ensure_ascii=False).encode("utf-8")
        request = Request(url, data, headers, method=method)
        cause = fields.get("cause")
        reclaim = method == "POST" and _RECLAIM.fullmatch(path) is not None
        safe_to_replay = method == "GET" or (
            method == "POST" and (
                # Replaying ack --all would include deliveries beyond the first snapshot.
                (path == "/ack" and "event_ids" in fields)
                or path in {"/wake/disable", "/wake/parent-route"}
                or _CLAIM_CHECK_OR_RENEW.fullmatch(path) is not None or _PICKUP.fullmatch(path) is not None
                or _CANCEL.fullmatch(path) is not None
                or (not reclaim and not path.startswith("/docs/") and isinstance(cause, str) and bool(cause))
            )
        )
        timeout = 40.0 if path == "/wait" else 10.0
        for delay in (*_RETRY_DELAYS, None):
            remaining = timeout if deadline is None else deadline - monotonic()
            if remaining <= 0:
                break
            try:
                return self._send(request, timeout=min(timeout, remaining))
            except NotAllowed as error:
                if (error.details.get("reason") == "other_worktree" and method == "POST"
                        and _TAKEOVER.fullmatch(path) and isinstance(claim := fields.get("from_claim"), str)):
                    error.details["takeover_from_claim"] = claim
                raise
            except (URLError, ConnectionResetError) as error:
                if isinstance(error, URLError) and not isinstance(error.reason, ConnectionResetError):
                    raise _unreachable(error.reason) from None
                if reclaim:
                    raise Busy(ambiguous_write=True, reclaim_lost=True) from None
                if not safe_to_replay:
                    raise Busy(ambiguous_write=True) from None
            except _Overloaded:
                pass
            except OSError as error:
                raise _unreachable(error) from None
            except (HTTPException, ValueError):
                raise InvalidResponse() from None
            if delay is not None:
                if deadline is not None:
                    delay = min(delay, max(0.0, deadline - monotonic()))
                sleep(delay)
        raise Busy()

    def _send(self, request: Request, *, timeout: float) -> dict[str, object]:
        try:
            with self._opener.open(request, timeout=timeout) as reply:
                if _check_build.get() is not None:
                    _compare_build(reply.headers.get(BUILD_HEADER))
                return _json_object(reply)
        except HTTPError as error:
            with error:
                if 300 <= error.code < 400:
                    raise InvalidResponse() from None
                payload = _json_object(cast(BinaryIO, error))
                if (error.code, payload.get("error")) == (503, "too_many_connections"):
                    raise _Overloaded() from None
                if _check_build.get() is not None and error.headers is not None:
                    _compare_build(error.headers.get(BUILD_HEADER), successful=False)
                raise self._domain_error(payload) from None

    def _domain_error(self, payload: dict[str, object]) -> BoardError:
        code = payload.get("error")
        if code == "no_change":
            from . import store_docs

            return store_docs.NoChange()
        if code == "doc_conflict":
            from . import store_docs

            info = payload.get("details")
            if isinstance(info, dict):
                base, current, diff = info.get("base"), info.get("current_version"), info.get("diff")
                if type(base) is int and type(current) is int and 0 < base < current < 2**63 and isinstance(diff, str):
                    try:
                        if len(diff.encode()) <= 512 * 1024:
                            return store_docs.DocConflict(base=base, current_version=current, diff=diff)
                    except UnicodeError:
                        pass
            return InvalidResponse()
        if code == RoleChanged.code:
            holder, generation = payload.get("holder"), payload.get("generation")
            if (holder is None or isinstance(holder, str)) and type(generation) is int:
                return RoleChanged(holder=holder, generation=generation)
            return InvalidResponse()
        if code == InvalidInput.code and payload.get("reason") == "vague_name":
            from .agent_kinds import safe_suggestion
            if suggestion := safe_suggestion(payload.get("suggestion")):
                return InvalidInput(reason="vague_name", suggestion=suggestion)
            return InvalidResponse()
        if code == NotAllowed.code:
            details = {}
            if isinstance(channel := payload.get("control_channel"), str):
                details["control_channel"] = channel
            if (reason := error_reason(NotAllowed.code, payload.get("reason"))) is not None:
                details["reason"] = reason
            return NotAllowed(**details)
        if code == ClaimLost.code:
            return ClaimLost(**{
                field: value.replace(self._session.secret, "[redacted]") if self._session else value
                for field in ("agent", "worktree")
                if isinstance(value := payload.get(field), str)
            })
        if code == FilesOverlap.code and isinstance(task_id := payload.get("task_id"), str) and re.fullmatch(r"T[1-9][0-9]{0,18}", task_id):
            return FilesOverlap(task_id=task_id)
        if code == NotInTeam.code:
            from .store_roles import public_refusal, refusal_text

            fields = public_refusal(payload)
            if not fields:
                return NotInTeam()
            return NotInTeam(refusal_text(fields["task"], fields.get("team"), fields["agent"], fields["role"]), **fields)
        return _ERRORS.get(code, InvalidResponse)() if isinstance(code, str) else InvalidResponse()
