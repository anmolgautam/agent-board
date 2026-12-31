"""HTTP client for the local Agent Board."""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from errno import EAGAIN, ECONNREFUSED, ENOENT
from http.client import HTTPConnection, HTTPException, HTTPResponse, IncompleteRead
import json
from pathlib import Path
import random
import re
import socket
import sys
from time import monotonic, sleep
from typing import IO, TYPE_CHECKING, BinaryIO, cast
from urllib.error import HTTPError, URLError
from urllib.parse import unquote_to_bytes, urlencode
from urllib.request import HTTPHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener

from . import BUILD_HEADER, TOOLS_HEADER, attachment_envelope, build_id, wrong_folder
from .attachment_types import MAX_ATTACHMENT_BYTES, normalize_filename
from .auth import RotationFailed, RotationPending, Unauthorized
from .errors import (
    AttachmentQuotaExceeded, AttachmentsScopeUnsupported, AttachmentTooLarge, AttachmentTypeRefused, AttachmentUnavailable,
    WrongRepo, WrongBranch, BranchRequired, NotGitRoot, TooManyWaiters,
    LeadTaken, TeamTaken, RoleChanged, NotInTeam, LeadCannotBuild, HoldsClaim, FilesOverlap, ClaimChanged,
    NoRoute, NoTeam, NotATask, UseDocCommand, SlotExpired, SlotFull, SlotLost, error_reason, error_why, open_request, recovery_fields,
    AlreadyClaimed, AlreadyExists, BlankText, BoardError, Busy, CauseReused, ClaimLost, CoordinatorTaken, InvalidInput,
    InvalidTransition, NameTaken, NoClaim, NoReviewer, NoSession, NotAllowed, NotFound, SandboxDenied, SessionReplaced, IdentityConflict,
    StalePass, StalePickup, StaleVerdict, TooLarge, TooManyQuestions, WorktreeInUse, WorktreeMismatch,
    MembershipUnchecked, ReservationExpired, ResyncRequired, StartCommitUnavailable,
)
from .paths import LocalFiles, OwnerFilePermissions, Paths
from .release import ReleaseStatus, check_release, response_build
from .store_common import MAX_PAGE_SIZE
from .store_identity import Session
from .store_signoff import blocking_reviewer

if TYPE_CHECKING:
    from _typeshed import ReadableBuffer, SupportsRead, WriteableBuffer

    type _HttpBody = SupportsRead[bytes] | Iterable[ReadableBuffer] | ReadableBuffer

_RETRY_DELAYS = (0.05, 0.1)
_MAX_WAIT_RETRY_SECONDS = 5
_check_build: ContextVar[bool | None] = ContextVar("check_build", default=None)
# Set by whole_deadline: bounds each request on this thread down to every socket send and receive.
_whole_deadline: ContextVar[float | None] = ContextVar("whole_deadline", default=None)
_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_TAKEOVER = re.compile(r"/tasks/T[1-9][0-9]*/takeover")
_RECLAIM = re.compile(r"/tasks/[^/]+/reclaim")
_CANCEL = re.compile(r"/tasks/T[1-9][0-9]*/cancel")
_PICKUP = re.compile(r"/events/e-[1-9][0-9]*/pickup")
_CLAIM_CHECK_OR_RENEW = re.compile(r"/tasks/T[1-9][0-9]*/(?:renew|claim/check|claim/status)")
# Writes the board replays exactly once per operation key (see store op_keys).
_KEYED = re.compile(r"/join|/tasks/[^/]+/(?:post|ask)")
# Provenance only: names the MCP process that sent a request, never who acts.
CONNECTION_HEADER = "X-Board-Connection"
_CONNECTION = re.compile(r"c-[0-9a-f]{12}\.[0-9a-f]{64}")


@contextmanager
def check_server_build(*, check_skills: bool = False) -> Iterator[None]:
    """Check the first server build reply and optionally compare the local skill."""
    token = _check_build.set(check_skills)
    try:
        yield
    finally:
        _check_build.reset(token)


@contextmanager
def whole_deadline(deadline: float) -> Iterator[None]:
    """End every request made inside the block on this thread by ``deadline`` (monotonic).

    Unlike a request's own deadline, which bounds attempts and retry pauses, this makes the time
    left the only clock for each socket send and receive: the per-operation timeout does not
    apply, and a reply that drips slowly is cut off. In the CLI only the first look of ``board init`` sets it.
    """
    token = _whole_deadline.set(deadline)
    try:
        yield
    finally:
        _whole_deadline.reset(token)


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
    if isinstance(error, OSError) and error.errno == ECONNREFUSED:
        return Unreachable(socket_refused=True)
    if isinstance(error, OSError) and error.errno == ENOENT:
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
        IdentityConflict, InvalidTransition, MethodNotAllowed, NameTaken, NoClaim, NoReviewer, NoSession, NotAllowed, NotFound,
        NotATask, UseDocCommand, SlotExpired, SlotFull, SlotLost, NoRoute, NoTeam, WrongRepo, WrongBranch, BranchRequired, NotGitRoot,
        LeadTaken, TeamTaken, RoleChanged, NotInTeam, LeadCannotBuild, HoldsClaim, FilesOverlap, ClaimChanged,
        SessionReplaced, StalePass, StalePickup, StaleVerdict, StorageError, TooLarge, TooManyQuestions, Unauthorized, WorktreeInUse, WorktreeMismatch,
        TooManyWaiters, AttachmentQuotaExceeded, AttachmentsScopeUnsupported, AttachmentTooLarge, AttachmentTypeRefused, AttachmentUnavailable,
        MembershipUnchecked, ReservationExpired, ResyncRequired, StartCommitUnavailable,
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
    return _decode_object(data)


def _decode_object(data: bytes) -> dict[str, object]:
    try:
        value: object = json.loads(data)
    except (ValueError, RecursionError):
        raise InvalidResponse() from None
    if not isinstance(value, dict):
        raise InvalidResponse()
    return value


class _DeadlineSocket(socket.socket):
    """A Unix stream socket whose every blocking send and receive ends by one monotonic deadline.

    The time left is the only clock: the per-operation timeout does not apply, so a slow reply
    inside the budget passes and a silent or dripping peer is cut off at the deadline. No thread
    watches it.
    """

    def __init__(self, deadline: float) -> None:
        super().__init__(socket.AF_UNIX, socket.SOCK_STREAM)
        self._deadline = deadline

    def _bound(self) -> None:
        remaining = self._deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError()
        self.settimeout(remaining)

    def recv_into(self, buffer: "WriteableBuffer", nbytes: int = 0, flags: int = 0, /) -> int:
        self._bound()
        return super().recv_into(buffer, nbytes, flags)

    def recv(self, bufsize: int, flags: int = 0, /) -> bytes:
        self._bound()
        return super().recv(bufsize, flags)

    def sendall(self, data: "ReadableBuffer", flags: int = 0, /) -> None:
        self._bound()
        super().sendall(data, flags)

    def send(self, data: "ReadableBuffer", flags: int = 0, /) -> int:
        self._bound()
        return super().send(data, flags)


class _BoundedRequest(Request):
    """A request whose socket operations all end by ``deadline`` (monotonic)."""

    def __init__(self, url: str, data: bytes | tuple[bytes, ...] | None, headers: dict[str, str], *,
                 method: str, deadline: float) -> None:
        super().__init__(url, data, headers, method=method)
        self.deadline = deadline


class UnixConnection(HTTPConnection):
    """Speak HTTP over the private board socket; an optional deadline bounds every socket operation."""

    def __init__(self, path: Path, timeout: float, *, deadline: float | None = None) -> None:
        super().__init__("localhost", timeout=timeout)
        self.path = path
        self.deadline = deadline

    def connect(self) -> None:
        deadline = monotonic() + (2.0 if self.timeout is None else min(2.0, self.timeout))
        delay = 0.025
        while True:
            peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) if self.deadline is None else _DeadlineSocket(self.deadline)
            try:
                peer.settimeout(max(0.0, deadline - monotonic()))
                peer.connect(str(self.path))
                peer.settimeout(self.timeout)
            except PermissionError:
                peer.close()
                raise SandboxDenied() from None
            except OSError as error:
                peer.close()
                # A full Linux Unix-socket backlog reports EAGAIN before any request is sent.
                if not isinstance(error, ConnectionRefusedError) and error.errno != EAGAIN:
                    raise
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise
                sleep(min(remaining, random.uniform(delay / 2, delay)))  # noqa: S311 -- retry jitter
                if monotonic() >= deadline:
                    raise
                delay = min(0.4, delay * 2)
            else:
                self.sock = peer
                return


class _AttachmentConnection(UnixConnection):
    _write_failure: ConnectionError | None = None

    def endheaders(self, message_body: "_HttpBody | None" = None, *, encode_chunked: bool = False) -> None:
        try:
            super().endheaders(message_body, encode_chunked=encode_chunked)
        except (BrokenPipeError, ConnectionResetError) as error:
            if self.sock is None:
                raise
            # urllib closes the connection on a request error. Give it a chance
            # to read the board's early refusal from this same connection first.
            self._write_failure = error

    def getresponse(self) -> HTTPResponse:
        failure = self._write_failure
        if failure is None:
            return super().getresponse()
        try:
            reply = super().getresponse()
        except (OSError, HTTPException):
            raise failure from None
        if 400 <= reply.status < 600:
            return reply
        reply.close()
        raise failure


class _UnixHandler(HTTPHandler):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path

    def http_open(self, req: Request) -> HTTPResponse:
        connection_type = _AttachmentConnection if req.get_header("Content-type") == attachment_envelope.MEDIA_TYPE else UnixConnection
        deadline = req.deadline if isinstance(req, _BoundedRequest) else None

        def connection(host: str, /, *, port: int | None = None, timeout: float = 10.0,
                       source_address: tuple[str, int] | None = None, blocksize: int = 8192) -> UnixConnection:
            return connection_type(self.path, timeout, deadline=deadline)
        return self.do_open(connection, req)


def _attachment_response(reply: HTTPResponse) -> dict[str, object]:
    lengths = reply.headers.get_all("Content-Length", [])
    dispositions = reply.headers.get_all("Content-Disposition", [])
    if (reply.chunked or len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]{0,7}", lengths[0])
            or int(lengths[0]) > MAX_ATTACHMENT_BYTES or len(dispositions) != 1):
        raise InvalidResponse()
    match = re.fullmatch(r"""attachment; filename="[A-Za-z0-9._ -]+"; filename\*=UTF-8''([A-Za-z0-9_.~%-]+)""", dispositions[0])
    if match is None or re.search(r"%(?![a-fA-F0-9]{2})", match[1]):
        raise InvalidResponse()
    try:
        filename = normalize_filename(unquote_to_bytes(match[1]).decode("utf-8"))
        content = reply.read(int(lengths[0]))
    except (UnicodeDecodeError, AttachmentTypeRefused, IncompleteRead):
        raise InvalidResponse() from None
    if len(content) != int(lengths[0]):
        raise InvalidResponse()
    return {"filename": filename, "bytes": content}


class Client:
    """Call the local Unix API using a selected window's credential."""

    def __init__(
        self, path: Path | None = None, session: Session | None = None, *, owner_token: str | None = None,
        connection: str | None = None, tools_version: str | None = None,
    ) -> None:
        if (session is not None and owner_token is not None) or (connection is not None and _CONNECTION.fullmatch(connection) is None):
            raise InvalidInput()
        self._wait_retry_at: float | None = None
        self._session = session
        self._owner_token = owner_token
        self._connection = connection
        self._tools_version = tools_version
        self._opener = build_opener(ProxyHandler({}), _UnixHandler(path or Paths().socket), _NoRedirect())

    def request(
        self, method: str, path: str, /, *, deadline: float | None = None, **fields: object,
    ) -> dict[str, object]:
        """Send a request, bounding attempts by the optional monotonic deadline."""
        if path not in {"/wait", "/wait/stream"}:
            return self._request(method, path, deadline=deadline, **fields)

        admission_end = deadline
        if path == "/wait":
            seconds = fields.get("timeout", 30)
            try:
                duration = min(30.0, float(seconds)) if isinstance(seconds, (int, float, str)) else 30.0
            except (ValueError, OverflowError):
                duration = 30.0  # Leave input validation to the ordinary request path.
            poll_end = monotonic() + duration
            admission_end = poll_end if deadline is None else min(poll_end, deadline)
        while True:
            if self._wait_retry_at is not None:
                # A listen poll can expire during backoff. Its next poll inherits the retry time.
                wake = self._wait_retry_at if admission_end is None else min(self._wait_retry_at, admission_end)
                pause = wake - monotonic()
                if pause > 0:
                    sleep(pause)
                if admission_end is not None:
                    remaining = admission_end - monotonic()
                    if remaining <= 0:
                        return {"timeout": True}
                    fields["timeout"] = remaining
            try:
                page = self._request(method, path, deadline=deadline, **fields)
            except TooManyWaiters as error:
                if self._wait_retry_at is None:
                    print("too_many_waiters All wait slots are in use.", file=sys.stderr, flush=True)
                base = error.details.get("retry_after", 1)
                pause = min(_MAX_WAIT_RETRY_SECONDS, base + random.uniform(0, 0.5))  # noqa: S311 -- retry jitter
                self._wait_retry_at = monotonic() + pause
            else:
                self._wait_retry_at = None
                return page

    def open_connection(self) -> str:
        """Ask the board for a process connection and return its ``id.secret`` proof."""
        reply = self.request("POST", "/connections")
        connection_id, secret = reply.get("id"), reply.get("secret")
        if reply.keys() != {"id", "secret"} or not isinstance(connection_id, str) or not isinstance(secret, str):
            raise InvalidResponse()
        token = f"{connection_id}.{secret}"
        if _CONNECTION.fullmatch(token) is None:
            raise InvalidResponse()
        return token

    def close_connection(self) -> None:
        """End this client's connection so the board frees its slot."""
        if self._connection is None:
            raise InvalidInput()
        self.request("POST", "/connections/close")

    def inbox(self, *, after: str | None = None, limit: int | None = None) -> dict[str, object]:
        """Read unacked deliveries oldest first without waiting, replacing a listener or acknowledging."""
        return self.request("GET", "/inbox", after=after, limit=limit)

    def request_with_attachments(
        self, path: str, fields: dict[str, object], files: attachment_envelope.FileBytes,
    ) -> dict[str, object]:
        """Send an immutable versioned bundle using the ordinary mutation replay policy."""
        if not files:
            raise InvalidInput()
        return self._send_fields("POST", path, fields, deadline=None, bundle=files)

    def get_attachment(self, attachment_id: str) -> tuple[str, bytes]:
        """Return a complete authenticated download and its checked suggested basename."""
        if not re.fullmatch(r"a-[1-9][0-9]{0,18}", attachment_id):
            raise InvalidInput()
        result = self.request("GET", f"/attachments/{attachment_id}")
        name, data = result.get("filename"), result.get("bytes")
        if not isinstance(name, str) or not isinstance(data, bytes):
            raise InvalidResponse()
        return name, data

    def _request(
        self, method: str, path: str, /, *, deadline: float | None, **fields: object,
    ) -> dict[str, object]:
        return self._send_fields(method, path, fields, deadline=deadline)

    def _send_fields(
        self, method: str, path: str, fields: dict[str, object], *, deadline: float | None,
        bundle: attachment_envelope.FileBytes = (),
    ) -> dict[str, object]:
        fields = {name: value for name, value in fields.items() if value is not None}
        url = "http://localhost" + path
        headers = {}
        if self._session is not None:
            window = self._session
            headers["Authorization"] = f"Bearer {window.name}@{window.handle}.{window.secret}"
        elif self._owner_token is not None:
            owner_writes = {"/owner/open", "/owner/repo/attach", "/owner/wake/approve", "/owner/wake/move", "/owner/wake/resume", "/down",
                            "/slots/force-release", "/attachments/prune"}
            if (method, path) not in {("GET", "/slots/who"), ("GET", "/owner/status")} and (method != "POST" or path not in owner_writes):
                raise InvalidInput()
            headers["Authorization"] = f"Owner {self._owner_token}"
        if self._connection is not None:
            headers[CONNECTION_HEADER] = self._connection
        if self._tools_version is not None:
            headers[TOOLS_HEADER] = self._tools_version
        data: bytes | tuple[bytes, ...] | None = None
        if method == "GET" and fields:
            url += "?" + urlencode(fields)
        if bundle:
            data = attachment_envelope.encode(fields, bundle)
            headers["Content-Type"] = attachment_envelope.MEDIA_TYPE
            headers["Content-Length"] = str(sum(map(len, data)))
        elif method == "POST":
            headers["Content-Type"] = "application/json"
            data = json.dumps(fields, ensure_ascii=False).encode("utf-8")
        if (whole := _whole_deadline.get()) is None:
            request = Request(url, data, headers, method=method)
        else:
            deadline = whole if deadline is None else min(deadline, whole)
            request = _BoundedRequest(url, data, headers, method=method, deadline=deadline)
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
                or (_KEYED.fullmatch(path) is not None and isinstance(op_key := fields.get("op_key"), str) and bool(op_key))
            )
        )
        timeout = 40.0 if bundle or path.startswith("/attachments/") or path in {"/wait", "/wait/stream", "/wake/channel/next"} else 10.0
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

    def wait_stream(
        self, *, after: int | None = None, page_size: int = 16, timeout: float = 30, retry_delay: float = 1,
    ) -> Iterator[dict[str, object]]:
        """Follow new inbox deliveries, replaying incomplete reads from the last consumed page."""
        if ((after is not None and (type(after) is not int or not 0 <= after < 2**63))
                or type(page_size) is not int or not 1 <= page_size <= MAX_PAGE_SIZE
                or not 0 < timeout <= 30 or not 0.1 <= retry_delay <= 30):
            raise InvalidInput()
        while True:
            started = monotonic()
            try:
                page = self.request("GET", "/wait/stream", after=after, limit=page_size, timeout=timeout)
            except (Unreachable, Busy):
                sleep(retry_delay)
                continue
            if page == {"timeout": True}:
                # Shutdown can end a long poll early, before the socket stops accepting.
                pause = min(timeout, retry_delay) - (monotonic() - started)
                if pause > 0:
                    sleep(pause)
                continue
            if page == {"replaced": True}:
                yield page
                return
            cursor = page.get("cursor")
            entries = page.get("entries")
            if (type(cursor) is not int or not 0 <= cursor < 2**63 or not isinstance(entries, list)
                    or len(entries) > page_size or (after is None and entries) or (after is not None and cursor <= after)):
                raise InvalidResponse()
            previous = after if after is not None else 0
            for entry in entries:
                position = entry.get("cursor") if isinstance(entry, dict) else None
                if type(position) is not int or not previous < position <= cursor:
                    raise InvalidResponse()
                previous = position
            yield from entries
            after = cursor

    def _send(self, request: Request, *, timeout: float) -> dict[str, object]:
        try:
            with self._opener.open(request, timeout=timeout) as reply:
                if _check_build.get() is not None:
                    _compare_build(reply.headers.get(BUILD_HEADER))
                if request.method == "GET" and re.fullmatch(r"/attachments/a-[1-9][0-9]{0,18}", request.selector):
                    return _attachment_response(reply)
                if request.selector.partition("?")[0] == "/wait/stream":
                    if reply.length is None:
                        # A restart can cut the reply between its status and length header.
                        if not reply.chunked and not reply.read(1):
                            raise Unreachable()
                        raise InvalidResponse()
                    if reply.length > _MAX_RESPONSE_BYTES:
                        raise InvalidResponse()
                    try:
                        return _decode_object(reply.read())
                    except IncompleteRead:
                        raise Unreachable() from None
                try:
                    return _json_object(reply)
                except InvalidResponse:
                    if request.selector == "/wait" and reply.length:
                        raise Unreachable() from None  # The service stopped in the middle of its reply.
                    raise
        except HTTPError as error:
            with error:
                if 300 <= error.code < 400:
                    raise InvalidResponse() from None
                payload = _json_object(cast(BinaryIO, error))
                if (error.code, payload.get("error")) == (503, "too_many_connections"):
                    raise _Overloaded() from None
                if _check_build.get() is not None and error.headers is not None:
                    _compare_build(error.headers.get(BUILD_HEADER), successful=False)
                refusal = self._domain_error(payload)
                if isinstance(refusal, TooManyWaiters):
                    if error.code != 503:
                        raise InvalidResponse() from None
                    raw = error.headers.get("Retry-After", "") if error.headers is not None else ""
                    if re.fullmatch(r"[0-9]+", raw):
                        digits = raw.lstrip("0")
                        seconds = _MAX_WAIT_RETRY_SECONDS if len(digits) > 1 else int(digits or "0")
                        refusal.details["retry_after"] = max(0.1, min(seconds, _MAX_WAIT_RETRY_SECONDS))
                raise refusal from None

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
            if (why := error_why(code, payload.get("why"))) is not None:
                details["why"] = why
                if reviewer := blocking_reviewer(code, payload):
                    details["reviewer"] = reviewer
            details.update(recovery_fields(code, payload))
            return NotAllowed(**details)
        if code == ClaimLost.code:
            return ClaimLost(**{
                field: value.replace(self._session.secret, "[redacted]") if self._session else value
                for field in ("agent", "worktree")
                if isinstance(value := payload.get(field), str)
            })
        if code == FilesOverlap.code and isinstance(task_id := payload.get("task_id"), str) and re.fullmatch(r"T[1-9][0-9]{0,18}", task_id):
            return FilesOverlap(task_id=task_id)
        if code == WrongRepo.code:
            wrong_repo = WrongRepo()
            wrong_repo.details.update(wrong_folder.public(payload))
            return wrong_repo
        if code == NotInTeam.code:
            from .store_roles import public_refusal, public_refusal_text

            fields = public_refusal(payload)
            if not fields:
                return NotInTeam()
            return NotInTeam(public_refusal_text(fields), **fields)
        if not isinstance(code, str):
            return InvalidResponse()
        error = _ERRORS.get(code, InvalidResponse)()
        if (reason := error_reason(code, payload.get("reason"))) is not None:
            error.details["reason"] = reason
        if (why := error_why(code, payload.get("why"))) is not None:
            error.details["why"] = why
            error.details.update(open_request(payload))
        error.details.update(recovery_fields(code, payload))
        return error
