"""CLI for `wait` (chained polls, shown-once actions), the `whoami` pending list and `wait --follow`.

`wait` chains server polls of at most 30 s up to `--timeout` and returns on the first page
that brings an action, info line or roster notice. Each event line starts with its id;
each action is followed by a `clear:` line built from fixed text and validated ids only.
Every classified poll opts in to server show-once (`show_once: true`): the server hides an
action from this window for 30 minutes after it wrote it, and reports how many pending
actions a page or timeout left out (`backlog`). The client keeps no record of its own, except
across a restart: a stopping server hands over what it had shown (see ``wait_outage``).
"""
from __future__ import annotations

from argparse import Namespace
from collections.abc import Iterator
from contextlib import contextmanager
import os
import re
import signal
import sys
from time import monotonic, sleep
from typing import TYPE_CHECKING
from urllib.error import URLError

from . import cli_ack
from .cli_identity import resolve_acting
from .client import Client, InvalidResponse, Unreachable
from .errors import BoardError, Busy, IdentityConflict, InvalidInput, NotAllowed
from .paths import Paths
from .release import RESTART_COMMAND
from .store_identity import canonical_name, window
from .wait_outage import AWAY_LINE, AWAY_TIMEOUT_LINE, Outage

if TYPE_CHECKING:
    from .cli import _Output, _Session

COMMANDS = frozenset({"wait", "listen", "ack", "pickup", "whoami", "pending"})
EXIT_TIMEOUT = 1
EXIT_ERROR = 3
EXIT_REPLACED = 4
_TIMEOUT: dict[str, object] = {"timeout": True}
_REPLACED: dict[str, object] = {"replaced": True}
_POLL_SECONDS = 30.0
# Give the final poll time to deliver its reply after the server-side wait ends.
_REPLY_GRACE_SECONDS = 2.0
_REPLACED_LINE = "replaced: another wait for this identity took over; stop this loop"
_OUTDATED_LINE = f"server_outdated: the board server is older than this CLI. Fix: restart it with {RESTART_COMMAND}"

_EVENT = re.compile(r"e-[1-9][0-9]{0,18}")
_TASK = re.compile(r"T[1-9][0-9]{0,18}")
_DOC = re.compile(r"DOC-[1-9][0-9]{0,18}")
_QUESTION = re.compile(r"Q-[1-9][0-9]{0,18}")
_COMMIT = re.compile(r"[0-9a-fA-F]{7,64}")
_ASSIGNMENTS = frozenset({"task.create", "task.assign", "task.move"})
_STALE = frozenset({"state.stale", "claim.stale"})
_RESULTS = frozenset({"question.answer", "verdict"})


def dispatch(args: Namespace, session: _Session, output: _Output) -> int:
    """Run one of ``COMMANDS`` for the selected window and return its exit status."""
    if args.command in {"ack", "pickup"}:
        return cli_ack.run(args, session.client, output)
    if args.command == "pending":
        page = session.client.request("GET", "/pending", mode="wake", after=args.after, limit=args.limit)
        text, _ = render(page, directed=True, restart_for=_woken_claude_name(session.client, page), actor=output.actor)
        lines = [text or "No pending actions."]
        if page.get("next_after"):
            lines.append(f"Continue with board pending --after {page['next_after']}")
        if page.get("receipt_status"):
            lines.append(f"Wake receipt: {page['receipt_status']}")
        output.show(page, "\n".join(lines))
        return 0
    if args.command == "whoami":
        return whoami(session, output)
    total = float(args.timeout_total if args.command == "wait" else args.timeout)
    mode = "needs_me" if getattr(args, "needs_me", False) else "all"
    if getattr(args, "directed", False):
        mode = "directed"
    return wait(session.client, output, total=total, mode=mode)


def wait(client: Client, output: _Output, *, total: float, mode: str) -> int:
    """Chain polls for up to ``total`` seconds: 0 with a page, 1 on timeout, 4 when replaced.

    A board that goes away is tried again until the time limit, if one ever ran in this state
    folder. Returns 3 when the server is older than this CLI and refuses ``show_once``.
    """
    deadline = monotonic() + total
    reply_deadline = deadline + _REPLY_GRACE_SECONDS
    outage = Outage(Paths())
    while True:
        started = monotonic()
        poll_end = min(started + _POLL_SECONDS, deadline)
        fields: dict[str, object] = {"timeout": max(0.0, poll_end - started), "mode": mode, "show_once": True}
        try:
            result = client.request("POST", "/wait", deadline=reply_deadline, **fields, **outage.report())
        except InvalidInput:
            # The CLI has validated the request; an older server may lack the mode or show_once.
            output.show({"error": "server_outdated", "fix": RESTART_COMMAND}, _OUTDATED_LINE, stream=sys.stderr)
            return EXIT_ERROR
        except (Unreachable, Busy) as error:
            # The final long poll can hit the socket deadline before its timeout reply arrives.
            cause = error.__context__
            reason = cause.reason if isinstance(cause, URLError) else cause
            if isinstance(reason, TimeoutError) and monotonic() >= deadline:
                result = _TIMEOUT
            elif total <= 0 or not outage.can_wait(error):
                raise
            else:
                if outage.first_notice():
                    output.show({"warning": AWAY_LINE, "code": "board_away"}, AWAY_LINE, stream=sys.stderr)
                sleep(outage.next_pause(deadline - monotonic()))
                if monotonic() < deadline:
                    continue
                output.show({**_TIMEOUT, "board_away": True}, AWAY_TIMEOUT_LINE)
                return EXIT_TIMEOUT
        if outage.closing(result):
            if (pause := outage.next_pause(deadline - monotonic())) > 0:
                sleep(pause)
                continue
        elif outage.only_old_notices(result):
            continue
        if result.get("replaced") is True:
            output.show(result, _REPLACED_LINE)
            return EXIT_REPLACED
        if result.get("timeout") is not True:
            text, _ = render(result, directed=mode == "directed", restart_for=_woken_claude_name(client, result), actor=output.actor)
            output.show(result, text)
            return 0
        # A server that ends a poll early must not cause a busy retry loop.
        remaining = poll_end - monotonic()
        if remaining > 0:
            sleep(remaining)
        if monotonic() >= deadline:
            break
    output.show(result, _timeout_line(result, directed=mode == "directed"))
    return EXIT_TIMEOUT


def _timeout_line(result: dict[str, object], *, directed: bool = False) -> str:
    """Say how many pending actions the server already showed this window, if any."""
    backlog = result.get("backlog", 0)
    if type(backlog) is not int or backlog < 0:
        raise InvalidResponse()
    line = "timeout"
    if directed and backlog:
        return f"timeout. Already shown: {backlog}. Check board whoami for duties or board wait --for-me --timeout 0 for mail."
    if backlog == 1:
        line += "; 1 pending action was already shown. See it with board whoami"
    elif backlog:
        line += f"; {backlog} pending actions were already shown. See them with board whoami"
    if "waiting_for" in result:
        line += f"\nwaiting on {_agent_name(result['waiting_for'])} to assign you a task"
    return line


def whoami(session: _Session, output: _Output) -> int:
    """Show the identity, saved claims and every pending action with its clear line.

    Reads ``GET /pending``, which is not a wait: it never replaces a running wait and never acks.
    """
    from .cli import _identity_line

    agent = session.with_saved_claims()
    pending = session.client.request("GET", "/pending")
    text, _ = render(pending, restart_for=_woken_claude_name(session.client, pending), actor=output.actor)
    output.show({**agent, "pending": pending.get("entries")}, f"{_identity_line(agent)}\n{text or 'no pending actions'}")
    return 0


def _woken_claude_name(client: Client, page: dict[str, object]) -> str | None:
    """Return the caller's name when a stale duty is shown to a chat with a ready Claude channel binding.

    Recovering that claim from this terminal changes the handle and ends its wake, so its stale line
    names the lead's restart instead. Only a page with a stale duty pays the extra ``GET /wake`` read;
    any failure keeps the ordinary line.
    """
    entries = page.get("entries")
    if not isinstance(entries, list) or not any(
            isinstance(entry, dict) and entry.get("delivery") == "action"
            and isinstance(kind := entry.get("type"), str) and kind in _STALE for entry in entries):
        return None
    try:
        wake = client.request("GET", "/wake")
    except BoardError:
        return None
    agent = wake.get("agent")
    if not isinstance(agent, str) or wake.get("method") != "claude_channel" or wake.get("binding_state") != "ready":
        return None
    try:
        return canonical_name(agent)
    except (InvalidInput, NotAllowed):
        return None


def render(
    result: dict[str, object], *, directed: bool = False, restart_for: str | None = None, actor: str | None = None,
) -> tuple[str, list[str]]:
    """Render a page and return its text and the action ids it shows.

    Every event line starts with its id, and each action is followed by its clear line. Each
    action entry also gains a ``clear`` field, so the JSON form carries the same command.
    ``restart_for`` names a woken Claude chat whose stale claim line asks the lead for a restart.
    ``actor`` is the caller's name, which tells a reviewer's handoff from a builder's assignment.
    """
    from .cli import _event, _record, _records, _routed_helpers

    entries = _records(result.get("entries"))
    routed = _record(result.get("routed", {}))
    lines, actions = [], []
    for event in entries:
        helpers = _routed_helpers(event, routed)
        line = _event(event, short=True, helpers=helpers)
        delivery = event.get("delivery")
        if delivery in ("action", "info"):
            event_id = _event_id(event)
            line = f"{event_id} {delivery}{line.removeprefix(event_id)}"
        lines.append(line)
        if delivery == "action":
            owing = _owing_helpers(event)
            if owing:
                event["clear"] = _helper_line(event, owing)
            elif directed and helpers:
                event["clear"] = f"dispatch the original request to the named helper, then board ack {event_id} for your copy"
            else:
                event["clear"] = clear_line(event, restart_for=restart_for, actor=actor)
            lines.append(f"{_event_id(event)} clear: {event['clear']}")
            actions.append(_event_id(event))
    if "roster" in result:
        roster = _record(result["roster"])
        builders, more = roster.get("builders"), roster.get("more")
        if not isinstance(builders, list) or type(more) is not int or more < 0:
            raise InvalidResponse()
        for value in builders:
            name = _agent_name(value)
            lines.append(f"{name} joined, not assigned (board task create ... --builder {name})")
        if more:
            lines.append(f"{more} more unassigned. See board who")
    return "\n".join(lines), actions


def _agent_name(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidResponse()
    try:
        return canonical_name(value)
    except (InvalidInput, NotAllowed) as error:
        raise InvalidResponse() from error


def _owing_helpers(event: dict[str, object]) -> str:
    """Name the helpers a wake page lists this event for, or nothing when the caller owes it too."""
    duties, more = event.get("helper_duties"), event.get("helper_duties_more", 0)
    if duties is None or event.get("own_duty") is True:
        return ""
    if not isinstance(duties, list) or type(more) is not int or more < 0:
        raise InvalidResponse()
    names = []
    for duty in duties:
        if not isinstance(duty, dict):
            raise InvalidResponse()
        names.append(_agent_name(duty.get("agent")))
    return ", ".join(names) + (f" and {more} more" if more else "")


def _helper_line(event: dict[str, object], helpers: str) -> str:
    """Return a step the parent itself may run: the helper alone can answer, review or claim."""
    event_id = _event_id(event)
    if event.get("type") in _RESULTS:
        return f"board ack {event_id} for your copy, after telling {helpers} if the work goes on"
    return (f"board show {event_id}, then have {helpers} do it: only they can. "
            "It leaves this list when it is done or the lead reassigns it")


def clear_line(event: dict[str, object], *, restart_for: str | None = None, actor: str | None = None) -> str:
    """Return the command that clears one action, from fixed text and validated ids only.

    With ``restart_for`` (a validated agent name) a stale claim names the lead's restart, which keeps
    the identity, instead of a recovery that changes the handle; every other line is the same.
    """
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
        case kind if kind == "review.pool" or (
                kind == "task.assign" and actor is not None and values.get("reviewer") == actor != values.get("builder")):
            return (f"board read {task} for the review request e-N and its commit, "
                    f'then board review verdict {task} --commit SHA --cause e-N pass|findings "..."')
        case kind if kind in _ASSIGNMENTS:
            return f"board task claim {task} --new-worktree --cause {event_id}, or {fallback}"
        case "verdict":
            return f"{fallback} after board read {task}"
        case "claim.lost":
            return f"{fallback}; stop editing {task}"
        case "post":
            return f'reply with board post {task} "..." --cause {event_id}, or {fallback}'
        case kind if kind in _STALE and restart_for is not None:
            # A question to the lead is a pickup duty; a post would ring nobody. It is complete as printed.
            return (f'board ask {task} lead "Please run board task assign {task} --builder {restart_for} --restart '
                    f'--cause {event_id}" --cause {event_id}, then wait for the lead\'s notice; '
                    "if refused with no_route, no other agent leads this channel, so tell your user; "
                    "recovering the claim yourself ends this terminal's wake")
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


@contextmanager
def _prompt_interrupt() -> Iterator[None]:
    """Keep Ctrl-C prompt while the main thread sits in a long blocking read.

    Python runs a signal handler between bytecodes. A SIGINT that lands just before the read
    starts is only noted, and its handler waits for the read to return, up to a whole long poll.
    A once-a-second timer breaks into the read so the noted handler runs.
    """
    previous = signal.signal(signal.SIGALRM, lambda *_: None)
    signal.setitimer(signal.ITIMER_REAL, 1, 1)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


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
    with _prompt_interrupt():
        for event in events:
            if event == _REPLACED:
                # Same exit as a plain wait, so two follow loops for one identity do not trade places forever.
                output.show(event, _REPLACED_LINE)
                return EXIT_REPLACED
            output.show(event, f"{_event(event, short=True)} [cursor {event['cursor']}]")
    return 0
