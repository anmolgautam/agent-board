"""Local HTTP server for the Agent Board pilot."""

from collections.abc import Callable, Sequence
from contextlib import ExitStack, suppress
from dataclasses import dataclass, replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BufferedReader, RawIOBase
from ipaddress import ip_address
from itertools import batched, count
import json
import logging
import math
import os
from pathlib import Path
import re
import select
import signal
import socket
from socketserver import TCPServer, ThreadingMixIn, UnixStreamServer
import sqlite3
import sys
from threading import BoundedSemaphore, Condition, Event, Lock, Thread, current_thread, main_thread
from time import monotonic
from typing import TYPE_CHECKING, Self, TypeVar, cast
from urllib.parse import parse_qs

from . import BUILD_HEADER, api, api_pickup, build_id, lease_presence, server_presence, web
from .api import dispatch, join
from .auth import RequestAuth, Unauthorized, session_proof
from .clock import Clock
from .errors import (
    WrongRepo, WrongBranch, BranchRequired, NotGitRoot,
    LeadTaken, TeamTaken, RoleChanged, NotInTeam, LeadCannotBuild, HoldsClaim, FilesOverlap, ClaimChanged,
    NoRoute, NoTeam, NotATask, UseDocCommand,
    AlreadyClaimed, AlreadyExists, BlankText, BoardError, Busy, CauseReused, ClaimLost, InvalidInput,
    CoordinatorTaken, InvalidTransition, NameTaken, NoClaim, NoReviewer, NoSession, NotAllowed, NotFound,
    PickupRuntimeStartFailed, TooManyWaiters,
    SessionReplaced, StalePass, StalePickup, StaleVerdict, TooLarge, TooManyQuestions, WorktreeInUse, WorktreeMismatch, error_reason,
)
from .paths import LocalFiles, Paths
from .pickup_runtime import PickupRuntime
from .presence import SeenObservation, WaitEpisode, WaitTicket, waiting_since
from .store import Claim, Store
from . import store_threads
from .store_common import MAX_PAGE_SIZE, _id_number, _optional_event_id, thread_subject
from .store_records import _PUBLIC_TYPES
from .store_identity import Session
from .web_workers import LegacyWorkers

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer
    from .store_presence import WhoPage
    from .web_api.context import ApiState
    from .web_runtime import WebRuntime

_Page = TypeVar("_Page")
_LOG = logging.getLogger(__name__)
OWNER_SIGN_IN = "Owner: run board open in your own terminal."
_MAX_BODY_BYTES = 64 * 1024
# Six JSON bytes per escaped control character, plus ordinary request metadata.
_MAX_DOC_REQUEST_BYTES = 6 * 262144 + _MAX_BODY_BYTES
_MAX_TASK_BODY_BYTES = 160 * 1024
_MAX_CONNECTIONS = 64
_REQUEST_READ_SECONDS = 5.0
_RESPONSE_WRITE_SECONDS = 5.0
_MAX_WAIT_SECONDS = 30.0
_WAIT_RECHECK_SECONDS = 1.0
_SEEN_FLUSH_SECONDS = 30.0
_WAIT_EVENT_TYPES = api.INBOX_EVENT_TYPES
_OVERLOAD_BODY = b'{"error":"too_many_connections"}'
_OVERLOAD_RESPONSE = (
    b"HTTP/1.0 503 Service Unavailable\r\n"
    b"Content-Type: application/json\r\n"
    b"Cache-Control: no-store\r\n"
    b"Connection: close\r\n"
    + f"Content-Length: {len(_OVERLOAD_BODY)}\r\n\r\n".encode("ascii")
    + _OVERLOAD_BODY
)
_STATUS_BY_CODE: dict[str, HTTPStatus] = {
    TooManyWaiters.code: HTTPStatus.SERVICE_UNAVAILABLE,
    NoTeam.code: HTTPStatus.NOT_FOUND,
    WrongRepo.code: HTTPStatus.FORBIDDEN,
    WrongBranch.code: HTTPStatus.CONFLICT,
    BranchRequired.code: HTTPStatus.BAD_REQUEST,
    NotGitRoot.code: HTTPStatus.BAD_REQUEST,
    NotInTeam.code: HTTPStatus.FORBIDDEN,
    LeadCannotBuild.code: HTTPStatus.FORBIDDEN,
    NoSession.code: HTTPStatus.UNAUTHORIZED,
    Unauthorized.code: HTTPStatus.UNAUTHORIZED,
    NotAllowed.code: HTTPStatus.FORBIDDEN,
    NotFound.code: HTTPStatus.NOT_FOUND,
    InvalidInput.code: HTTPStatus.BAD_REQUEST,
    BlankText.code: HTTPStatus.BAD_REQUEST,
    "doc_conflict": HTTPStatus.CONFLICT,
    "no_change": HTTPStatus.CONFLICT,
    TooLarge.code: HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
    Busy.code: HTTPStatus.SERVICE_UNAVAILABLE,
    **{error.code: HTTPStatus.CONFLICT for error in (
        AlreadyClaimed, AlreadyExists, CauseReused, ClaimLost, CoordinatorTaken, InvalidTransition, NameTaken, NoClaim, NoReviewer,
        NoRoute, NotATask, UseDocCommand, LeadTaken, TeamTaken, RoleChanged, HoldsClaim, FilesOverlap, ClaimChanged,
        SessionReplaced, StalePass, StalePickup, StaleVerdict, TooManyQuestions, WorktreeInUse, WorktreeMismatch,
    )},
}


def _query(raw: str) -> dict[str, str]:
    try:
        values = parse_qs(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=8,
                          errors="strict")
    except ValueError as error:
        raise InvalidInput() from error
    if any(len(items) != 1 for items in values.values()):
        raise InvalidInput()
    return {key: items[0] for key, items in values.items()}


def _timeout(query: dict[str, str]) -> float:
    if query.keys() - {"timeout", "type", "task"}:
        raise InvalidInput()
    try:
        seconds = float(query.get("timeout", str(_MAX_WAIT_SECONDS)))
    except ValueError as error:
        raise InvalidInput() from error
    if not math.isfinite(seconds) or seconds < 0:
        raise InvalidInput()
    return min(seconds, _MAX_WAIT_SECONDS)


@dataclass(slots=True)
class _StreamPage:
    after: int | None
    limit: int

    @classmethod
    def parse(cls, query: dict[str, str]) -> "_StreamPage":
        after = query.pop("after", None)
        cursor = None if after is None else _bounded_integer(after, 0, 2**63 - 1)
        return cls(cursor, _bounded_integer(query.pop("limit", "16"), 1, MAX_PAGE_SIZE))

    def read(self, store: Store, session: Session) -> dict[str, object] | None:
        store.expire_due()
        with store._read():
            actor = store.authenticate(session).name
            db = store._db
            if self.after is None:
                rows = db.execute(
                    """SELECT i.rowid AS cursor,e.thread_id,t.kind FROM inbox i NOT INDEXED
                       CROSS JOIN events e ON e.id=i.event_id CROSS JOIN threads t ON t.id=e.thread_id
                       WHERE i.rowid <= (SELECT max(rowid) FROM inbox WHERE agent=?) AND i.agent=?
                       ORDER BY i.rowid DESC""", (actor, actor),
                )
            else:
                # A handover can add a delivery for an older event. Seek by insertion order.
                rows = db.execute(
                    """SELECT i.rowid AS cursor,e.*,t.kind FROM inbox i NOT INDEXED
                       CROSS JOIN events e ON e.id=i.event_id CROSS JOIN threads t ON t.id=e.thread_id
                       WHERE i.rowid>? AND i.agent=? ORDER BY i.rowid""", (self.after, actor),
                )
            # The SQLite cursor seeks in rowid order without sorting or buffering the backlog.
            for batch in batched(rows, 1 if self.after is None else self.limit):
                entries = []
                visible: dict[str, bool] = {}
                for row in batch:
                    subject = thread_subject(row["kind"], row["thread_id"])
                    if subject not in visible:
                        try:
                            store_threads.lookup(store, actor, subject, discussion=True, reading=True)
                        except (NotAllowed, NotFound):
                            visible[subject] = False
                        else:
                            visible[subject] = True
                    if not visible[subject]:
                        continue
                    if self.after is None:
                        return {"cursor": row["cursor"], "entries": []}
                    entries.append({
                        "cursor": row["cursor"], "id": f"e-{row['id']}", "subject": subject,
                        "type": _PUBLIC_TYPES.get(row["type"], row["type"]), "author": row["author"],
                        "state": row["state"], "cause": _optional_event_id(row["cause"]),
                        "created_at": row["created_at"], "data": json.loads(row["data"]),
                    })
                if entries:
                    return {"cursor": entries[-1]["cursor"], "entries": entries}
            if self.after is None:
                return {"cursor": 0, "entries": []}
            # Rechecks in this parked request can skip traffic already examined in this snapshot.
            # This internal position never goes on the wire, including for a hidden-only page.
            self.after = max(self.after, db.execute("SELECT coalesce(max(rowid),0) FROM inbox").fetchone()[0])
            return None


def _bounded_integer(raw: str, low: int, high: int) -> int:
    if not re.fullmatch(r"[0-9]{1,19}", raw) or not low <= int(raw) <= high:
        raise InvalidInput()
    return int(raw)


# The deadline is per connection, which equals per request while the server speaks HTTP/1.0.
# Reset it per request if keep-alive is ever turned on.
class _DeadlineReader(RawIOBase):
    def __init__(self, connection: socket.socket, deadline: float) -> None:
        self._connection = connection
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: "WriteableBuffer", /) -> int:
        # Buffered reads can issue several receives. Recompute the budget for each one.
        remaining = self._deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError()
        self._connection.settimeout(remaining)
        return self._connection.recv_into(buffer)


class _Handler(BaseHTTPRequestHandler):
    server: "_BoardServer | _UnixServer"
    _seen: SeenObservation | None

    def setup(self) -> None:
        self.board = self.server.board
        deadline = monotonic() + _REQUEST_READ_SECONDS
        super().setup()
        self.rfile.close()
        self.rfile = BufferedReader(_DeadlineReader(self.connection, deadline))

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0].lower() not in self.server.allowed_hosts:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return False
        return True

    def do_GET(self) -> None:
        self._dispatch(write=False)

    def do_POST(self) -> None:
        self._dispatch(write=True)

    def log_message(self, format: str, *args: object) -> None:
        # The standard access log includes the login key in the request line.
        pass

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        # Protocol errors must also avoid reflecting the original request.
        if code == HTTPStatus.NOT_IMPLEMENTED:
            methods = "GET" if isinstance(self.server, _BoardServer) else "GET, POST"
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "method_not_allowed"}, Allow=methods)
        else:
            self._send(code, {"error": "invalid_input"})

    def _send(self, status: int, payload: dict[str, object] | str | None = None, /, **headers: str) -> None:
        self.connection.settimeout(_RESPONSE_WRITE_SECONDS)
        if isinstance(payload, str):
            body = payload.encode("utf-8")
            headers["Content-Type"] = "text/html; charset=utf-8"
        elif payload is not None:
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        else:
            body = b""
        self.send_response(status)
        if isinstance(self.server, _UnixServer):
            self.send_header(BUILD_HEADER, self.board.build_id)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(body)

    def _body_size(self, limit: int) -> int:
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding") or len(lengths) > 1:
            raise InvalidInput()
        if not lengths:
            return 0
        if not re.fullmatch("[0-9]+", lengths[0]):
            raise InvalidInput()
        # Strip leading zeroes so even an unusually long length can be checked without conversion.
        digits = lengths[0].lstrip("0")
        if len(digits) > len(str(limit)):
            raise TooLarge()
        size = int(digits or "0")
        if size > limit:
            raise TooLarge()
        return size

    def _body(self, size: int) -> dict[str, object]:
        if not size:
            return {}
        data = self.rfile.read(size)
        if len(data) != size:
            raise InvalidInput()
        try:
            text = data.decode("utf-8")
            values: object = json.loads(text)
        except (ValueError, RecursionError) as error:
            raise InvalidInput() from error
        if not isinstance(values, dict):
            raise InvalidInput()
        return values

    def _page(self, path: str, raw_query: str) -> None:
        from .web_legacy import render_owner_page

        response = render_owner_page(self.board, self.headers, path, raw_query)
        self.connection.settimeout(_RESPONSE_WRITE_SECONDS)
        self.send_response(response.status_code)
        for name, value in response.headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(response.body)

    def _service(self) -> dict[str, object]:
        url = self.board.origin + "/"
        return {"url": url, "login_hint": OWNER_SIGN_IN}

    def _request_proof(self) -> Session:
        proof = session_proof(self.headers)
        lease_presence.renew_due(self.board.store, proof)
        return proof

    def _up(self, values: dict[str, object]) -> dict[str, object]:
        """Confirm the service, bind a channel, or attach the lead's channel; never mint a login key."""
        proof = session_proof(self.headers) if "Authorization" in self.headers else None
        attach = values.pop("attach", False)
        if not isinstance(attach, bool):
            raise InvalidInput()
        if attach and proof is None:
            raise Unauthorized()
        if proof is None and not values:
            return self._service()
        prepared = api.prepare_up(values)
        if attach and values.get("branch") is None:
            # Attach never infers the working branch from the checkout; a re-attach keeps the bound one.
            prepared = replace(prepared, candidate=None)
        with self.board.store._lock:
            if attach and proof is not None:
                self._require_lead(proof, values.get("channel"))
            result = api.up(self.board.store, values, proof, prepared=prepared)
            if proof is not None:
                self._seen = self.board.capture_seen(proof.name, proof.handle)
        if not attach:
            result.update(self._service())
        return result

    def _require_lead(self, proof: Session, channel: object) -> None:
        agent = self.board.store.authenticate(proof)
        if channel is None and len(agent.channels) == 1:
            channel = agent.channels[0]
        if not isinstance(channel, str):
            raise InvalidInput()
        if self.board.store.coordinator(channel) != agent.name:
            raise NotAllowed()

    def _owner_token(self) -> str:
        values = self.headers.get_all("Authorization", [])
        if len(values) != 1:
            raise Unauthorized()
        scheme, _, token = values[0].partition(" ")
        if scheme.lower() != "owner" or not token:
            raise Unauthorized()
        return token

    def _owner_open(self, values: dict[str, object]) -> dict[str, object]:
        token = self._owner_token()
        rotate = values.get("rotate", False)
        if values.keys() - {"rotate"} or not isinstance(rotate, bool):
            raise InvalidInput()
        code = self.board.auth.open(token, rotate=rotate)
        return {"origin": self.board.origin, "code": code}

    def _wait_seen(self, seen: SeenObservation) -> None:
        self._seen = seen
        self.board.record_seen(seen)

    def _dispatch(self, *, write: bool) -> None:
        self._seen = None
        sent = False
        try:
            path, _, raw_query = self.path.partition("?")
            if not path.startswith("/"):
                raise InvalidInput()
            limit = _MAX_TASK_BODY_BYTES if write and path == "/tasks" else _MAX_BODY_BYTES
            if write and isinstance(self.server, _UnixServer) and path in {"/docs/create", "/docs/update", "/docs/restore"}:
                limit = _MAX_DOC_REQUEST_BYTES
            size = self._body_size(limit)
            if not write and size:
                raise InvalidInput()
            if not write and isinstance(self.server, _BoardServer):
                self._page(path, raw_query)
                return
            query = _query(raw_query)
            if isinstance(self.server, _BoardServer):
                raise NotAllowed()

            if write and query:
                raise InvalidInput()
            values: dict[str, object] = self._body(size) if write else dict(query)
            if write and path == "/join":
                proof = session_proof(self.headers) if "Authorization" in self.headers else None
                result = join(self.board.store, values, proof)
            elif write and path == "/up":
                result = self._up(values)
            elif write and path == "/owner-login":
                self._send(HTTPStatus.NOT_FOUND, {"error": NotFound.code, "login_hint": OWNER_SIGN_IN})
                return
            elif write and path == "/owner/open":
                result = self._owner_open(values)
            elif write and path == "/down":
                if values:
                    raise InvalidInput()
                authorization = self.headers.get("Authorization", "")
                if authorization.partition(" ")[0].lower() == "owner":
                    self.board.auth.owner_for_proof(self._owner_token())
                else:
                    with self.board.store.authenticated(self._request_proof()) as agent:
                        self.board.store.authorize_down(agent.name)
                try:
                    self._send(HTTPStatus.OK, {"stopped": True})
                finally:
                    self.board.request_stop()
                return
            else:
                session = self._request_proof()
                if not write and path == "/who":
                    result = server_presence.who(self.board, session, query)
                elif path == "/wake" or path.startswith("/wake/"):
                    from . import api_wake

                    with self.board.store.authenticated(session) as agent:
                        self._seen = self.board.capture_seen(agent.name, session.handle)
                        reply = api_wake.dispatch(
                            self.board.store, agent.name, session.handle, self.command, path, values,
                            wake_available=self.board.pickup_runtime.wake_available,
                        )
                    result = api_wake.complete(self.board.store, reply, self.board.pickup_runtime.enqueue_handshake)
                elif not write and path == "/wait/stream":
                    stream = _StreamPage.parse(query)
                    if query.keys() - {"timeout"}:
                        raise InvalidInput()
                    peer = select.poll()
                    peer.register(self.connection, select.POLLHUP | select.POLLERR)
                    result = self.board.wait(
                        session, _timeout(query), stream=stream, observe=self._wait_seen, disconnected=lambda: bool(peer.poll(0)),
                    )
                elif write and path == "/wait":
                    mode, timeout = api.wait_options(values)
                    result = self.board.wait(session, timeout, mode=mode, observe=self._wait_seen)
                elif not write and path == "/wait":
                    result = self.board.wait(
                        session, _timeout(query), event_types=api.inbox_types(query.get("type")), task_id=query.get("task"),
                        observe=self._wait_seen,
                    )
                elif write and (path == "/claim" or re.fullmatch(r"/tasks/[^/]+/(?:takeover|reclaim)", path)):
                    with self.board.store.authenticated(session) as agent:
                        self._seen = self.board.capture_seen(agent.name, session.handle)
                    result = dispatch(self.board.store, agent, self.command, path, values, proof=session)
                else:
                    with self.board.store.authenticated(session) as agent:
                        self._seen = self.board.capture_seen(agent.name, session.handle)
                        result = dispatch(self.board.store, agent, self.command, path, values)
            if (write and path != "/wait") or path.startswith("/tasks/"):
                self.board.notify_waiters()
            self._send(HTTPStatus.OK, result)
            sent = True
        except BoardError as error:
            # A refused decision can still commit lease expiry and its inbox entries.
            if isinstance(error, ClaimLost) or (
                isinstance(error, InvalidTransition)
                and error.details.get("action") == "decision_ask"
                and error.details.get("state") == "stale"
            ):
                self.board.notify_waiters()
            status = _STATUS_BY_CODE.get(error.code, HTTPStatus.INTERNAL_SERVER_ERROR)
            details: dict[str, object] = {"error": error.code}
            if error.code == "doc_conflict":
                details["details"] = {key: error.details[key] for key in ("base", "current_version", "diff")}
            reason = error_reason(error.code, error.details.get("reason"))
            if reason is not None:
                details["reason"] = reason
            if reason == "vague_name":
                from .agent_kinds import safe_suggestion
                if suggestion := safe_suggestion(error.details.get("suggestion")):
                    details["suggestion"] = suggestion
            if isinstance(error, ClaimLost):
                details.update({key: error.details[key] for key in ("agent", "worktree") if key in error.details})
            if isinstance(error, FilesOverlap) and path.endswith("/own"):
                task_id = error.details.get("task_id")
                if isinstance(task_id, str) and re.fullmatch(r"T[1-9][0-9]{0,18}", task_id):
                    details["task_id"] = task_id
            if isinstance(error, NotAllowed) and "control_channel" in error.details:
                details["control_channel"] = error.details["control_channel"]
            if isinstance(error, RoleChanged):
                details.update(holder=error.details["holder"], generation=error.details["generation"])
            headers = {"WWW-Authenticate": "Bearer"} if status == HTTPStatus.UNAUTHORIZED else {}
            if isinstance(error, TooManyWaiters):
                headers["Retry-After"] = "1"
            self._send(status, details, **headers)
            sent = True
        except sqlite3.Error:
            _LOG.error("storage_error")
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "storage_error"})
        finally:
            if self._seen is not None:
                self.board.record_seen(self._seen)
                if sent:
                    self.board.flush_seen(self._seen)


class _BoundedThreads(ThreadingMixIn):
    daemon_threads = True
    board: "BoardService"
    _slots: BoundedSemaphore

    def process_request(self, request: socket.socket | tuple[bytes, socket.socket],
                        client_address: tuple[str, int]) -> None:
        if self.board._stopping() or not self._slots.acquire(blocking=False):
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
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release_request()

    def _release_request(self) -> None:
        self._slots.release()
        with self.board._requests:
            self.board._active -= 1
            if self.board._active == 0:
                self.board._requests.notify_all()

    def handle_error(self, request: socket.socket | tuple[bytes, socket.socket],
                     client_address: tuple[str, int]) -> None:
        if not isinstance(sys.exception(), (ConnectionError, TimeoutError)):
            _LOG.error("request_failed")


class _UnixServer(_BoundedThreads, UnixStreamServer):
    allowed_hosts = frozenset({"localhost"})

    def __init__(self, path: Path, board: "BoardService") -> None:
        self.board = board
        self._slots = board._unix_slots()
        super().__init__(str(path), _Handler)


@dataclass(slots=True)
class _SeenEntry:
    observation: SeenObservation
    attempted: float | None = None


class WebRuntimeStopped(BoardError):
    """The web worker stopped after service startup."""

    code = "web_runtime_stopped"


class _Signals:
    count = 0

    def receive(self, signum: int, frame: object) -> None:
        # Signal handlers run on the main thread and must never take a lock.
        self.count = min(2, self.count + 1)


class BoardService:
    """Own shared board state, Unix requests and the lifecycle of one TCP adapter."""

    socket: socket.socket
    unix: _UnixServer
    pickup_runtime: PickupRuntime

    def __init__(self, host: str, port: int, store: Store, auth: RequestAuth, *, clock: Clock | None = None) -> None:
        self.store = store
        self.auth = auth
        self.task_lists = web.TaskLists(store, now=clock.now if clock is not None else monotonic, presence=self.read_owner_presence)
        self._started_at = store._clock.now()
        self._changed = Condition()
        self.build_id = build_id()
        default_waiters = min(32, _MAX_CONNECTIONS - 1)
        self._max_waiters = _bounded_integer(os.environ.get("BOARD_MAX_WAITERS", str(default_waiters)), 1, _MAX_CONNECTIONS - 1)
        self._waits: dict[str, WaitTicket] = {}
        self._last_wait: dict[str, WaitEpisode] = {}
        self._episode_clock = clock.now if clock is not None else monotonic
        self._seen_lock = Lock()
        self._seen: dict[str, _SeenEntry] = {}
        self._seen_order = count()
        self._seen_closed = False
        self._closing = False
        self._database_path: Path | None = None
        self.read_api: ApiState | None = None
        self._pages = LegacyWorkers()
        self._requests = Condition()
        self._active = 0
        self._stop = Event()
        self._finished = Event()
        self._finished.set()
        self._runner: Thread | None = None
        self._signals = _Signals()
        self._web: WebRuntime | None = None
        self._drain: Thread | None = None
        self.listeners = ExitStack()
        self.resources = ExitStack()
        self._bind_tcp(host, port)
        self._host, self.port = self.socket.getsockname()[:2]
        self.allowed_hosts = frozenset(f"{host}:{self.port}" for host in ("127.0.0.1", "localhost", "[::1]"))

    async def run_legacy(self, render: Callable[[], _Page]) -> _Page:
        """Render one legacy page off the event loop with bounded admission."""
        return await self._pages.run(render)

    def _unix_slots(self) -> BoundedSemaphore:
        return BoundedSemaphore(_MAX_CONNECTIONS)

    def _bind_tcp(self, host: str, port: int) -> None:
        raise NotImplementedError

    def _start_tcp(self) -> None:
        pass

    def _poll_tcp(self, interval: float) -> None:
        raise NotImplementedError

    def _close_tcp(self) -> None:
        self.socket.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.server_close()

    def _stopping(self) -> bool:
        return self._signals.count > 0 or self._stop.is_set()

    def _check_web(self, *, serving: bool = False) -> None:
        if self._web is not None and not self._web.is_alive():
            from .web_runtime import WebRuntimeStartFailed

            if serving:
                raise WebRuntimeStopped()
            raise WebRuntimeStartFailed()

    def serve_forever(self, poll_interval: float = 0.5, *, on_ready: Callable[[], None] | None = None) -> None:
        """Serve the Unix listener once both runtimes are ready and supervise until stop."""
        with self._changed:
            if self._closing or self._runner is not None:
                return
            self._runner = current_thread()
            self._finished.clear()
        agent_thread = None
        interval = min(poll_interval, 0.1)
        try:
            if self._stopping():
                return
            self._start_tcp()
            if self._stopping():
                return
            if not self.pickup_runtime.start():
                raise PickupRuntimeStartFailed("Pickup runtime could not start")
            self._check_web()
            if self._stopping():
                return
            worker = Thread(target=self.unix.serve_forever, args=(interval,), name="board-unix")
            # The CLI takes the first Unix reply as readiness. Open web admission
            # before starting the thread that can produce that reply.
            if self._web is not None:
                self._web.admit()
            worker.start()
            agent_thread = worker
            if on_ready is not None and not self._stopping():
                on_ready()
            while not self._stopping():
                self._check_web(serving=True)
                if not agent_thread.is_alive():
                    raise OSError("Unix listener stopped")
                self._poll_tcp(interval)
        finally:
            try:
                self._close(agent_thread)
            finally:
                self._finished.set()

    def request_stop(self) -> None:
        """Request shutdown without blocking the request that sent the down reply."""
        self._stop.set()

    def shutdown(self) -> None:
        """Stop both listeners and wait for the supervisor to return."""
        self.request_stop()
        if self._runner is not current_thread():
            self._finished.wait()

    @property
    def origin(self) -> str:
        """Return the canonical URL origin for the bound listener."""
        host = f"[{self._host}]" if ":" in self._host else self._host
        return f"http://{host}" if self.port == 80 else f"http://{host}:{self.port}"

    def read_owner_presence(self, channels: Sequence[str]) -> dict[str, "WhoPage"]:
        """Return presence for channels authorized by the owner page."""
        return server_presence.who_owner(self, channels)

    def capture_seen(self, name: str, handle: str) -> SeenObservation:
        """Capture an ordered observation inside the caller's authentication lock."""
        seen, persisted = self.store.seen_snapshot(name, handle)
        return SeenObservation(name, handle, seen, persisted, next(self._seen_order))

    def record_seen(self, observation: SeenObservation) -> None:
        """Publish an observation outside the Store and wait locks."""
        with self._seen_lock:
            if self._seen_closed:
                return
            entry = self._seen.get(observation.name)
            if entry is None:
                self._seen[observation.name] = _SeenEntry(observation)
                return
            latest = entry.observation
            if observation.order <= latest.order:
                return
            if observation.handle == latest.handle:
                entry.observation = replace(observation, seen=max(observation.seen, latest.seen))
            else:
                self._seen[observation.name] = _SeenEntry(observation)

    def flush_seen(self, observation: SeenObservation) -> None:
        """Attempt a bounded update after sending the response, outside request locks."""
        with self._seen_lock:
            entry = self._seen.get(observation.name)
            if entry is None or entry.observation.handle != observation.handle:
                return
            for baseline in (entry.observation.persisted, entry.attempted):
                if baseline is not None and observation.seen - baseline < _SEEN_FLUSH_SECONDS:
                    return
            entry.attempted = observation.seen
        try:
            updated = self.store.touch_seen(observation.name, observation.handle, observation.seen)
        except (Busy, sqlite3.Error):
            _LOG.debug("presence_touch_skipped")
            return
        if updated:
            with self._seen_lock:
                entry = self._seen.get(observation.name)
                if entry is not None and entry.observation.handle == observation.handle:
                    persisted = entry.observation.persisted
                    if persisted is None or persisted < observation.seen:
                        entry.observation = replace(entry.observation, persisted=observation.seen)

    def wait(
        self, session: Session, timeout: float, *, event_types: list[str] | None = None, task_id: str | None = None,
        observe: Callable[[SeenObservation], None] | None = None, mode: str | None = None, stream: _StreamPage | None = None,
        disconnected: Callable[[], bool] | None = None,
    ) -> dict[str, object]:
        """Return a raw or classified page, or a terminal wait marker."""
        if task_id is not None:
            _id_number(task_id, "T")  # Reject an invalid filter before replacing a pending wait.
        deadline = monotonic() + timeout
        ticket = WaitTicket(session.handle)
        inherited_since = None
        with self._changed:
            with self.store.authenticated(session) as agent:
                if self._closing:
                    return {"timeout": True}
                actor = agent.name
                observation = self.capture_seen(actor, session.handle) if observe is not None else None
            previous = self._waits.get(actor)
            if previous is None and len(self._waits) >= self._max_waiters:
                raise TooManyWaiters()
            if previous is not None:
                if previous.handle == ticket.handle and previous.blocked_since is not None:
                    inherited_since = previous.blocked_since
                    self._last_wait[actor] = WaitEpisode(ticket.handle, self._episode_clock(), inherited_since)
                self._changed.notify_all()
            self._waits[actor] = ticket
        try:
            if observation is not None and observe is not None:
                observe(observation)
            with self._changed:
                while not self._closing:
                    if disconnected is not None and disconnected():
                        break
                    # Keep the inbox read and entry into the wait under the condition,
                    # and check the window while ordered with competing resumes.
                    with self.store.authenticated(session):
                        if self._waits.get(actor) is not ticket:
                            return {"replaced": True}
                        if stream is not None:
                            page = stream.read(self.store, session)
                            if page is not None:
                                return page
                        elif mode is None:
                            entries = self.store.inbox(actor, event_types=event_types, task_id=task_id)
                            if entries:
                                return api_pickup.wait_payload(self.store, actor, entries)
                        else:
                            page = api.action_wait_payload(self.store, actor, session, mode)
                            if page is not None:
                                return page
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        break
                    if ticket.blocked_since is None:
                        since = inherited_since
                        if since is None:
                            since = waiting_since(
                                live_handle=ticket.handle, monotonic_now=self._episode_clock(),
                                last_wait=self._last_wait.get(actor),
                            )
                        ticket.blocked_since = self.store._clock.now() if since is None else since
                    self._changed.wait(min(remaining, _WAIT_RECHECK_SECONDS))
                return {"timeout": True}
        finally:
            with self._changed:
                if self._waits.get(actor) is ticket:
                    del self._waits[actor]
                    if ticket.blocked_since is not None:
                        self._last_wait[actor] = WaitEpisode(ticket.handle, self._episode_clock(), ticket.blocked_since)

    def notify_waiters(self) -> None:
        """Wake polls so they can check the inbox after a committed operation."""
        with self._changed:
            self._changed.notify_all()

    def server_close(self) -> None:
        """Close listeners immediately and retain Store ownership until callbacks drain."""
        with self._changed:
            self.request_stop()
            running = self._runner is not None
            if not running:
                self._runner = current_thread()
                self._finished.clear()
        if running:
            self.shutdown()
        else:
            try:
                self._close(None)
            finally:
                self._finished.set()

    def _close(self, agent_thread: Thread | None) -> None:
        self.request_stop()
        if self._web is not None:
            self._web.hold_admission()
        with self._changed:
            if self._closing:
                return
            self._closing = True
            self._waits.clear()
            self._last_wait.clear()
            self._changed.notify_all()
        with self._seen_lock:
            self._seen_closed = True
            self._seen.clear()
        deadline = monotonic() + 3
        if self._web is not None:
            self._web.request_stop(force=self._signals.count >= 2)
        if agent_thread is not None:
            self.unix.shutdown()
            agent_thread.join()
        try:
            self.listeners.close()
        finally:
            self._finish_close(deadline)

    def _finish_close(self, deadline: float) -> None:
        closed = self._drain_web(deadline)
        pages_idle = self._pages.close()
        readers_idle = self.read_api is None or self.read_api.readers.close()
        try:
            if closed:
                self._close_tcp()
        finally:
            runtime = getattr(self, "pickup_runtime", None)
            stopped = runtime is None or runtime.stop()
            if stopped and closed and pages_idle and readers_idle and not self._active:
                self.resources.close()
            else:
                self._drain = Thread(target=self._drain_runtime, args=(stopped, closed), name="pickup-drain", daemon=False)
                self._drain.start()

    def _drain_web(self, deadline: float) -> bool:
        if self._web is None:
            return True
        forced = False
        while not self._web.wait_closed(timeout=max(0, min(0.05, deadline - monotonic()))):
            if not forced and (self._signals.count >= 2 or monotonic() >= deadline - 0.25):
                self._web.request_stop(force=True)
                forced = True
            if monotonic() >= deadline:
                return False
        return True

    def _drain_runtime(self, stopped: bool, closed: bool) -> None:
        if not closed and self._web is not None:
            while not self._web.wait_closed(timeout=1):
                pass
            self._close_tcp()
        self._pages.wait_closed()
        if self.read_api is not None:
            self.read_api.readers.wait_closed()
        with self._requests:
            self._requests.wait_for(lambda: not self._active)
        if not stopped:
            self.pickup_runtime.wait_closed()
        self.resources.close()


class _BoardServer(BoardService, _BoundedThreads, HTTPServer):
    """Legacy TCP adapter retained for transport-specific regression checks."""

    def _unix_slots(self) -> BoundedSemaphore:
        return self._slots

    def _bind_tcp(self, host: str, port: int) -> None:
        self.board: BoardService = self
        self._slots = BoundedSemaphore(_MAX_CONNECTIONS)
        if ":" in host:
            self.address_family = socket.AF_INET6
        HTTPServer.__init__(self, (host, port), _Handler)

    def server_bind(self) -> None:
        """Bind the listener and retain the numeric address without a reverse lookup."""
        TCPServer.server_bind(self)
        self.server_name, self.server_port = cast(tuple[str, int], self.server_address[:2])

    def _poll_tcp(self, interval: float) -> None:
        self.timeout = interval
        self.handle_request()

    def _close_tcp(self) -> None:
        _BoundedThreads.server_close(self)


def _make_web(service: BoardService) -> "WebRuntime":
    from .web_api.context import ApiState
    from .web_legacy import create_legacy_app
    from .web_policy import RequestPolicy
    from .web_runtime import WebRuntime

    from starlette.types import ASGIApp

    from .web_api import create_api_app, dispatch

    app: ASGIApp = create_legacy_app(service, run_legacy=service.run_legacy)
    if service._database_path is not None:
        service.read_api = ApiState(service, service._database_path)
        app = dispatch(app, create_api_app(service.read_api))
    return WebRuntime(service.socket, RequestPolicy(app, service=service))


class _AsgiServer(BoardService):
    def _bind_tcp(self, host: str, port: int) -> None:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        self.socket = socket.create_server((host, port), family=family)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = self.server_address[:2]

    def _start_tcp(self) -> None:
        from .web_api.errors import ApiError
        from .web_runtime import WebRuntimeStartFailed

        deadline = monotonic() + 3
        self._web = _make_web(self)
        self._web.hold_admission()
        if self.read_api is not None:
            try:
                self.read_api.readers.start(timeout=max(0, deadline - monotonic()))
            except ApiError:
                raise WebRuntimeStartFailed() from None
        self._web.start(timeout=max(0, deadline - monotonic()))

    def _poll_tcp(self, interval: float) -> None:
        self._stop.wait(interval)


_make_tcp: type[BoardService] = _AsgiServer


def _make_runtime(store: Store, paths: Paths, notify_waiters: Callable[[], None]) -> PickupRuntime:
    return PickupRuntime(store, paths, notify_waiters)


def create_server(
    db_path: str | Path, host: str = "127.0.0.1", port: int = 7400, *,
    owner_token: str | None = None, clock: Clock | None = None, allow_non_loopback_for_tests: bool = False,
) -> BoardService:
    """Open a listener for a database with an already provisioned owner identity."""
    # Pin the supported hostname to loopback before binding, independently of DNS.
    host = "127.0.0.1" if host.lower() == "localhost" else host
    if not allow_non_loopback_for_tests:
        try:
            is_loopback = ip_address(host).is_loopback
        except ValueError:
            is_loopback = False
        if not is_loopback:
            raise InvalidInput("The server must bind to loopback")

    paths = Paths()

    def forget_claim(claim: Claim) -> None:
        try:
            paths.delete_claim(claim.agent, claim.task_id, claim.id)
        except (BoardError, OSError):
            _LOG.warning("claim_cleanup_failed task=%s claim=%s", claim.task_id, claim.id)

    with ExitStack() as resources, ExitStack() as listeners:
        resources.enter_context(paths.server_lock(Path(db_path)))
        store = Store(db_path, clock=clock, on_claim_end=forget_claim)
        resources.callback(store.close)
        server = _make_tcp(host, port, store, RequestAuth(store, owner_token, paths=paths), clock=clock)
        try:
            server._database_path = Path(db_path).resolve()
            if paths.socket.is_socket():
                paths.socket.unlink()
            elif paths.socket.exists() or paths.socket.is_symlink():
                raise LocalFiles()
            unix = _UnixServer(paths.socket, server)
            listeners.callback(paths.socket.unlink, missing_ok=True)
            listeners.callback(unix.server_close)
            paths.socket.chmod(0o600)
            server.unix = unix
            server.pickup_runtime = _make_runtime(store, paths, server.notify_waiters)
            server.listeners = listeners.pop_all()
            server.resources = resources.pop_all()
            return server
        except (BoardError, OSError):
            server.server_close()
            raise


def serve(
    db_path: str | Path, host: str = "127.0.0.1", port: int = 7400, *,
    owner_token: str | None = None, clock: Clock | None = None, allow_non_loopback_for_tests: bool = False,
    detached: bool = False, on_ready: Callable[[], None] | None = None,
) -> None:
    """Run both listeners without emitting browser credentials."""
    logging.basicConfig()
    logging.getLogger("agent_board.store_migrate").setLevel(logging.INFO)
    logging.getLogger("agent_board.pickup_runtime").setLevel(logging.INFO)
    with ExitStack() as resources:
        signals = _Signals()
        if current_thread() is main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous = signal.signal(sig, signals.receive)
                resources.callback(signal.signal, sig, previous)
        server = resources.enter_context(create_server(
            db_path, host, port, owner_token=owner_token, clock=clock,
            allow_non_loopback_for_tests=allow_non_loopback_for_tests,
        ))
        server._signals = signals
        if detached:
            resources.enter_context(Paths().detached_pid())
        try:
            with suppress(KeyboardInterrupt):
                if on_ready is None:
                    server.serve_forever()
                else:
                    server.serve_forever(on_ready=on_ready)
        finally:
            drain = getattr(server, "_drain", None)
            if drain is not None:
                drain.join()
