"""CLI for `wait` (chained polls, shown-once actions), the `whoami` pending list and `wait --follow`.

`wait` chains server polls of at most 30 s up to `--timeout` and returns on the first page
that brings an action or info line (spec 3.3). Each printed line starts with its event id;
each action is followed by a `clear:` line built from fixed text and validated ids only.
The action ids printed on one page are saved privately for this window and reported once as
`seen` on the next wait, so the server hides them from this window for 30 minutes (spec 11, L2).
A response that never arrives is never printed, so it never hides an action. The client also
keeps its own 30-minute record of printed actions, because the server's record holds only 50
ids: with more pending, the server can hand back an action this window already printed, and
the wait then keeps waiting instead of returning it again.
"""
from __future__ import annotations

from argparse import Namespace
import json
import os
import re
from time import monotonic, sleep, time
from typing import TYPE_CHECKING
from urllib.error import URLError

from . import cli_ack
from .cli_identity import resolve_acting
from .client import Client, InvalidResponse, Unreachable
from .errors import IdentityConflict, InvalidInput
from .paths import LocalFiles, Paths, _private_directory, _read_private, _write_private
from .store_common import MAX_PAGE_SIZE, _id_number
from .store_identity import Session, window

if TYPE_CHECKING:
    from .cli import _Output, _Session

COMMANDS = frozenset({"wait", "listen", "ack", "pickup", "whoami"})
EXIT_TIMEOUT = 1
EXIT_REPLACED = 4
_TIMEOUT: dict[str, object] = {"timeout": True}
_REPLACED: dict[str, object] = {"replaced": True}
_POLL_SECONDS = 30.0
# Give the final poll time to deliver its reply after the server-side wait ends.
_REPLY_GRACE_SECONDS = 2.0
_SEEN_LIMIT = MAX_PAGE_SIZE
# The server hides a reported id for 30 minutes (server_wait._SHOWN_SECONDS); the client record matches.
_SHOWN_SECONDS = 30 * 60.0
_HISTORY_LIMIT = 4 * MAX_PAGE_SIZE
_REPLACED_LINE = "replaced: another wait for this identity took over; stop this loop"

_EVENT = re.compile(r"e-[1-9][0-9]{0,18}")
_TASK = re.compile(r"T[1-9][0-9]{0,18}")
_DOC = re.compile(r"DOC-[1-9][0-9]{0,18}")
_QUESTION = re.compile(r"Q-[1-9][0-9]{0,18}")
_COMMIT = re.compile(r"[0-9a-fA-F]{7,64}")
_ASSIGNMENTS = frozenset({"task.create", "task.assign", "task.move"})
_STALE = frozenset({"state.stale", "claim.stale"})


def dispatch(args: Namespace, session: _Session, proof: Session, output: _Output) -> int:
    """Run one of ``COMMANDS`` for the selected window and return its exit status."""
    if args.command in {"ack", "pickup"}:
        return cli_ack.run(args, session.client, output)
    if args.command == "whoami":
        return whoami(session, output)
    total = float(args.timeout_total if args.command == "wait" else args.timeout)
    mode = "needs_me" if getattr(args, "needs_me", False) else "all"
    return wait(session.client, _SeenFile(session.paths, proof), output, total=total, mode=mode)


def wait(client: Client, seen: _SeenFile, output: _Output, *, total: float, mode: str) -> int:
    """Chain polls for up to ``total`` seconds: 0 with a page, 1 on timeout, 4 when replaced."""
    reported, shown = seen.take()
    deadline = monotonic() + total
    reply_deadline = deadline + _REPLY_GRACE_SECONDS
    while True:
        started = monotonic()
        poll_end = min(started + _POLL_SECONDS, deadline)
        fields: dict[str, object] = {"timeout": max(0.0, poll_end - started), "mode": mode}
        if reported:
            fields["seen"] = list(reported)
        try:
            result = client.request("POST", "/wait", deadline=reply_deadline, **fields)
        except Unreachable as error:
            # The final long poll can hit the socket deadline before its timeout reply arrives.
            cause = error.__context__
            reason = cause.reason if isinstance(cause, URLError) else cause
            if not (isinstance(reason, TimeoutError) and monotonic() >= deadline):
                raise
            result = _TIMEOUT
        reported = ()  # Taken off the file before sending: a retry never restarts the server's window.
        if result == _REPLACED:
            output.show(result, _REPLACED_LINE)
            return EXIT_REPLACED
        page = _fresh(result, shown) if result != _TIMEOUT else None
        if page is not None:
            text, actions = render(page)
            output.show(page, text)
            # Save only after printing: an id that was never shown is never hidden.
            seen.record(shown, actions)
            return 0
        # A server that ends a poll early must not cause a busy retry loop.
        remaining = poll_end - monotonic()
        if remaining > 0:
            sleep(remaining)
        if monotonic() >= deadline:
            break
    output.show(_TIMEOUT, "timeout")
    return EXIT_TIMEOUT


def whoami(session: _Session, output: _Output) -> int:
    """Show the identity, saved claims and every pending action with its clear line.

    Reads ``GET /pending``, which is not a wait: it never replaces a running wait and never acks.
    """
    from .cli import _identity_line

    agent = session.with_saved_claims()
    pending = session.client.request("GET", "/pending")
    text, _ = render(pending)
    output.show({**agent, "pending": pending.get("entries")}, f"{_identity_line(agent)}\n{text or 'no pending actions'}")
    return 0


def _fresh(result: dict[str, object], shown: dict[str, float]) -> dict[str, object] | None:
    """Drop actions this window printed in the last 30 minutes; None when nothing new is left."""
    from .cli import _records

    entries = [entry for entry in _records(result.get("entries"))
               if not (entry.get("delivery") == "action" and entry.get("id") in shown)]
    return {**result, "entries": entries} if entries else None


def render(result: dict[str, object]) -> tuple[str, list[str]]:
    """Render a page and return its text and the action ids it shows.

    Every line starts with its event id, and each action is followed by its clear line. Each
    action entry also gains a ``clear`` field, so the JSON form carries the same command.
    """
    from .cli import _event, _record, _records, _routed_helpers

    entries = _records(result.get("entries"))
    routed = _record(result.get("routed", {}))
    lines, actions = [], []
    for event in entries:
        line = _event(event, short=True, helpers=_routed_helpers(event, routed))
        delivery = event.get("delivery")
        if delivery in ("action", "info"):
            event_id = _event_id(event)
            line = f"{event_id} {delivery}{line.removeprefix(event_id)}"
        lines.append(line)
        if delivery == "action":
            event["clear"] = clear_line(event)
            lines.append(f"{_event_id(event)} clear: {event['clear']}")
            actions.append(_event_id(event))
    return "\n".join(lines), actions


def clear_line(event: dict[str, object]) -> str:
    """Return the command that clears one action, from fixed text and validated ids only."""
    event_id = _event_id(event)
    data = event.get("data")
    values = data if isinstance(data, dict) else {}
    subject = event.get("subject")
    task = _valid(subject, _TASK)
    fallback = f"board ack {event_id}"
    match event.get("type"):
        case "review.request":
            commit = _valid(values.get("commit"), _COMMIT)
            if task is None or commit is None:
                return fallback
            return (f"board ack {event_id} now, then board review verdict {task} --commit {commit} "
                    f'--cause {event_id} pass|findings "..."')
        case "doc.review.request":
            doc, version = _valid(subject, _DOC), values.get("version")
            if doc is None or type(version) is not int or version <= 0:
                return fallback
            return f'board doc review verdict {doc} --version {version} pass|findings "..."'
        case "question.ask":
            question = _valid(values.get("question_id"), _QUESTION)
            return fallback if question is None else f'board answer {question} "..."'
        case "decision.answer":
            return f"act with --cause {event_id}, or {fallback}"
        case kind if task is None:
            return fallback
        case kind if kind in _ASSIGNMENTS:
            return f"board task claim {task} --new-worktree --cause {event_id}, or {fallback}"
        case "verdict":
            return f"{fallback} after board read {task}"
        case "claim.lost":
            return f"{fallback}; stop editing {task}"
        case "post":
            return f'reply with board post {task} "..." --cause {event_id}, or {fallback}'
        case kind if kind in _STALE:
            return f"board task claim {task} from your worktree; if refused, post once and wait for the lead"
    return fallback


def _valid(value: object, pattern: re.Pattern[str]) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _event_id(event: dict[str, object]) -> str:
    event_id = _valid(event.get("id"), _EVENT)
    if event_id is None:
        raise InvalidResponse()
    return event_id


class _SeenFile:
    """This window's printed actions: the last page to report, and a 30-minute record of all.

    The file holds ``{"report": [ids], "shown": {id: wall time printed}}``. One file per window
    handle, so a replaced session never reports or skips another session's ids. A missing or
    damaged file reads as empty: an action may show once more, never stay hidden. A write that
    fails raises ``LocalFiles``, so a wait loop stops instead of returning the same page forever.
    """

    def __init__(self, paths: Paths, proof: Session) -> None:
        name, handle = window(f"{proof.name}@{proof.handle}")
        self._paths = paths
        self._path = paths.sessions / f"{name}@{handle}.seen"

    def take(self) -> tuple[tuple[str, ...], dict[str, float]]:
        """Return the page to report and the record, and clear the report before it is sent."""
        report, shown = self._read()
        if report:
            self._write([], shown)
        return report, shown

    def record(self, shown: dict[str, float], ids: list[str]) -> None:
        """Add a printed page: it becomes the next report and joins the record."""
        if not ids:
            return
        now = time()
        for event_id in ids:
            shown.pop(event_id, None)
            shown[event_id] = now
        while len(shown) > _HISTORY_LIMIT:
            del shown[next(iter(shown))]
        self._write(ids[:_SEEN_LIMIT], shown)

    def _read(self) -> tuple[tuple[str, ...], dict[str, float]]:
        try:
            text = _read_private(self._path)
            data: object = json.loads(text) if text is not None else {}
        except (LocalFiles, OSError, ValueError, RecursionError):
            return (), {}
        if not isinstance(data, dict):
            return (), {}
        now = time()
        raw_shown, raw_report = data.get("shown"), data.get("report")
        shown = {}
        if isinstance(raw_shown, dict):
            for event_id, at in list(raw_shown.items())[-_HISTORY_LIMIT:]:
                # A time in the future (a clock change) counts as expired: show it again.
                if _cached_id(event_id) and type(at) in (int, float) and now - _SHOWN_SECONDS < at <= now:
                    shown[event_id] = float(at)
        report = raw_report if isinstance(raw_report, list) else []
        return tuple(dict.fromkeys(item for item in report[:_SEEN_LIMIT] if item in shown)), shown

    def _write(self, report: list[str], shown: dict[str, float]) -> None:
        try:
            _private_directory(self._paths.state)
            _private_directory(self._paths.sessions)
            _write_private(self._path, json.dumps({"report": report, "shown": shown}) + "\n")
        except OSError:
            raise LocalFiles() from None


def _cached_id(value: object) -> bool:
    """Accept only ids the server accepts: an e-N within the signed 64-bit range."""
    if not isinstance(value, str):
        return False
    try:
        _id_number(value, "e-")
    except InvalidInput:
        return False
    return True


def execute(args: Namespace, paths: Paths, output: _Output) -> int:
    """Stream deliveries one flushed line at a time; exit 4 when another wait replaces this one."""
    from .cli import _event

    selectors = {"@".join(window(value)) for value in (args.selector, os.environ.get("BOARD_AS")) if value is not None}
    if len(selectors) > 1:
        raise IdentityConflict()
    selected = resolve_acting(os.environ, paths, next(iter(selectors), None), board=None)
    session = paths.read_session(selected)
    output.actor = session.name
    output.hide(session.secret)
    client = Client(paths.socket, session)
    events = client.wait_stream(after=args.after, page_size=args.page_size or 16, timeout=args.timeout, retry_delay=args.retry_delay or 1)
    for event in events:
        if event == _REPLACED:
            # Same exit as a plain wait, so two follow loops for one identity do not trade places forever.
            output.show(event, _REPLACED_LINE)
            return EXIT_REPLACED
        output.show(event, f"{_event(event, short=True)} [cursor {event['cursor']}]")
    return 0
