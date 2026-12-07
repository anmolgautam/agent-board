"""Argument parsing for the board command."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import math
import re
import sys
from typing import Any, NoReturn, cast

from .install import execute_cli


class _Parser(argparse.ArgumentParser):
    command_tail = False

    def parse_known_args(self, args: Iterable[str] | None = None, namespace: Any = None) -> tuple[Any, list[str]]:
        if self.command_tail and args is not None:
            args = list(args)
            if "--" not in args:
                return super().parse_known_args(args, namespace)
            # argparse otherwise consumes literal "--" arguments belonging to the child.
            split = args.index("--")
            parsed, unknown = super().parse_known_args(args[:split], namespace)
            parsed.argv = list(args[split + 1:])
            return parsed, unknown
        return super().parse_known_args(args, namespace)

    def error(self, message: str) -> NoReturn:
        # argparse may include arbitrary argument values in its diagnostics.
        self.print_usage(sys.stderr)
        self.exit(2, "Use board --help for command syntax.\n")


def _command(
    group: argparse._SubParsersAction[_Parser], name: str, help_text: str,
) -> _Parser:
    result = group.add_parser(name, help=help_text)
    result.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="emit JSON output")
    return result


def _group(
    commands: argparse._SubParsersAction[_Parser], name: str, help_text: str,
) -> argparse._SubParsersAction[_Parser]:
    return _command(commands, name, help_text).add_subparsers(required=True, dest="action")


def _task_commands(commands: argparse._SubParsersAction[_Parser]) -> None:
    handoff = _command(commands, "handoff", "show the current task handoff")
    handoff.add_argument("task")
    read = _command(commands, "read", "read the task thread")
    read.add_argument("task")
    read.add_argument("--all", action="store_true")

    show = _command(commands, "show", "show one event in full")
    show.add_argument("event")

    tasks = _command(commands, "tasks", "list recent tasks on your channels")
    tasks.add_argument("--channel")
    tasks.add_argument("--unrouted", action="store_true")
    tasks.add_argument("--before")
    tasks.add_argument("--all", action="store_true", help="include completed tasks")

    task = _group(commands, "task", "create, assign, discover, claim or complete tasks")
    claim = _command(task, "claim", "claim an assigned task")
    target = claim.add_mutually_exclusive_group(required=True)
    target.add_argument("task", nargs="?")
    target.add_argument("--ready", metavar="CHANNEL")
    checkout = claim.add_mutually_exclusive_group(required=True)
    checkout.add_argument("--worktree")
    checkout.add_argument("--new-worktree", action="store_true")
    claim.add_argument("--cause")
    create = _command(task, "create", "create a ready task")
    create.add_argument("channel")
    create.add_argument("--brief", required=True)
    create.add_argument("--builder")
    create.add_argument("--team")
    create.add_argument("--group")
    create.add_argument("--reviewer")
    create.add_argument("--owned-file", action="append", default=[])
    upcoming = _command(task, "next", "list claimable tasks")
    upcoming.add_argument("--channel")
    assign = _command(task, "assign", "set the task's builder or reviewer")
    assign.add_argument("task")
    assign.add_argument("--builder")
    assign.add_argument("--team")
    assign.add_argument("--claim")
    assign.add_argument("--reviewer")
    assign.add_argument("--reviewer-pool", metavar="A,B,...",
                        help="any eligible member may give the verdict; the first is the assigned reviewer")
    move = _command(task, "move", "move a ready or stale task to another team as channel lead")
    move.add_argument("task")
    move.add_argument("--team", required=True, help="existing destination team")
    move.add_argument("--builder", help="reserve the task for this eligible destination builder")
    move.add_argument("--reviewer", help="replace the current reviewer")
    move.add_argument("--cause", required=True, help="event on this task that prompted the move")
    cancel = _command(task, "cancel", "close an unfinished task with a reason")
    cancel.add_argument("task")
    cancel.add_argument("--reason", required=True)
    cancel.add_argument("--cause")
    own = _command(task, "own", "add one free file to your task's owned paths")
    own.add_argument("task")
    own.add_argument("path")
    own.add_argument("--cause", required=True)
    grant = _command(task, "grant", "grant one free file to a task as channel lead")
    grant.add_argument("task")
    grant.add_argument("path")
    grant.add_argument("--cause", required=True)
    reclaim = _command(task, "reclaim", "recover your stale claim in the same checkout")
    reclaim.add_argument("task")
    reclaim.add_argument("--cause")
    done = _command(task, "done", "record the merge of the current passing review")
    done.add_argument("task")
    done.add_argument("--merged", required=True)
    done.add_argument("--cause", required=True)

    pr = _command(task, "pr", "record the GitHub pull request for the passing review")
    pr.add_argument("task")
    pr.add_argument("--url", required=True)
    pr.add_argument("--head", required=True)

    merged = _command(task, "merged", "verify the reviewed commit is an ancestor and close the task")
    merged.add_argument("task")
    merged.add_argument("--merge-sha", required=True)


def _role_commands(commands: argparse._SubParsersAction[_Parser]) -> None:
    for role in ("lead", "coordinator", "team"):
        roles = _group(commands, role, "manage channel or team roles")
        take = _command(roles, "take", "take or replace the role holder")
        take.add_argument("channel")
        take.add_argument("--replace", action="store_true")
        take.add_argument("--expect", metavar="HOLDER:GENERATION")
        if role == "team":
            take.add_argument("team")
            new_team = _command(roles, "create", "create a named team")
            new_team.add_argument("channel")
            new_team.add_argument("team")


def _discussion_commands(commands: argparse._SubParsersAction[_Parser]) -> None:
    post = _command(commands, "post", "post in a task thread")
    post.add_argument("task")
    post.add_argument("text")
    post.add_argument("--cause")

    review = _group(commands, "review", "request review or give a verdict")
    request = _command(review, "request", "request review at a commit")
    request.add_argument("task")
    request.add_argument("--commit", required=True)
    request.add_argument("--cause")
    verdict = _command(review, "verdict", "record a result at the current review request")
    verdict.add_argument("task")
    verdict.add_argument("--commit", required=True)
    verdict.add_argument("--cause", required=True)
    verdict.add_argument("result", choices=("pass", "findings"))
    verdict.add_argument("text")
    accept = _command(review, "accept", "as lead, accept a delta a pool member reviewed in a post")
    accept.add_argument("task")
    accept.add_argument("--commit", required=True, help="the current review request's commit")
    accept.add_argument("--reason", required=True)

    decision = _group(commands, "decision", "request an owner decision")
    ask = _command(decision, "ask", "ask the owner to choose an option")
    ask.add_argument("task")
    ask.add_argument("question")
    ask.add_argument("--rec", required=True)
    ask.add_argument("--option", action="append", required=True)
    ask.add_argument("--cause", required=True)
    relay = _command(decision, "answer", "relay the owner's answer in your chat")
    relay.add_argument("id")
    relay.add_argument("--relayed", required=True)

    question = _command(commands, "ask", "ask an agent a question on a task")
    question.add_argument("task")
    question.add_argument("target")
    question.add_argument("text")
    question.add_argument("--cause")
    answer = _command(commands, "answer", "answer an open agent question")
    answer.add_argument("id")
    answer.add_argument("text")
    answer.add_argument("--cause")


def _pickup_commands(commands: argparse._SubParsersAction[_Parser]) -> None:
    pickup = _command(commands, "pickup", "pick up an exact request")
    pickup.add_argument("event")
    pickup.add_argument("--commit")

    wake = _group(commands, "wake", "manage wake and parent routing")
    enable = _command(wake, "enable", "request approval for this Codex window")
    enable.add_argument("--codex-thread", required=True, metavar="UUID")
    _command(wake, "approve", "approve a Codex wake binding").add_argument("name")
    _command(wake, "confirm", "confirm this window's wake handshake").add_argument("nonce")
    _command(wake, "disable", "turn off wake").add_argument("name", nargs="?")
    _command(wake, "show", "show wake state").add_argument("name", nargs="?")
    route = _command(wake, "parent-route", "set future parent copies")
    route.add_argument("route", choices=("on", "off"))
    route.add_argument("name", nargs="?")


def parser() -> argparse.ArgumentParser:
    """Construct the board command parser."""
    parser = _Parser(prog="board", description="Work with the local Agent Board.")
    parser.add_argument("--json", action="store_true", help="emit JSON output")
    parser.add_argument("--as", dest="selector", metavar="NAME@HANDLE")
    commands = parser.add_subparsers(required=True, dest="command")
    _doc_commands(commands)

    init = _command(commands, "init", "set up a Git repository and install the agent-board skill")
    init.add_argument("--dry-run", action="store_true", help="preview without writing files or skills")
    init.add_argument("--force", action="store_true", help="replace existing agent-board skill symlinks pointing elsewhere")
    init.add_argument("--no-ci", action="store_true", help="omit the GitHub Actions gate workflow")
    init.add_argument("--dev", action="store_true", help="allow skill links to an editable checkout")
    init.set_defaults(execute_local=execute_cli)
    upgrade = _command(commands, "upgrade", "refresh the agent-board skill and check the server build")
    upgrade.add_argument("--dev", action="store_true", help="allow skill links to an editable checkout")
    upgrade.set_defaults(execute_local=execute_cli)

    up = _command(commands, "up", "start or confirm the board service (owner), or bind a channel (legacy)")
    up.add_argument("name", nargs="?")
    from .agent_kinds import CHOICES
    up.add_argument("--kind", choices=CHOICES, help="grok and cursor select Grok Build")
    up.add_argument("--tool", help="display name for kind other")
    up.add_argument("--channel")
    up.add_argument("--branch")
    owner_open = _command(commands, "open", "open the owner page in your browser")
    owner_open.add_argument("--rotate", action="store_true", help="revoke previous owner browser sessions")
    repo = _group(commands, "repo", "bind your channel to a repository")
    attach = _command(repo, "attach", "bind your channel to this repository as its lead")
    attach.add_argument("--branch", help="working branch; required the first time, kept on a re-attach")
    attach.add_argument("--channel")
    _command(commands, "down", "stop the board as a channel lead")
    serve = _command(commands, "serve", "initialize and serve the board")
    serve.add_argument("--port", type=int, default=7400)
    join = _command(commands, "join", "join the board or resume a window")
    join.add_argument("name", nargs="?")
    join.add_argument("--kind", choices=CHOICES,
                      help="required unless an ordinary join detects the host kind. grok and cursor select Grok Build")
    join.add_argument("--tool", help="display name for kind other")
    join.add_argument("--board", "--channel", dest="channel", action="append")
    join.add_argument("--team")
    for command_parser in (join, up):
        command_parser.add_argument("--role", help="role in a new agent name")
        command_parser.add_argument("--focus", help="optional 2–20 letters in a new agent name")
    mode = join.add_mutually_exclusive_group()
    mode.add_argument("--resume", metavar="HANDLE")
    mode.add_argument("--helper", action="store_true")
    _command(commands, "whoami", "show window identity and saved claims")
    who = _command(commands, "who", "show who is present and what each member holds")
    who.add_argument("--channel")
    who.add_argument("--before", metavar="NAME")
    who.add_argument("--all", action="store_true", help="include archived (long idle) helpers")

    slots = _group(commands, "slot", "take turns running shared jobs")
    take = _command(slots, "take", "wait in order for a named job slot")
    run_slot = _command(slots, "run", "hold a renewable slot while running a command")
    for acquiring in (take, run_slot):
        acquiring.add_argument("name")
        acquiring.add_argument("--ttl", type=int, help="lease in seconds (default 600, maximum 14400)")
        acquiring.add_argument("--wait", type=int, help="queue timeout in seconds (default 600, maximum 3600); 0 tries once")
    run_slot.command_tail = True
    run_slot.set_defaults(argv=[])
    run_slot.usage = "%(prog)s [--ttl SECONDS] [--wait SECONDS] NAME -- COMMAND [ARG ...]"
    release = _command(slots, "release", "release a named slot")
    release.add_argument("name")
    release.add_argument("--force", action="store_true", help="release another agent's slot from the host terminal")
    slot_who = _command(slots, "who", "list visible slot holders and waiters")
    slot_who.add_argument("--limit", type=int, help="page size (default and maximum 50)")
    slot_who.add_argument("--after", type=int, help="continue after this ticket")

    _task_commands(commands)
    _role_commands(commands)

    claims = _group(commands, "claim", "check a saved claim")
    _command(claims, "check", "verify this session can resume").add_argument("task")
    _command(commands, "renew", "renew the current claim").add_argument("task")
    run = _command(commands, "run", "run a command while renewing the claim")
    run.add_argument("--max-seconds", type=float, default=3600.0,
                     help="runtime limit in seconds (default 3600, maximum 14400), before TASK")
    run.add_argument("task")
    run.add_argument("argv", nargs=argparse.REMAINDER, metavar="-- COMMAND")

    _discussion_commands(commands)
    _pickup_commands(commands)

    wait = _command(commands, "wait", "wait for actions and acknowledge returned informational entries")
    modes = wait.add_mutually_exclusive_group()
    modes.add_argument("--for-me", action="store_true", help="return raw unacknowledged deliveries")
    modes.add_argument("--needs-me", action="store_true", help="return only pending actions")
    modes.add_argument("--follow", action="store_true", help=(
        "stream new inbox deliveries until interrupted (JSON lines with --json). "
        "Run board ack e-N yourself after handling a delivery. Events outside your inbox and duties "
        "without a delivery are omitted. Use board wait --needs-me for pending actions and "
        "board wait --for-me for routed helper labels. Follow omits action/info labels."
    ))
    wait.add_argument("--after", type=int, metavar="CURSOR", help="resume --follow after this delivery cursor (0 replays history)")
    wait.add_argument("--page-size", type=int, metavar="N", help="deliver up to N events per --follow request (1–50, default 16)")
    wait.add_argument("--retry-delay", type=float, metavar="SECONDS", help="pause between --follow reconnects (0.1–30, default 1)")
    wait.add_argument("--timeout", default="30s")
    wait.add_argument("--task", metavar="TASK", help="only return inbox entries from this task")
    wait.add_argument("--type", metavar="EVENT_TYPES", help="comma-separated public event types")
    listen = _command(commands, "listen", "wait for inbox entries across consecutive short waits")
    listen.add_argument("--timeout", default="10m", help="overall duration in seconds or minutes (max 60m)")
    ack = _command(commands, "ack", "acknowledge inbox entries")
    ack.add_argument("ids", nargs="*", metavar="ID")
    ack.add_argument("--all", action="store_true", help="acknowledge matching entries through the current newest delivery")
    ack.add_argument("--type", metavar="EVENT_TYPES", help="filter --all by comma-separated public event types")
    ack.add_argument("--task", metavar="TASK", help="filter --all by task id")

    takeover = _command(commands, "takeover", "take over a stale task")
    takeover.add_argument("task")
    checkout = takeover.add_mutually_exclusive_group(required=True)
    checkout.add_argument("--worktree")
    checkout.add_argument("--new-worktree", action="store_true")
    takeover.add_argument("--cause")
    takeover.add_argument("--from", dest="from_claim")
    takeover.add_argument("--base")

    return parser


def validate(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Check and normalize parsed command arguments."""
    if args.command == "doc" and args.action in {"create", "update"} and ((args.repo_file is None) != (args.commit is None)):
        parser.error("--repo-file and --commit required together")
    if args.command == "run" or (args.command == "slot" and args.action == "run"):
        if args.command == "run" and not 0 < args.max_seconds <= 14400:
            parser.error("invalid runtime limit")
        argv = cast(list[str], args.argv)
        if args.command == "run" and argv and argv[0] == "--":
            argv = argv[1:]
        if not argv:
            parser.error("missing command")
        args.argv = argv
    if args.command == "join" and (args.helper or args.resume is not None) and args.kind is None:
        parser.error("helper creation and resume require --kind")
    if args.command == "serve" and not 0 <= args.port <= 65535:
        parser.error("invalid port")
    if args.command == "task" and args.action == "claim" and args.ready is not None and args.cause is not None:
        parser.error("a caused claim must name its task")
    if args.command == "task" and args.action == "assign" and args.reviewer_pool is not None and any(
        value is not None for value in (args.builder, args.reviewer, args.team, args.claim)
    ):
        parser.error("--reviewer-pool is set on its own; assign the builder or team separately")
    if getattr(args, "new_worktree", False) and (not args.task or not args.cause):
        parser.error("--new-worktree needs a named task and a cause")
    if args.command == "ack":
        if args.all == bool(args.ids):
            parser.error("choose --all or one or more event ids")
        if not args.all and (args.type is not None or args.task is not None):
            parser.error("ack filters require --all")
    if args.command == "listen":
        duration = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?|\.[0-9]+)([sm]?)", args.timeout)
        if duration is None:
            parser.error("invalid listen duration")
        seconds = float(duration[1]) * (60 if duration[2] == "m" else 1)
        if seconds > 3600:
            parser.error("listen duration exceeds 60 minutes")
        args.timeout = seconds
    if args.command == "wait":
        if not args.for_me and (args.type is not None or args.task is not None):
            parser.error("--type and --task require --for-me")
        try:
            timeout = float(args.timeout.removesuffix("s"))
        except ValueError:
            parser.error("invalid timeout")
        if not math.isfinite(timeout) or timeout < 0:
            parser.error("invalid timeout")
        args.timeout = min(timeout, 30.0)
        if args.follow:
            from . import cli_wait

            if args.timeout == 0 or (args.after is not None and not 0 <= args.after < 2**63):
                parser.error("invalid follow cursor or poll timeout")
            if args.page_size is not None and not 1 <= args.page_size <= 50:
                parser.error("invalid follow page size")
            if args.retry_delay is not None and not 0.1 <= args.retry_delay <= 30:
                parser.error("invalid reconnect delay")
            args.execute_local = cli_wait.execute
        elif any(value is not None for value in (args.after, args.page_size, args.retry_delay)):
            parser.error("stream options require --follow")


def _doc_commands(commands: argparse._SubParsersAction[_Parser]) -> None:
    docs = _group(commands, "doc", "write and review versioned Markdown documents")
    create = _command(docs, "create", "publish a first draft")
    create.add_argument("--board", required=True)
    create.add_argument("--title", required=True)
    create.add_argument("--space")
    update = _command(docs, "update", "publish a new version")
    for p in (create, update):
        source = p.add_mutually_exclusive_group(required=True)
        source.add_argument("--file")
        source.add_argument("--repo-file")
        p.add_argument("--commit")
        p.add_argument("--reason", required=True)
        p.add_argument("--cause")
    read = _command(docs, "read", "read a document and open comments")
    read.add_argument("--version")
    diff = _command(docs, "diff", "compare two versions")
    diff.add_argument("--from", dest="from_version", required=True)
    diff.add_argument("--to", dest="to_version", required=True)
    versions = _command(docs, "versions", "read version history")
    restore = _command(docs, "restore", "copy an earlier version into a new draft")
    listing = _command(docs, "list", "list accessible documents")
    listing.add_argument("--board")
    listing.add_argument("--status")
    comment = _command(docs, "comment", "add a comment")
    comment.add_argument("--text", required=True)
    comment.add_argument("--at")
    comment.add_argument("--reply")
    comments = _command(docs, "comments", "page through comments or replies")
    comments.add_argument("--parent")
    comments.add_argument("--after")
    _command(docs, "resolve", "resolve a comment").add_argument("comment_id", metavar="C-N")
    review = _command(docs, "review", "request or record review").add_subparsers(required=True, dest="review")
    request = _command(review, "request", "request a reviewer")
    request.add_argument("--reviewer", required=True)
    verdict = _command(review, "verdict", "record a review")
    for p in (update, read, diff, versions, restore, comment, comments, request, verdict):
        p.add_argument("doc_id", metavar="DOC-N")
    for p in (update, restore):
        p.add_argument("--base", required=True)
    for p in (request, verdict, restore):
        p.add_argument("--version", required=True)
    for p in (listing, versions):
        p.add_argument("--before")
    for p in (listing, versions, comments):
        p.add_argument("--limit")
    verdict.add_argument("result", choices=("pass", "findings"))
    verdict.add_argument("text")
