"""Command-line interface for Agent Board."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import asdict
from contextlib import nullcontext, suppress
from errno import EADDRINUSE
from io import TextIOWrapper
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, TextIO, cast
from urllib.parse import quote

from .cli_parser import parser as _parser, validate as _validate
from .client import Client, InvalidResponse, StorageError, check_server_build
from .errors import (
    AttachmentTypeRefused, BoardError, Busy, ClaimLost, IdentityConflict, InvalidInput, NoSession, NotGitRoot, TooLarge, WorktreeMismatch, error_reason,
)
from .paths import LocalFiles, Paths, SavedClaim
from .server import serve
from .store import MAX_BRIEF_BYTES, MAX_PAGE_SIZE
from .store_common import worktree_contains
from .store_repo import Repository
from . import (
    cli_attachments, cli_claim, cli_errors, cli_identity, cli_lifecycle, cli_opencode, cli_owner, cli_pickup, cli_review, cli_run, cli_show,
    cli_tasks, cli_wait, cli_worktrees, post_notice, program_rights, reachability,
)
from .store_identity import Session, canonical_name, window
from .store_signoff import blocking_reviewer
from .web_startup import PortInUse
from .window import detect_window

_MAX_THREAD_PAGES = 20

_JOIN_LOG = logging.getLogger(f"{__name__}.join")
_JOIN_LOG.addHandler(logging.NullHandler())  # The CLI renders its own warning on stderr.

_RESUME_COMMAND = "board join NAME --resume HANDLE --kind KIND"
_RECOVER_IDENTITY = (
    f"Use {_RESUME_COMMAND} with your saved handle, or ask the person who launched you for your selector. "
    "With a selector, run board --as NAME@HANDLE <command>."
)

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
    "invalid_transition": "Check the current task state with board handoff T.",
    "local_files": "Check board home, claim state, and file permissions.",
    "no_claim": "Claim the task or restore its saved claim before resuming.",
    "no_session": "Run board join to start a window.",
    "owner_file_permissions": "Run chmod 600 on the owner token files.",
    "rotation_failed": "Rotation did not happen; old sign-ins stay valid. Run board open --rotate again.",
    "rotation_pending": "Rotation saved; run board open to finish.",
    "owner_refused": "Restart the board server if it predates board open; otherwise check the owner token file.",
    "owner_terminal_only": "Ask the owner to run board open, board up, or board down from a real terminal app.",
    "browser_open_failed": "Check the local browser and run board open again.",
    "stale_pickup": "Read the thread; that request was replaced or closed.",
    "session_replaced": "Stop using this window. Its session has been replaced.",
    "identity_conflict": "Use the same identity for --as and BOARD_AS.",
    "no_window": f"No window identity is selected. {_RECOVER_IDENTITY}",
    "explicit_identity": f"This window has no implicit identity. {_RECOVER_IDENTITY}",
    "pick_board": "This window is bound to more than one board. Fix: pass --channel B, or board --as NAME@HANDLE <command>.",
    "board_running": "Another board is already serving this database or state directory.",
    "socket_path_too_long": "Choose a shorter BOARD_STATE path.",
    "schema_new": "Start the board with a version that supports this database.",
    "migration_failed": "Check the board database and its backup directory before retrying.",
    "schema_old": ("This version cannot upgrade the board's database, and nothing in it changed. "
                   "Keep the file and use the Agent Board version that last opened it."),
    "name_taken": "Resume with the saved handle or join under a new name.",
    "lead_taken": "Use --replace --expect HOLDER:GENERATION for a handover.",
    "team_taken": "Use --replace --expect HOLDER:GENERATION for a handover.",
    "role_changed": "Read the current holder and generation.",
    "holds_claim": "Finish or release current work before taking the lead.",
    "wrong_branch": "Use the channel's bound working branch.",
    "branch_required": "Check the channel's bound working branch.",
    "claim_changed": "Read the handoff for the current stale claim.",
    "not_in_team": "Run board who --channel CHANNEL to check team membership.",
    "lead_cannot_build": "Assign a team member to build.",
    "files_overlap": "Check the owned paths on other unfinished tasks.",
    "coordinator_taken": "Use --replace for an authorized handover.",
    "no_reviewer": "Ask the coordinator to assign a reviewer.",
    "not_git_root": "Pass the root of a Git worktree.",
    "stale_pass": "Use the current passing verdict as --cause.",
    "too_many_questions": "Close an open question before asking another.",
    "worktree_in_use": "Choose a checkout outside other live or paused worktrees.",
    "use_doc_command": "Use board doc comment DOC-N --text TEXT for document discussion.",
    "not_a_task": "Use a task ID for workflow commands.",
    "no_route": "Check the channel lead and team coordinator.",
    "no_team": "Run board who --channel CHANNEL to find an existing team.",
    "not_allowed": "Check your board identity and role.",
    "not_found": "Check the task, event, or agent identifier.",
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

    def _refuse(self, error: BoardError, text: str) -> None:
        # Every refusal leaves here, so --json covers all of them: the same line plus the approved code and reason.
        reason = error_reason(error.code, error.details.get("reason"))
        self._print(json.dumps({"error": error.code, "reason": reason, "message": text}) if self.as_json else text, sys.stderr)

    def error(self, error: BoardError, *, hint: str | None = None, args: argparse.Namespace | None = None) -> None:
        if hint is not None:
            self._refuse(error, f"{error.code} {_line(hint)}")
            return
        if error.code == AttachmentTypeRefused.code:
            reason = error.details.get("reason")
            if isinstance(reason, str) and (attachment_hint := cli_attachments.PATH_REFUSAL_HINTS.get(reason)) is not None:
                self._refuse(error, f"{error.code} {attachment_hint}")
                return
        if error.code == "doc_conflict":
            from . import cli_docs

            self.show({"error": error.code, "details": error.details}, error.code + " " + cli_docs.render(error.details), stream=sys.stderr)
            return
        checkout = error.details.get("checkout")
        cleanup = f" Inspect the checkout at {_line(checkout)} before manual cleanup." if isinstance(checkout, str) else ""
        if error.code == "identity_conflict" and error.details.get("reason") == "other_window":
            self._refuse(error, "identity_conflict: other_window. That selector belongs to another window. "
                         "Fix: select your own identity with board --as NAME@HANDLE.")
            return
        if error.code == "identity_conflict" and error.details.get("reason") == "pinned":
            self._refuse(error, "identity_conflict: pinned. This agent's chat is being woken right now; keep using board --as NAME@HANDLE there. "
                         "For a Claude terminal, closing it to retry the join in about a minute ends that terminal's wake: "
                         "getting it back needs a new channel-setup line, a relaunch and the lead's approval. "
                         "For a Codex chat, ask the channel lead to run board wake disable NAME, then retry the join.")
            return
        if error.code == "pick_board":
            if args is not None and hasattr(args, "channel"):
                fix = "pass --channel B"
            else:
                fix = "board --as NAME@HANDLE <command>"
            self._refuse(error, f"pick_board: This window is bound to more than one board. Fix: {fix}.")
            return
        if error.code != "branch_required" or (args is not None and hasattr(args, "branch")):
            if (line := cli_errors.fix_line(error, args)) is not None:
                if reviewer := blocking_reviewer(error.code, error.details):
                    line += f" Reviewer: {reviewer}."
                if error.details.get("reason") == "opencode_missing" and program_rights.opencode_advice(Paths()) is not None:
                    line += f" {cli_opencode.REFUSED} The owner can run board status in their own terminal to see what to do."
                self._refuse(error, line + cleanup)
                return
        if error.code in {"no_window", "explicit_identity"}:
            hint = _HINTS[error.code]
            if error.details.get("reason") == "reclaim_requires_selector":
                hint = "Select the prior window with board --as NAME@HANDLE task claim T."
            self._refuse(error, f"{error.code}: {hint}")
            return
        if error.code == "not_in_team":
            from .store_roles import public_refusal, public_refusal_text

            fields = public_refusal(error.details)
            if fields:
                text = public_refusal_text(fields)
                self._refuse(error, f"not_in_team: {text}")
                return
        hint = cli_tasks.merge_error_hint(error, args) or cli_tasks.claim_error_hint(error) or _HINTS.get(error.code, "Check the board and try again.")
        if error.details.get("join_lost") is True:
            hint = "The join may have succeeded. If the handle is unavailable, join under a new name."
        elif error.code == "not_allowed" and isinstance(channel := error.details.get("control_channel"), str):
            hint = f"Ask the lead of the control channel {_line(channel)} to shut down the board."
        elif error.code == "role_changed" and "generation" in error.details:
            holder = error.details.get("holder")
            hint = f"Current holder and generation {holder}:{error.details['generation']}."
            if self.actor is not None and holder == self.actor:
                hint = f"You already hold this role. {hint}"
        elif isinstance(error, cli_run.LeaseExpired):
            hint = "The last confirmed lease expired before renewal. Stop editing."
        elif isinstance(error, Busy) and error.details.get("ambiguous_write") is True:
            hint = "Read the thread before retrying."
        elif isinstance(error, ClaimLost):
            agent = error.details.get("agent")
            worktree = error.details.get("worktree")
            if isinstance(agent, str) and isinstance(worktree, str):
                hint = f"{_line(agent)} took over at {_line(worktree)}."
        self._refuse(error, f"{error.code} {_line(hint)}{cleanup}")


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
    line = f"{prefix}{route} {_line(author)} {kind} {text}".rstrip()
    attachments = cli_show.attachment_labels(event)
    return f"{line} | attachments: {', '.join(attachments)}" if attachments else line


def _question_preview(value: str) -> str:
    text = _line(value)
    return text if len(text) <= 160 else text[:159] + "…"


def _handoff(result: dict[str, object]) -> str:
    summary = (
        f"{_text(result, 'task_id')} {_text(result, 'state')} | next {_field(result, 'next_to_act') or '-'} | "
        f"commit {_field(result, 'review_commit') or '-'} | unread {_field(result, 'unread_count')}"
    )
    coordinator = _line(_field(result, "coordinator") or "-")
    reviewer = _line(_field(result, "reviewer") or "-")
    lines = []
    for question in _records(_field(result, "open_questions")):
        lines.append(
            f"{_text(question, 'id')} question {_text(question, 'event_id')} "
            f"{_line(_text(question, 'asker'))} to @{_line(_text(question, 'target'))} "
            f"{_question_preview(_text(question, 'question'))}"
        )
    for question in _records(result.get("answered_questions", [])):
        lines.append(
            f"{_text(question, 'id')} answered | {_text(question, 'event_id')} "
            f"{_line(_text(question, 'asker'))} to @{_line(_text(question, 'target'))} "
            f"{_question_preview(_text(question, 'question'))} | {_text(question, 'answer_event_id')} "
            f"{_line(_text(question, 'answerer'))} {_question_preview(_text(question, 'answer'))}"
        )
    lines.extend((
        f"{summary} | coordinator {coordinator} | reviewer {reviewer}",
        f"Owned files: {_items(_field(result, 'owned_files'))}",
    ))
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
    if result.get("close_basis") == "owner_signoff" and isinstance(recorder := result.get("signoff_recorded_by"), str):
        lines.append(f"Owner sign-off recorded by {_line(recorder)}")
    if (request := cli_tasks.open_review_line(result)) is not None:
        lines.append(request)
    if merged := _field(result, "merged_commit"):
        lines.append(f"Merged {_line(merged)}")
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

    def save(self, claim: dict[str, object]) -> bool:
        """Record a claim. False: another saved claim was kept, because the board did not say which is live."""
        agent = _text(self.identity(), "name")
        if _text(claim, "agent") != agent:
            raise InvalidResponse()
        task = _text(claim, "task_id")
        saved = SavedClaim(_text(claim, "id"), _text(claim, "worktree"))

        def status() -> bool | None:
            """Whether the board says this claim is live; None when it gave no usable answer."""
            try:
                live = self.task_request("POST", task, "claim/status", claim_id=saved.claim_id)
                return _text(live, "worktree") == saved.worktree
            except ClaimLost:
                return False
            except BoardError:
                return None

        answers: list[bool | None] = []

        def may_replace() -> bool:
            answers.append(status())
            return answers[-1] is True  # A failed request is never proof that a claim is live.

        self.paths.save_claim(agent, task, saved, is_live=may_replace)
        if answers == [None]:
            return False
        if status() is False:
            self._forget(task, saved.claim_id)
        return True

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

    def attachment_request(self, path: str, paths: Sequence[Path], /, **fields: object) -> dict[str, object]:
        with cli_attachments.snapshot_files(paths) as files:
            return self.client.request_with_attachments(path, {key: value for key, value in fields.items() if value is not None}, files)

    def task_request(
        self, method: str, task: str, action: str, /, *, deadline: float | None = None,
        attach: Sequence[Path] | None = None,
        **fields: object,
    ) -> dict[str, object]:
        path = f"/tasks/{quote(task, safe='')}/{action}"
        if attach:
            return self.attachment_request(path, attach, **fields)
        return self.client.request(method, path, deadline=deadline, **fields)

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
        hint = "To open the owner page, run board open from a real terminal app."
        output.show({"hint": hint}, hint, stream=sys.stderr)
        output.show({"running": True}, "Board running.")

    try:
        serve(paths.db, port=port, on_ready=on_ready)
    except OSError as error:
        if error.errno == EADDRINUSE:
            raise PortInUse(port=port) from None
        raise


def _join(args: argparse.Namespace, paths: Paths, selected: str | None, output: _Output) -> None:
    name = canonical_name(args.name) if args.name is not None and args.resume is not None else args.name
    fields: dict[str, object] = {"name": name, "kind": args.kind, "tool": args.tool, "role": args.role, "focus": args.focus}
    join_window = None
    binding_skip = None
    resumed = None
    if args.resume is not None:
        if name is None or args.channel is not None or args.team is not None:
            raise InvalidInput()
        if args.resume:
            target = f"{name}@{args.resume}"
        else:
            # Without a handle: this host window's own binding names the session (spec 3.9).
            try:
                target = cli_identity.recover_selector(os.environ, paths, name, args.kind)
            except cli_identity.NoWindow as error:
                # A host without a window key has no binding to read: only the launcher has the selector.
                raise cli_identity.NoWindow(reason="no_binding") from error
            fields["kind"] = detect_window(os.environ, args.kind).kind
            fields["recover"] = True
        if selected is not None and selected != target:
            raise IdentityConflict()
        selected = resumed = target
        fields["resume"] = window(target)[1]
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

    fields["opencode_chat"] = cli_opencode.chat_for(fields["kind"], os.environ)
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
    if resumed is not None:
        cli_claim.rebind(output, paths, resumed, session)
    if binding_skip is not None:
        _JOIN_LOG.warning("join_binding_skipped %s", binding_skip)
        warning = f"Window binding skipped ({binding_skip}). Use the selector printed by join."
        output.show({"warning": warning, "code": binding_skip}, f"Warning: {warning}", stream=sys.stderr)
    if join_window is not None and join_window.kind is not None and cli_identity.has_join_twin(paths, session, join_window.kind):
        warning = ("An agent with the same base name is already registered in this channel. Use the printed selector to run board who. "
                   f"If it is your earlier identity, run {_RESUME_COMMAND}.")
        output.show({"warning": warning, "code": "join_same_role_kind"}, f"Warning: {warning}", stream=sys.stderr)
    reachability.after_join(output, paths.socket, session, join_window, resumed)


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


def _task(args: argparse.Namespace, session: _Session, output: _Output) -> int:
    match args.action:
        case "claim":
            return cli_claim.claim(args, session, output)
        case "create":
            event = session.client.request("POST", "/tasks", channel=args.channel, brief=_brief(args.brief),
                                           builder=args.builder, reviewer=args.reviewer, owned_files=args.owned_file,
                                           team=args.team, group=args.group, brief_path=args.brief,
                                           initial_state="backlog" if args.backlog else None)
            output.show(event, f"{_text(event, 'task_id')} created {_text(event, 'id')}")
        case "next":
            result = session.client.request("GET", "/tasks/next", channel=args.channel)
            tasks = _records(result.get("tasks"))
            output.show(result, "\n".join(f"{_text(task, 'id')} {_line(_text(task, 'title'))}" for task in tasks)
                        or "nothing ready")
        case "assign":
            event = cli_claim.assign(session, args)
            output.show(event, cli_claim.assign_line(event))
        case "move":
            event = cli_tasks.move(session, args)
            output.show(event, _event(event))
        case "park" | "promote":
            state = "backlog" if args.action == "park" else "ready"
            event = session.client.request("POST", f"/tasks/{args.task}/state", state=state, cause=args.cause)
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
            facts = cli_owner.open_board(paths, selected) or {}
            output.show({"opened": True, **facts}, cli_owner.format_opened(facts, paths))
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
    if (owner_reply := cli_owner.run(args, paths, selected)) is not None:
        output.show(*owner_reply)
        return 0
    if command == "wake" and args.action in {"channel", "channel-setup"}:
        if flag is None or selected is None:
            raise cli_identity.ExplicitIdentity()
        if args.action == "channel-setup":
            from . import wake_claude

            result, text = wake_claude.setup(selected)
            output.show(result, text)
            return 0
    if command in {"up", "down", "serve", "join"}:
        return _startup_command(args, paths, selected, output)
    if command == "task" and args.action == "reclaim" and selected is None:
        raise cli_identity.ExplicitIdentity(reason="reclaim_requires_selector")
    if command == "task" and args.action == "claim":
        args.explicit_selector = selected is not None  # Recovery of a stale claim never acts implicitly.
    selected = cli_identity.resolve_acting(os.environ, paths, selected, board=getattr(args, "board" if command == "doc" else "channel", None))
    if selected is None:
        raise NoSession()
    if command == "task" and args.action in {"create", "assign"}:
        if args.builder is not None:
            args.builder = canonical_name(args.builder)
        if args.reviewer is not None and "," not in args.reviewer:  # A pool is split by cli_claim.
            args.reviewer = canonical_name(args.reviewer)
    proof = paths.read_session(selected)
    output.actor = proof.name
    output.hide(proof.secret)
    if command == "wake" and args.action == "channel":
        from . import wake_claude

        output.hide(args.binding)
        wake_claude.serve(paths.socket, proof, selected, args.binding)
        return 0
    client = Client(paths.socket, proof)
    session = _Session(client, paths)
    if command in cli_wait.COMMANDS and not getattr(args, "for_me", False):
        return cli_wait.dispatch(args, session, output)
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
        case "attachment":
            filename, content = client.get_attachment(args.id)
            path = str(cli_attachments.extract_file(args.out, filename, content))
            output.show({"path": path}, path)
        case "tasks":
            result = client.request("GET", "/tasks", channel=args.channel, all="1" if args.all else None,
                                    unrouted="1" if args.unrouted else None, before=args.before)
            output.show(result, "\n".join(_task_line(task) for task in _records(result.get("tasks"))) or "no tasks")
        case "task":
            return _task(args, session, output)
        case "takeover":
            claim = cli_worktrees.acquire(args, session)
            recorded = session.save(claim)
            output.show(claim, _claim_line(claim))
            if not recorded:
                cli_claim.warn_unrecorded(output, args.task)
        case "claim" | "renew":
            claim = session.check_claim(args.task) if command == "claim" else session.task_request(
                "POST", args.task, "renew", claim_id=session.require_claim_id(args.task),
            )
            output.show(claim, _claim_line(claim))
        case "run":
            return cli_run.run(session, args.task, args.argv, output, max_seconds=args.max_seconds)
        case "wait":
            filters = {k: v for k, v in (("type", args.type), ("task", args.task)) if v is not None}
            return _show_wait(client.request("GET", "/wait", timeout=args.timeout, **filters), output)
        case "wake":
            result, text, exit_status = cli_pickup.wake(args, client, output.hide)
            output.show(result, text)
            return exit_status
        case "post" | "review" | "decision" | "ask" | "answer":
            event = _action(args, session)
            output.show(event, cli_review.line(event) or _event(event) + _undelivered(event))
    return 0


def _undelivered(reply: dict[str, object]) -> str:
    """List the post's mentions that reached nobody, one line each."""
    unmatched = reply.get("unmatched_mentions", [])
    if not isinstance(unmatched, list):
        raise InvalidResponse()
    return "".join(f"\nnot delivered: @{_line(name)}" for name in unmatched) + post_notice.line(reply)


def _action(args: argparse.Namespace, session: _Session) -> dict[str, object]:
    if args.command == "post":
        return session.task_request("POST", args.task, "post", text=args.text, cause=args.cause,
                                    claim_id=session.claim_id(args.task), attach=args.attach)
    if args.command == "ask":
        return session.task_request("POST", args.task, "ask", target=args.target, text=args.text, cause=args.cause,
                                    attach=args.attach)
    if args.command == "answer":
        path = f"/questions/{quote(args.id, safe='')}/answer"
        if args.attach:
            return session.attachment_request(path, args.attach, text=args.text, cause=args.cause)
        return session.client.request("POST", path, text=args.text, cause=args.cause)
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


def _serve_mcp(paths: Paths, *, host: str | None = None) -> int:
    from .mcp_context import StdioClient, ToolContext
    from .mcp_stdio import serve_opencode, serve_stdio

    if host == "opencode":
        return serve_opencode(paths)
    cwd = str(Path.cwd())
    trusted_codex = host == "codex"
    kind = "codex" if trusted_codex else detect_window(os.environ).kind
    adapter = StdioClient(paths)

    def open_context() -> ToolContext:
        try:
            repo = Repository.inspect(cwd)
        except NotGitRoot:
            repo = None
        return ToolContext(adapter, cwd, repo.root if repo else "", repo.git_dir if repo else "", kind,
                           connection_id=adapter.connection_id, trusted_codex_transport=trusted_codex)

    serve_stdio(sys.stdin.buffer, sys.stdout.buffer, open_connection=open_context, close_connection=lambda _: adapter.close())
    return 0


def _permission_hook(args: argparse.Namespace) -> int:
    """Report a Claude permission prompt; a host hook never fails, prints or reads its input."""
    from . import wake_claude

    with suppress(BoardError, OSError, UnicodeError):
        wake_claude.report_permission(Paths(), args.selector, os.environ.get("BOARD_AS"), args.binding, clear=args.clear)
    return 0


def _say_next(args: argparse.Namespace, error: BoardError | None) -> None:
    if args.command == "init" and not args.json:
        from .install_next import after_error

        print(f"Next: {after_error(error, args)}", flush=True)


def main() -> int:
    """Run the installed board command and return its process exit status."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    parser = _parser()
    args = parser.parse_args()
    _validate(parser, args)
    if args.command == "wake" and args.action == "permission":
        return _permission_hook(args)
    output = _Output(args.json)
    try:
        if args.command == "mcp":
            if args.host is not None:
                return _serve_mcp(Paths(), host=args.host)
            return _serve_mcp(Paths())
        # Init names the build in words of its own, so that its last line is the only step.
        with nullcontext() if args.command == "init" else check_server_build():
            return cast(int, getattr(args, "execute_local", _execute)(args, Paths(), output))
    except KeyboardInterrupt:
        return 130
    except BoardError as error:
        hint = cli_pickup.error_hint(args, error) or cli_worktrees.error_hint(error)
        output.error(error, hint=hint, args=args)
        _say_next(args, error)
        if isinstance(error, IdentityConflict):
            return 2
    except (OSError, UnicodeError):
        output.error(LocalFiles())
        _say_next(args, None)
    except sqlite3.Error:
        output.error(StorageError())
    return 3


if __name__ == "__main__":
    sys.exit(main())
