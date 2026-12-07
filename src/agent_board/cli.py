"""Command-line interface for Agent Board."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from contextlib import suppress
from errno import EADDRINUSE
from io import TextIOWrapper
import json
import logging
import math
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
from time import monotonic, sleep, time
from typing import Any, TextIO, cast
from urllib.error import URLError
from urllib.parse import quote

from .cli_parser import parser as _parser, validate as _validate
from .client import Client, InvalidResponse, StorageError, Unreachable, check_server_build
from .errors import (
    BoardError, Busy, ClaimLost, IdentityConflict, InvalidInput, NoSession, NotAllowed, NotFound, SandboxDenied,
    SessionReplaced, TooLarge, WorktreeMismatch,
)
from .paths import LocalFiles, Paths, SavedClaim
from .server import serve
from .store import LEASE_SECONDS, MAX_BRIEF_BYTES, MAX_PAGE_SIZE
from .store_common import worktree_contains
from .store_repo import Repository
from . import cli_errors, cli_identity, cli_lifecycle, cli_owner, cli_pickup, cli_review, cli_show, cli_tasks, cli_worktrees
from .store_identity import Session, canonical_name, window
from .window import detect_window

_MAX_THREAD_PAGES = 20
_RUN_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
_CHILD_GRACE_SECONDS = 5.0
_RENEW_RETRY_SECONDS = 0.1
_LISTEN_REPLY_GRACE_SECONDS = 2.0

_JOIN_LOG = logging.getLogger(f"{__name__}.join")
_JOIN_LOG.addHandler(logging.NullHandler())  # The CLI renders its own warning on stderr.

_HINTS = {
    "already_claimed": "Another session holds this task.",
    "already_exists": "That name is already registered.",
    "busy": "Try again in a few seconds.",
    "blank_text": "Provide text with at least one non-whitespace character.",
    "cause_reused": "Use the original payload when retrying this cause.",
    "claim_lost": "Stop editing and check the task handoff.",
    "command_failed": "Check the command or shell and its working directory.",
    "run_timeout": "The guarded command reached its runtime limit.",
    "invalid_input": "Check the command syntax and values.",
    "invalid_response": "Check the board server.",
    "invalid_transition": "Check the current task state with board handoff.",
    "local_files": "Check board home, claim state, and file permissions.",
    "no_claim": "Claim the task or restore its saved claim before resuming.",
    "no_session": "Run board join to start a window.",
    "owner_file_permissions": "Run chmod 600 on the owner token files.",
    "rotation_failed": "Rotation did not happen; old sign-ins stay valid. Run board open --rotate again.",
    "rotation_pending": "Rotation saved; run board open to finish.",
    "owner_refused": "Restart the board server if it predates board open; otherwise check the owner token file.",
    "owner_terminal_only": "Ask the owner to run board open or board up in their own terminal.",
    "browser_open_failed": "Check the local browser and run board open again.",
    "stale_pickup": "Read the thread; that request was replaced or closed.",
    "session_replaced": "Stop using this window. Its session has been replaced.",
    "identity_conflict": "Use the same identity for --as and BOARD_AS.",
    "no_window": "No window identity is selected. Fix: board join, then board --as NAME@HANDLE <command>.",
    "explicit_identity": "This window has no implicit identity. Fix: board join, then board --as NAME@HANDLE <command>.",
    "pick_board": "This window is bound to more than one board. Fix: pass --channel B, or board --as NAME@HANDLE <command>.",
    "board_running": "Another board is already serving this database or state directory.",
    "socket_path_too_long": "Choose a shorter BOARD_STATE path.",
    "schema_new": "Start the board with a version that supports this database.",
    "migration_failed": "Check the board database and its backup directory before retrying.",
    "schema_old": "Start the board with a fresh database.",
    "name_taken": "Resume with the saved handle or join under a new name.",
    "lead_taken": "Use --replace --expect HOLDER:GENERATION for a handover.",
    "team_taken": "Use --replace --expect HOLDER:GENERATION for a handover.",
    "role_changed": "Read the current holder and generation.",
    "holds_claim": "Finish or release current work before taking the lead.",
    "wrong_branch": "Use the channel's bound working branch.",
    "wrong_repo": "Use a checkout of the channel repository. Its lead binds the channel with board repo attach.",
    "branch_required": "Check the channel's bound working branch.",
    "claim_changed": "Read the handoff for the current stale claim.",
    "not_in_team": "Check the agent's membership in the task team.",
    "lead_cannot_build": "Assign a team member to build.",
    "files_overlap": "Check the owned paths on other unfinished tasks.",
    "coordinator_taken": "Use --replace for an authorized handover.",
    "no_reviewer": "Ask the coordinator to assign a reviewer.",
    "not_git_root": "Pass the root of a Git worktree.",
    "stale_pass": "Use the current passing verdict as --cause.",
    "too_many_questions": "Close an open question before asking another.",
    "worktree_in_use": "Choose a checkout outside other live or paused worktrees.",
    "use_doc_command": "Use board doc comment DOC-N for document discussion.",
    "not_a_task": "Use a task ID for workflow commands.",
    "no_route": "Check the channel lead and team coordinator.",
    "no_team": "Choose a team in this channel.",
    "not_allowed": "Check your board identity and role.",
    "not_found": "Check the task, event, or agent identifier.",
    "port_in_use": "Choose another port with board serve --port.",
    "sandbox_denied": "Your sandbox blocks the board's socket or state folder; ask the owner to allow it (see docs/guide.md)",
    "stale_verdict": "Read the thread and review the current request.",
    "slot_reap_failed": "Job cleanup could not be confirmed. The slot is retained until lease expiry.",
    "slot_lost": "This run no longer holds a confirmed slot lease.",
    "slot_expired": "The slot lease expired. Take the slot again before starting work.",
    "invalid_slot_config": "Check the server slot capacity settings.",
    "slot_full": "Check board slot who and retry when capacity is available.",
    "too_large": "Shorten the input or provide fewer items.",
    "unauthorized": "Run board join to start a window.",
    "unreachable": "Check that the board is running in this state directory.",
    "worktree_mismatch": "Run this command inside the claim's worktree.",
}


class _CommandFailed(BoardError):
    code = "command_failed"


class _PortInUse(BoardError):
    code = "port_in_use"


class _LeaseExpired(ClaimLost):
    pass


class _RunTimeout(BoardError):
    code = "run_timeout"


class _RunSignal(Exception):
    def __init__(self, sig: signal.Signals) -> None:
        self.sig = sig


class _Output:
    def __init__(self, as_json: bool) -> None:
        self.as_json = as_json
        self.actor: str | None = None
        self._tokens: set[str] = set()

    def hide(self, token: str) -> None:
        if token:
            self._tokens.add(token)

    def _print(self, text: str, stream: TextIO) -> None:
        for token in sorted(self._tokens, key=len, reverse=True):
            text = text.replace(token, "[redacted]")
        print(text, file=stream, flush=True)

    def show(self, result: dict[str, object], text: str, *, stream: TextIO | None = None) -> None:
        self._print(json.dumps(result) if self.as_json else text, stream or sys.stdout)

    def error(self, error: BoardError, *, hint: str | None = None, args: argparse.Namespace | None = None) -> None:
        if hint is not None:
            self._print(f"{error.code} {_line(hint)}", sys.stderr)
            return
        if error.code == "doc_conflict":
            from . import cli_docs

            self.show({"error": error.code, "details": error.details}, error.code + " " + cli_docs.render(error.details), stream=sys.stderr)
            return
        checkout = error.details.get("checkout")
        cleanup = f" Inspect the checkout at {_line(checkout)} before manual cleanup." if isinstance(checkout, str) else ""
        if error.code == "identity_conflict" and error.details.get("reason") == "other_window":
            self._print(
                "identity_conflict: other_window. That selector belongs to another window. "
                "Fix: select your own identity with board --as NAME@HANDLE.",
                sys.stderr,
            )
            return
        if error.code == "pick_board":
            if args is not None and hasattr(args, "channel"):
                fix = "pass --channel B"
            else:
                fix = "board --as NAME@HANDLE <command>"
            self._print(
                f"pick_board: This window is bound to more than one board. Fix: {fix}.",
                sys.stderr,
            )
            return
        if error.code in {"no_window", "explicit_identity"}:
            hint = _HINTS[error.code]
            if error.details.get("reason") == "reclaim_requires_selector":
                hint = "Select the prior window with board --as NAME@HANDLE task reclaim T."
            self._print(f"{error.code}: {hint}", sys.stderr)
            return
        if error.code != "branch_required" or (args is not None and hasattr(args, "branch")):
            if (line := cli_errors.fix_line(error, args)) is not None:
                self._print(line + cleanup, sys.stderr)
                return
        if error.code == "not_in_team":
            from .store_roles import public_refusal, refusal_text

            fields = public_refusal(error.details)
            if fields:
                text = refusal_text(fields["task"], fields.get("team"), fields["agent"], fields["role"])
                self._print(f"not_in_team: {text}", sys.stderr)
                return
        hint = cli_tasks.merge_error_hint(error, args) or _HINTS.get(error.code, "Check the board and try again.")
        if error.details.get("join_lost") is True:
            hint = "The join may have succeeded. If the handle is unavailable, join under a new name."
        elif error.code == "not_allowed" and isinstance(channel := error.details.get("control_channel"), str):
            hint = f"Ask the lead of the control channel {_line(channel)} to shut down the board."
        elif error.code == "role_changed" and "generation" in error.details:
            holder = error.details.get("holder")
            hint = f"Current holder and generation {holder}:{error.details['generation']}."
            if self.actor is not None and holder == self.actor:
                hint = f"You already hold this role. {hint}"
        elif isinstance(error, _LeaseExpired):
            hint = "The last confirmed lease expired before renewal. Stop editing."
        elif isinstance(error, Busy) and error.details.get("ambiguous_write") is True:
            hint = "Read the thread before retrying."
        elif isinstance(error, ClaimLost):
            agent = error.details.get("agent")
            worktree = error.details.get("worktree")
            if isinstance(agent, str) and isinstance(worktree, str):
                hint = f"{_line(agent)} took over at {_line(worktree)}."
        self._print(f"{error.code} {_line(hint)}{cleanup}", sys.stderr)


def _line(text: object) -> str:
    return "".join(char if char.isprintable() else " " for char in str(text)).strip()


def _record(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise InvalidResponse()
    return value


def _records(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise InvalidResponse()
    return [_record(item) for item in value]


def _field(record: dict[str, object], key: str) -> object:
    try:
        return record[key]
    except KeyError:
        raise InvalidResponse() from None


def _text(record: dict[str, object], key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str):
        raise InvalidResponse()
    return value


def _items(value: object) -> str:
    if not isinstance(value, list):
        raise InvalidResponse()
    return ", ".join(_line(item) for item in value) or "-"


def _task_line(task: dict[str, object]) -> str:
    title = _line(_text(task, "title")) or "-"
    group = f" | group {_line(task['group'])}" if task.get("group") else ""
    rounds = cli_tasks.findings_rounds(task)
    findings = f" | findings rounds: {rounds}" if rounds is not None else ""
    return (
        f"{_text(task, 'id')} {_text(task, 'state')} {title}{group}"
        f" | builder {_field(task, 'builder') or '-'} | reviewer {_field(task, 'reviewer') or '-'}"
        f" | open questions {_field(task, 'open_questions')} | open decisions {_field(task, 'open_decisions')}{findings}"
    )


def _event(event: dict[str, object], *, short: bool = False, helpers: str = "") -> str:
    data = _record(event.get("data"))
    kind = _text(event, "type")
    summary = next((data[key] for key in ("text", "question", "answer", "commit", "claim_id")
                    if key in data), "")
    if kind == "verdict":
        summary = f"{_text(data, 'result')} {_text(data, 'commit')} {_text(data, 'text')}"
    if kind.startswith("doc."):
        detail = " ".join(str(data[field]) for field in ("reason", "reviewer", "result", "comment_id", "text") if field in data)
        summary = f"v{_field(data, 'version')} {detail}"
    if kind == "task.move":
        summary = cli_tasks.move_line(data)
    if kind in {"task.cancel", "task.own", "task.grant"}:
        summary = _text(data, "reason" if kind == "task.cancel" else "path")
    text = _line(summary)
    if short and len(text) > 120:
        text = text[:117] + "..."
    author = event.get("author") or "system"
    if kind == "decision.answer" and data.get("source") == "owner":
        author = f"owner, relayed by {author}"
    if kind.startswith(("decision.", "question.")):
        identifier = "decision_id" if kind.startswith("decision.") else "question_id"
        text = f"{_text(data, identifier)} {text}"
    if kind == "task.assign":
        text = f"builder {data.get('builder') or '-'} | reviewer {data.get('reviewer') or '-'}"
    if kind == "team.member":
        origin = data.get("from_team")
        moved = f"from {origin} " if isinstance(origin, str) and origin else ""
        text = f"{_text(data, 'action')} {_text(data, 'agent')} {moved}to {_text(data, 'team')}"
        if isinstance(data.get("released"), str):
            text += f" | released {_text(data, 'released')}"
    if kind in {"task.done", "pr.opened"}:
        text = cli_tasks.merge_line(kind, data)
    if short and kind == "pickup":
        commit = data.get("commit")
        text = _line(_text(data, "request"))
        if isinstance(commit, str):
            text += f" at {_line(commit)}"
    if short and kind == "pickup.nudge":
        text = _line(_nudge_summary(data))
    event_id = _text(event, "id")
    prefix = event_id
    if short and ("subject" in event or kind != "coordinator.replaced"):
        prefix += " " + _text(event, "subject" if "subject" in event else "task_id")
    if kind in {"coordinator.replaced", "lead.replaced", "team.replaced"}:
        if short:
            prefix += " " + _line(_text(data, "channel"))
        text = f"replaced {_text(data, 'previous')}"
    route = f" for {helpers}:" if helpers else ""
    return f"{prefix}{route} {_line(author)} {kind} {text}".rstrip()


def _handoff(result: dict[str, object]) -> str:
    summary = (
        f"{_text(result, 'task_id')} {_text(result, 'state')} | next {_field(result, 'next_to_act') or '-'} | "
        f"commit {_field(result, 'review_commit') or '-'} | unread {_field(result, 'unread_count')}"
    )
    coordinator = _line(_field(result, "coordinator") or "-")
    reviewer = _line(_field(result, "reviewer") or "-")
    lines = [
        f"{summary} | coordinator {coordinator} | reviewer {reviewer}",
        f"Owned files: {_items(_field(result, 'owned_files'))}",
    ]
    if result.get("last_move") is not None:
        event = _record(result["last_move"])
        lines.append(f"Move {_text(event, 'id')} {cli_tasks.move_line(_record(event.get('data')))}")
    rounds = cli_tasks.findings_rounds(result)
    if rounds is not None:
        lines.append(f"findings rounds: {rounds}")
        if rounds >= 2:
            lines.append("The next round should go to a different builder or model, or the lead should record why the current assignment should continue.")
    if result.get("claim_id"):
        lines.append(f"Claim {_line(result['claim_id'])}")
    if merged := _field(result, "merged_commit"):
        lines.append(f"Merged {_line(merged)}")
    for question in _records(_field(result, "open_questions")):
        lines.append(
            f"{_text(question, 'id')} question {_line(_text(question, 'asker'))} to "
            f"@{_line(_text(question, 'target'))} {_line(_text(question, 'question'))}"
        )
    lines.extend(_event(finding) for finding in _records(_field(result, "open_findings")))
    for decision in _records(_field(result, "open_decisions")):
        lines.append(
            f"{_text(decision, 'id')} {_line(_text(decision, 'question'))} | recommend "
            f"{_line(_text(decision, 'recommendation'))} | options {_items(_field(decision, 'options'))}"
        )
    return "\n".join(lines)


def _claim_line(claim: dict[str, object]) -> str:
    deadline = _field(claim, "lease_until")
    lease = "paused" if deadline is None else deadline
    return f"{_text(claim, 'task_id')} claim_id={_text(claim, 'id')} lease_until={lease}"


def _identity_line(agent: dict[str, object]) -> str:
    from .agent_kinds import kind_label
    label = kind_label(_text(agent, "kind"), _text(agent, "tool_name") if agent.get("tool_name") is not None else None)
    claims = _record(_field(agent, "saved_claims"))
    return (
        f"{_line(_text(agent, 'name'))}@{_line(_text(agent, 'handle'))} ({_line(label)}) | "
        f"channels {_items(_field(agent, 'channels'))} | joined_by {_line(_field(agent, 'joined_by') or '-')} | "
        f"saved claims {json.dumps(claims)}"
    )


def _git_root(value: str) -> str:
    return Repository.inspect(value).root


class _Session:
    def __init__(self, client: Client, paths: Paths) -> None:
        self.client = client
        self.paths = paths
        self._identity: dict[str, object] | None = None

    def identity(self) -> dict[str, object]:
        if self._identity is None:
            self._identity = self.client.request("GET", "/whoami")
        return self._identity

    def saved_claim(self, task: str) -> SavedClaim | None:
        if task.startswith(("R", "DOC-")):
            return None
        return self.paths.read_claim(_text(self.identity(), "name"), task)

    def claim_id(self, task: str) -> str | None:
        saved = self.saved_claim(task)
        return saved.claim_id if saved is not None else None

    def require_claim_id(self, task: str) -> str:
        claim = self.claim_id(task)
        if claim is None:
            self.task_request("POST", task, "claim/status")
            raise InvalidResponse()
        return claim

    def _forget(self, task: str, claim_id: str) -> None:
        self.paths.delete_claim(_text(self.identity(), "name"), task, claim_id)

    def save(self, claim: dict[str, object]) -> None:
        agent = _text(self.identity(), "name")
        if _text(claim, "agent") != agent:
            raise InvalidResponse()
        task = _text(claim, "task_id")
        saved = SavedClaim(_text(claim, "id"), _text(claim, "worktree"))

        def is_live() -> bool:
            try:
                live = self.task_request("POST", task, "claim/status", claim_id=saved.claim_id)
            except ClaimLost:
                return False
            return _text(live, "worktree") == saved.worktree

        self.paths.save_claim(agent, task, saved, is_live=is_live)
        if not is_live():
            self._forget(task, saved.claim_id)

    def check_claim(self, task: str, *, action: str = "claim/check") -> dict[str, object]:
        saved = self.saved_claim(task)
        if saved is None:
            return self.task_request("POST", task, "claim/status")
        try:
            cwd = Path.cwd()
            if not worktree_contains(saved.worktree, cwd):
                status = self.task_request("POST", task, "claim/status", claim_id=saved.claim_id)
                if action == "claim/check" and _field(status, "lease_until") is None:
                    return status
                raise WorktreeMismatch()
            live = self.task_request("POST", task, action, claim_id=saved.claim_id)
        except ClaimLost:
            self._forget(task, saved.claim_id)
            raise
        if not worktree_contains(_text(live, "worktree"), cwd):
            raise WorktreeMismatch()
        return live

    def task_request(
        self, method: str, task: str, action: str, /, *, deadline: float | None = None,
        **fields: object,
    ) -> dict[str, object]:
        return self.client.request(method, f"/tasks/{quote(task, safe='')}/{action}",
                                   deadline=deadline, **fields)

    def with_saved_claims(self) -> dict[str, object]:
        with check_server_build(check_skills=True):
            identity = self.identity()
        agent = _text(identity, "name")
        claims = {}
        for task in self.paths.saved_tasks(agent):
            with suppress(LocalFiles, OSError):
                if (saved := self.paths.read_claim(agent, task)) is not None:
                    claims[task] = asdict(saved)
        return {**identity, "saved_claims": claims}


def _serve(paths: Paths, port: int, selected: str | None, output: _Output) -> None:
    paths.prepare_home()

    def on_ready() -> None:
        if selected is None and cli_lifecycle.owner_terminal():
            try:
                cli_owner.open_board(paths, selected)
            except BoardError as error:
                output.error(error)
            else:
                output.show({"opened": True}, "Opened the board.")
                return
        output.show({"running": True}, "Board running.")

    try:
        serve(paths.db, port=port, on_ready=on_ready)
    except OSError as error:
        if error.errno == EADDRINUSE:
            raise _PortInUse() from None
        raise


def _join(args: argparse.Namespace, paths: Paths, selected: str | None, output: _Output) -> None:
    name = canonical_name(args.name) if args.name is not None and args.resume else args.name
    fields: dict[str, object] = {"name": name, "kind": args.kind, "tool": args.tool, "role": args.role, "focus": args.focus}
    join_window = None
    binding_skip = None
    if args.resume is not None:
        if name is None or args.channel is not None or args.team is not None:
            raise InvalidInput()
        target = f"{name}@{args.resume}"
        if selected is not None and selected != target:
            raise IdentityConflict()
        selected = target
        fields["resume"] = args.resume
        fields["cwd"] = str(Path.cwd())
    else:
        if args.helper != (selected is not None):
            if args.helper:
                raise NoSession()
            raise InvalidInput()
        if args.helper:
            fields["helper"] = True
        else:
            join_window = detect_window(os.environ, args.kind)
            if join_window.kind is None:
                raise InvalidInput()
            fields["kind"] = join_window.kind
            if join_window.key is not None and args.channel is not None and len(args.channel) == 1:
                binding_skip = cli_identity.preflight_join_board(paths, join_window.key, args.channel[0])
        fields["channels"] = args.channel
        fields["team"] = args.team
        repo = Repository.inspect(Path.cwd())
        fields.update(repo=repo.root, git_dir=repo.git_dir)

    proof = paths.read_session(selected) if selected is not None else None
    client = Client(paths.socket, proof)
    paths.prepare_sessions()
    try:
        result = client.request("POST", "/join", deadline=None, **fields)
        session = Session(_text(result, "name"), _text(result, "handle"), _text(result, "secret"))
        output.hide(session.secret)
        paths.save_session(session)
    except Busy as error:
        if error.details.get("ambiguous_write") is True:
            error.details["join_lost"] = True
        raise
    except (InvalidResponse, LocalFiles) as error:
        error.details["join_lost"] = True
        raise
    except OSError as error:
        raise LocalFiles(join_lost=True) from error
    if binding_skip is None and join_window is not None and join_window.key is not None:
        try:
            cli_identity.bind_ordinary_join(paths, join_window.key, session, eligible=join_window.eligible)
        except BoardError as error:
            binding_skip = error.code
        except (OSError, UnicodeError):
            binding_skip = LocalFiles.code
    prefix = f"board --as {session.name}@{session.handle}"
    output.show({"name": session.name, "handle": session.handle, "prefix": prefix}, prefix)
    if binding_skip is not None:
        _JOIN_LOG.warning("join_binding_skipped %s", binding_skip)
        warning = f"Window binding skipped ({binding_skip}). Use the selector printed by join."
        output.show({"warning": warning, "code": binding_skip}, f"Warning: {warning}", stream=sys.stderr)


def _read_thread(session: _Session, task: str, read_all: bool) -> dict[str, object]:
    claim = session.claim_id(task)
    if not read_all:
        return session.task_request("GET", task, "thread", claim_id=claim)
    pages: list[list[dict[str, object]]] = []
    before = None
    truncated = False
    for _ in range(_MAX_THREAD_PAGES):
        page = _records(session.task_request(
            "GET", task, "thread", claim_id=claim, limit=MAX_PAGE_SIZE, before=before,
        ).get("events"))
        pages.append(page)
        if len(page) < MAX_PAGE_SIZE:
            break
        cursor = _text(page[0], "id")
        if (
            len(page) > MAX_PAGE_SIZE or not re.fullmatch(r"e-[1-9][0-9]{0,18}", cursor)
            or (before is not None and int(cursor[2:]) >= int(before[2:]))
        ):
            raise InvalidResponse()
        before = cursor
    else:
        older = _records(session.task_request(
            "GET", task, "thread", claim_id=claim, limit=1, before=before,
        ).get("events"))
        truncated = bool(older)
    result: dict[str, object] = {"events": [event for page in reversed(pages) for event in page]}
    if truncated:
        result["truncated"] = True
    return result


def _exit_status(returncode: int) -> int:
    return returncode if returncode >= 0 else 128 - returncode


def _stop_child(child: subprocess.Popen[bytes], sig: signal.Signals) -> None:
    deadline = monotonic() + _CHILD_GRACE_SECONDS
    try:
        os.killpg(child.pid, sig)
        child.wait(timeout=_CHILD_GRACE_SECONDS)
        # The leader may exit before the rest of its process group.
        while (remaining := deadline - monotonic()) > 0:
            os.killpg(child.pid, 0)
            sleep(min(0.05, remaining))
    except (ProcessLookupError, subprocess.TimeoutExpired):
        pass
    finally:
        # A descendant may have ignored the initial signal after the leader exited.
        with suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        with suppress(subprocess.TimeoutExpired):
            child.wait(timeout=1)


def _lease_deadline(reply: dict[str, object]) -> float:
    deadline = _field(reply, "lease_until")
    if deadline is None:
        return monotonic() + LEASE_SECONDS
    if isinstance(deadline, bool) or not isinstance(deadline, (float, int)) or not math.isfinite(deadline):
        raise InvalidResponse()
    return monotonic() + max(0.0, deadline - time())


def _wait_with_renewals(
    child: subprocess.Popen[bytes], session: _Session, task: str, claim: str, deadline: float,
    *, runtime_deadline: float = math.inf,
) -> int:
    retrying = False
    while True:
        bound = min(deadline, runtime_deadline)
        now = monotonic()
        if now >= bound:
            raise _RunTimeout() if runtime_deadline <= deadline else _LeaseExpired()
        interval = _RENEW_RETRY_SECONDS if retrying else (deadline - now) / 3
        try:
            return _exit_status(child.wait(timeout=min(interval, bound - now)))
        except subprocess.TimeoutExpired:
            pass
        if monotonic() >= bound:
            raise _RunTimeout() if runtime_deadline <= deadline else _LeaseExpired()
        try:
            reply = session.task_request("POST", task, "renew", claim_id=claim, deadline=bound)
            deadline = _lease_deadline(reply)
        except (ClaimLost, NotAllowed, SandboxDenied, SessionReplaced):
            raise
        except BoardError:
            retrying = True
        else:
            retrying = False


def _run(session: _Session, task: str, argv: list[str], output: _Output, *, max_seconds: float) -> int:
    try:
        live = session.check_claim(task, action="renew")
        claim = _text(live, "id")
        deadline = _lease_deadline(live)
    except ClaimLost as error:
        output.error(error)
        return 1

    child: subprocess.Popen[bytes] | None = None
    received: signal.Signals | None = None
    stop_with: signal.Signals | None = None
    previous = {}

    def interrupted(number: int, frame: object) -> None:
        nonlocal received
        if received is None:
            received = signal.Signals(number)
            # During Popen, defer raising until the child handle is available.
            if child is not None:
                raise _RunSignal(received)

    try:
        for sig in _RUN_SIGNALS:
            previous[sig] = signal.signal(sig, interrupted)
        try:
            runtime_deadline = monotonic() + max_seconds
            child = subprocess.Popen(argv, start_new_session=True)
        except (OSError, ValueError):
            raise _CommandFailed() from None
        if received is not None:
            raise _RunSignal(received)
        return _wait_with_renewals(child, session, task, claim, deadline, runtime_deadline=runtime_deadline)
    except _RunSignal as error:
        stop_with = error.sig
        return 128 + error.sig
    except _RunTimeout as error:
        stop_with = signal.SIGTERM
        output.error(error)
        return 124
    except ClaimLost as error:
        stop_with = signal.SIGTERM
        output.error(error)
        return 1
    finally:
        active, child = child, None
        try:
            if active is not None and (stop_with is not None or active.returncode is None):
                _stop_child(active, stop_with or signal.SIGTERM)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def _brief(file: str) -> str:
    with Path(file).open("rb") as stream:
        data = stream.read(MAX_BRIEF_BYTES + 1)
    if len(data) > MAX_BRIEF_BYTES:
        raise TooLarge()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise InvalidInput() from None


_PICKUP_LABELS = {
    "review": "review request", "question": "question", "decision": "owner answer", "assignment": "assignment",
}


def _nudge_summary(data: dict[str, object]) -> str:
    stage, waited = _field(data, "stage"), _field(data, "waited_s")
    if type(stage) is not int or type(waited) is not int or waited < 0:
        raise InvalidResponse()
    label = _PICKUP_LABELS.get(_text(data, "kind"), "pickup request")
    minutes, seconds = divmod(waited, 60)
    hours, minutes = divmod(minutes, 60)
    duration = f"{hours} h {minutes:02d} min" if hours else f"{minutes} min" if minutes else f"{seconds} s"
    target = _field(data, "target")
    who = f" for {_line(target)}" if isinstance(target, str) else ""
    late = " (late)" if data.get("late") is True else ""
    return f"stage {stage}: {_text(data, 'request')} {label}{who}, waiting {duration}{late}"


def _routed_helpers(event: dict[str, object], routed: dict[str, object]) -> str:
    names = routed.get(_text(event, "id"), [])
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise InvalidResponse()
    return ", ".join(_line(name) for name in names)


def _show_wait(result: dict[str, object], output: _Output) -> int:
    for marker in ("timeout", "replaced"):
        if result == {marker: True}:
            output.show(result, marker)
            return 1
    entries = _records(result.get("entries"))
    routed = _record(result.get("routed", {}))
    lines = ((str(event["delivery"]) + " " if event.get("delivery") in ("action", "info") else "")
             + _event(event, short=True, helpers=_routed_helpers(event, routed)) for event in entries)
    output.show(result, "\n".join(lines))
    return 0


def _listen(client: Client, timeout: float, output: _Output) -> int:
    if timeout == 0:
        return _show_wait(client.request("GET", "/wait", timeout=0.0), output)

    deadline = monotonic() + timeout
    # Give the final poll time to deliver its reply after the server-side wait ends.
    reply_deadline = deadline + _LISTEN_REPLY_GRACE_SECONDS
    while (now := monotonic()) < deadline:
        poll_end = min(now + 30.0, deadline)
        try:
            result = client.request("GET", "/wait", timeout=poll_end - now, deadline=reply_deadline)
        except Unreachable as error:
            # The final long poll can hit the socket deadline before its timeout reply arrives.
            cause = error.__context__
            reason = cause.reason if isinstance(cause, URLError) else cause
            if isinstance(reason, TimeoutError) and monotonic() >= deadline:
                break
            raise
        if result != {"timeout": True}:
            return _show_wait(result, output)
        # A server that ends a poll early should not cause a busy retry loop.
        remaining = poll_end - monotonic()
        if remaining > 0:
            sleep(remaining)
    return _show_wait({"timeout": True}, output)


def _claim(args: argparse.Namespace, session: _Session, output: _Output) -> int:
    try:
        claim = cli_worktrees.acquire(args, session)
    except NotFound:
        if args.ready is None:
            raise
        output.show({"nothing_ready": True}, "nothing ready")
        return 1
    session.save(claim)
    output.show(claim, _claim_line(claim))
    return 0


def _task(args: argparse.Namespace, session: _Session, output: _Output) -> int:
    match args.action:
        case "claim":
            return _claim(args, session, output)
        case "create":
            event = session.client.request("POST", "/tasks", channel=args.channel, brief=_brief(args.brief),
                                           builder=args.builder, reviewer=args.reviewer, owned_files=args.owned_file,
                                           team=args.team, group=args.group, brief_path=args.brief)
            output.show(event, f"{_text(event, 'task_id')} created {_text(event, 'id')}")
        case "next":
            result = session.client.request("GET", "/tasks/next", channel=args.channel)
            tasks = _records(result.get("tasks"))
            output.show(result, "\n".join(f"{_text(task, 'id')} {_line(_text(task, 'title'))}" for task in tasks)
                        or "nothing ready")
        case "assign":
            event = cli_review.assign(session, args)
            output.show(event, cli_review.line(event) or _event(event))
        case "move":
            event = cli_tasks.move(session, args)
            output.show(event, _event(event))
        case "cancel" | "own":
            event = cli_tasks.own(session, args) if args.action == "own" else cli_tasks.cancel(session, args)
            output.show(event, _event(event))
        case "grant":
            event = cli_tasks.grant(session, args)
            output.show(event, _event(event))
        case "reclaim":
            cli_tasks.reclaim(session, args, output)
        case "pr" | "merged" | "done":
            cli_tasks.merge(session, args, output)
    return 0


def _startup_command(args: argparse.Namespace, paths: Paths, selected: str | None, output: _Output) -> int:
    command = args.command
    if command == "open":
        cli_owner.open_board(paths, selected, rotate=args.rotate)
        output.show({"opened": True}, "Opened the board.")
        return 0
    if command == "up":
        if selected is not None or any(value is not None for value in (args.name, args.kind, args.channel, args.branch, args.tool, args.role, args.focus)):
            result = cli_lifecycle.up(paths, selected, name=args.name, kind=args.kind, tool=args.tool, role=args.role, focus=args.focus,
                                      channel=args.channel, branch=args.branch)
            output.show(result, cli_lifecycle.format_up(result))
        else:
            cli_owner.require_terminal(selected)
            cli_lifecycle.start(paths)
            cli_owner.open_board(paths, selected)
            output.show({"opened": True}, "Opened the board.")
        return 0
    if command == "down":
        if selected is None:
            cli_owner.owner_operation(paths, selected, lambda client: cli_lifecycle.down(paths, None, owner=client))
        else:
            cli_lifecycle.down(paths, selected)
        output.show({"stopped": True}, "Board stopped.")
        return 0
    if command == "serve":
        _serve(paths, args.port, selected, output)
        return 0
    _join(args, paths, selected, output)
    return 0


def _execute(args: argparse.Namespace, paths: Paths, output: _Output) -> int:
    command = args.command
    flag, env = args.selector, os.environ.get("BOARD_AS")
    if command == "open":
        return _startup_command(args, paths, flag, output)
    selectors = ["@".join(window(value)) for value in (flag, env) if value is not None]
    if len(set(selectors)) > 1:
        raise IdentityConflict()
    selected = selectors[0] if selectors else None
    if command == "slot" and args.action == "who" and selected is None and cli_lifecycle.owner_terminal():
        from . import cli_slots

        page = cli_owner.owner_operation(paths, selected, lambda client: cli_slots.who(args, client))
        output.show(page, cli_slots.render_page(page))
        return 0
    if command == "slot" and args.action == "release" and args.force:
        result = cli_owner.owner_operation(paths, selected, lambda client: client.request("POST", "/slots/force-release", name=args.name))
        output.show(result, f"Released {args.name}.")
        return 0
    if command in {"up", "down", "serve", "join"}:
        return _startup_command(args, paths, selected, output)
    if command == "task" and args.action == "reclaim" and selected is None:
        raise cli_identity.ExplicitIdentity(reason="reclaim_requires_selector")
    selected = cli_identity.resolve_acting(os.environ, paths, selected, board=getattr(args, "board" if command == "doc" else "channel", None))
    if selected is None:
        raise NoSession()
    if command == "task" and args.action in {"create", "assign"}:
        if args.builder is not None:
            args.builder = canonical_name(args.builder)
        if args.reviewer is not None:
            args.reviewer = canonical_name(args.reviewer)
    proof = paths.read_session(selected)
    output.actor = proof.name
    output.hide(proof.secret)
    client = Client(paths.socket, proof)
    session = _Session(client, paths)
    if command == "slot":
        from . import cli_slots

        result, line, code = cli_slots.execute(args, client)
        if line:
            output.show(result, line)
        return code
    if command == "doc":
        from . import cli_docs
        document = cli_docs.execute(args, client)
        output.show(document, cli_docs.render(document))
        return 0
    match command:
        case "team" if args.action == "create":
            result = client.request("POST", "/team/create", channel=args.channel, team=args.team)
            output.show(result, f"{args.channel} team {args.team}")
        case "coordinator" | "lead" | "team":
            result = client.request("POST", f"/{command}/take", channel=args.channel,
                                    team=getattr(args, "team", None), replace=args.replace, expect=args.expect)
            status = " (already held)" if result.get("already_held") is True else ""
            output.show(result, f"{args.channel} {getattr(args, 'team', command)} {_text(result, 'holder')}:{result['generation']}{status}")
        case "repo":
            result = cli_lifecycle.attach(paths, selected, branch=args.branch, channel=args.channel)
            output.show(result, cli_lifecycle.format_attach(result))
        case "whoami":
            agent = session.with_saved_claims()
            output.show(agent, _identity_line(agent))
        case "who":
            from .cli_presence import project_who, render_who

            chosen = (("channel", args.channel), ("before", args.before), ("all", "1" if args.all else None))
            filters: dict[str, Any] = {name: value for name, value in chosen if value is not None}
            page = project_who(client.request("GET", "/who", **filters))
            output.show(page, render_who(page, clean=_line))
        case "handoff":
            handoff = session.task_request("GET", args.task, "handoff", claim_id=session.claim_id(args.task))
            output.show(handoff, _handoff(handoff))
        case "read":
            thread = _read_thread(session, args.task, args.all)
            lines = [_event(event) for event in _records(thread.get("events"))]
            if thread.get("truncated") is True:
                lines.insert(0, f"Earlier events omitted (showing the newest {len(lines)}).")
            output.show(thread, "\n".join(lines))
        case "show":
            output.show(*cli_show.fetch(client, args.event))
        case "tasks":
            result = client.request("GET", "/tasks", channel=args.channel, all="1" if args.all else None,
                                    unrouted="1" if args.unrouted else None, before=args.before)
            output.show(result, "\n".join(_task_line(task) for task in _records(result.get("tasks"))) or "no tasks")
        case "task":
            return _task(args, session, output)
        case "takeover":
            claim = cli_worktrees.acquire(args, session)
            session.save(claim)
            output.show(claim, _claim_line(claim))
        case "claim" | "renew":
            claim = session.check_claim(args.task) if command == "claim" else session.task_request(
                "POST", args.task, "renew", claim_id=session.require_claim_id(args.task),
            )
            output.show(claim, _claim_line(claim))
        case "run":
            return _run(session, args.task, args.argv, output, max_seconds=args.max_seconds)
        case "wait":
            filters = {k: v for k, v in (("type", args.type), ("task", args.task)) if v is not None}
            if args.for_me:
                return _show_wait(client.request("GET", "/wait", timeout=args.timeout, **filters), output)
            mode = "needs_me" if args.needs_me else "all"
            return _show_wait(client.request("POST", "/wait", timeout=args.timeout, mode=mode), output)
        case "listen":
            return _listen(client, args.timeout, output)
        case "pickup":
            result, request, text = cli_pickup.pickup(args, client)
            output.show(result, f"{text}\n{_event(request, short=True)}")
        case "wake":
            result, text, exit_status = cli_pickup.wake(args, client, output.hide)
            output.show(result, text)
            return exit_status
        case "ack":
            if args.all:
                result = client.request("POST", "/ack", all=True, type=args.type, task=args.task)
            else:
                result = client.request("POST", "/ack", event_ids=args.ids)
            suffix = f", skipped {result['skipped']}" if result.get("skipped") else ""
            output.show(result, f"acked {_field(result, 'acked')}{suffix}")
        case "post" | "review" | "decision" | "ask" | "answer":
            event = _action(args, session)
            output.show(event, cli_review.line(event) or _event(event))
    return 0


def _action(args: argparse.Namespace, session: _Session) -> dict[str, object]:
    if args.command == "post":
        return session.task_request("POST", args.task, "post", text=args.text, cause=args.cause,
                                    claim_id=session.claim_id(args.task))
    if args.command == "ask":
        return session.task_request("POST", args.task, "ask", target=args.target, text=args.text, cause=args.cause)
    if args.command == "answer":
        return session.client.request("POST", f"/questions/{quote(args.id, safe='')}/answer",
                                      text=args.text, cause=args.cause)
    if args.command == "decision":
        if args.action == "answer":
            return session.client.request("POST", f"/decisions/{quote(args.id, safe='')}/answer",
                                          relayed=args.relayed)
        # The coordinator typically has no session claim for the builder's task.
        return session.task_request("POST", args.task, "decision/ask", question=args.question,
                                    recommendation=args.rec, options=args.option, cause=args.cause,
                                    claim_id=session.claim_id(args.task))
    if args.action == "request":
        return session.task_request("POST", args.task, "review/request", commit=args.commit, cause=args.cause,
                                    claim_id=session.require_claim_id(args.task))
    return cli_review.review(session, args)


def main() -> int:
    """Run the installed board command and return its process exit status."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    parser = _parser()
    args = parser.parse_args()
    _validate(parser, args)
    output = _Output(args.json)
    try:
        with check_server_build():
            return cast(int, getattr(args, "execute_local", _execute)(args, Paths(), output))
    except KeyboardInterrupt:
        return 130
    except BoardError as error:
        hint = cli_pickup.error_hint(args, error) or cli_worktrees.error_hint(error)
        output.error(error, hint=hint, args=args)
        if isinstance(error, IdentityConflict):
            return 2
    except (OSError, UnicodeError):
        output.error(LocalFiles())
    except sqlite3.Error:
        output.error(StorageError())
    return 3


if __name__ == "__main__":
    sys.exit(main())
