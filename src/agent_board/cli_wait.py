"""CLI for `wait` (chained polls, shown-once actions), the `whoami` pending list and `wait --follow`.

`wait` chains server polls of at most 30 s up to `--timeout` and returns on the first page
that brings an action or info line (spec 3.3). Each printed line starts with its event id;
each action is followed by a `clear:` line built from fixed text and validated ids only.
The action ids printed on one page are saved privately for this window and reported once as
`seen` on the next wait, so the server hides them from this window for 30 minutes (spec 11, L2).
A response that never arrives is never printed, so it never hides an action.
"""
from __future__ import annotations

from argparse import Namespace
import json
import os
import re
from time import monotonic, sleep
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
    """Chain polls for up to ``total`` seconds: 0 with a page, 1 on timeout, 4 when replaced.

    Raises ``LocalFiles`` (exit 3) when the seen file cannot be written or the sent report
    cannot be removed, after printing any page, so a wait loop stops instead of repeating.
    """
    reported = seen.read()
    stuck = False  # The sent report could not be removed: it must not be resent forever.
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
        if reported:
            # The server recorded the ids when this poll began; report them only once.
            stuck = not seen.forget(reported)
            reported = ()
        if result == _REPLACED:
            if stuck:
                raise LocalFiles()
            output.show(result, _REPLACED_LINE)
            return EXIT_REPLACED
        if result != _TIMEOUT:
            text, shown = render(result)
            output.show(result, text)
            # Save only after printing: an id that was never shown is never hidden.
            # A saved page also replaces a report that could not be removed.
            seen.save(shown)
            if stuck and not shown:
                raise LocalFiles()
            return 0
        # A server that ends a poll early must not cause a busy retry loop.
        remaining = poll_end - monotonic()
        if remaining > 0:
            sleep(remaining)
        if monotonic() >= deadline:
            break
    if stuck:
        raise LocalFiles()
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
    """The action ids this window printed on its last page, kept privately until the next wait.

    One file per window handle, so a replaced session never reports another session's ids.
    A missing or damaged file, or an id the server would refuse, reads as absent: an action may
    show once more, never stay hidden. A write that fails raises ``LocalFiles``: without the
    file the next wait would return the same page at once, so the loop must stop.
    """

    def __init__(self, paths: Paths, proof: Session) -> None:
        name, handle = window(f"{proof.name}@{proof.handle}")
        self._paths = paths
        self._path = paths.sessions / f"{name}@{handle}.seen"

    def read(self) -> tuple[str, ...]:
        try:
            text = _read_private(self._path)
            data: object = json.loads(text) if text is not None else {}
        except (LocalFiles, OSError, ValueError, RecursionError):
            return ()
        ids = data.get("seen") if isinstance(data, dict) else None
        if not isinstance(ids, list) or len(ids) > _SEEN_LIMIT:
            return ()
        return tuple(dict.fromkeys(item for item in ids if _cached_id(item)))

    def save(self, ids: list[str]) -> None:
        if not ids:
            return
        try:
            _private_directory(self._paths.state)
            _private_directory(self._paths.sessions)
            _write_private(self._path, json.dumps({"seen": ids[:_SEEN_LIMIT]}) + "\n")
        except OSError:
            raise LocalFiles() from None

    def forget(self, ids: tuple[str, ...]) -> bool:
        """Remove the sent report; False when it is still on disk and would be sent again."""
        # Another wait for this window may have saved a newer page since; keep that one.
        if self.read() == ids:
            try:
                self._path.unlink(missing_ok=True)
            except OSError:
                return False
        return True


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
