"""Argument parsing for the board command."""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Sequence
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import math
from pathlib import Path
import re
import sys
from typing import Any, NoReturn, cast

from . import cli_status
from .install import execute_cli
from .install_mcp import CHOICES as MCP_APPS, HOSTS as MCP_HOSTS
from .release import TOOLS, installed_version
from .store_common import MAX_PAGE_SIZE
from .web_startup import DEFAULT_PORT


_HIDDEN = argparse.SUPPRESS

_HELP_SECTIONS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("Every agent:", (
        ("join", "join a board, resume your window, or create a helper"),
        ("whoami", "your identity, saved claims and pending actions"),
        ("who", "who is present and what each member holds"),
        ("status", "is everything working, and what to do next"),
        ("wait", "wait for what needs you (--timeout up to 60m, --follow)"),
        ("listen", "wait in the background, reconnecting (--timeout up to 60m)"),
        ("pending", "read a page of pending work after a wake"),
        ("pickup", "confirm that you picked up a request (e-N)"),
        ("ack", "clear returned items: pickup for requests, ack for notices"),
        ("read", "read a task thread (T) or one event (e-N)"),
        ("handoff", "task state and who acts next"),
        ("post", "post on a task thread"),
        ("ask", "ask an agent or role a question on a task"),
        ("answer", "answer an open question (Q-N)"),
        ("tasks", "list tasks on your channels"),
    )),
    ("Builder:", (
        ("task next", "show the oldest ready task you can claim"),
        ("task claim", "claim a task, or recover your own stale claim"),
        ("claim check", "check your claim and renew it"),
        ("task own", "add a free file to your task"),
        ("run", "run a long command while renewing your claim"),
        ("review request", "ask for review at a commit"),
        ("slot run", "run a heavy job in a shared slot"),
        ("slot who", "list slot holders and waiters"),
    )),
    ("Reviewer:", (
        ("review verdict", "record pass or findings for the current request"),
    )),
    ("Team coordinator (the lead too):", (
        ("lead take", "take the channel's lead slot"),
        ("team take", "take a team's coordinator slot"),
        ("task create", "create a Ready or Backlog task"),
        ("task assign", "route a task; stale and --team forms are lead only"),
        ("task cancel", "close an unfinished task with a reason"),
        ("decision ask", "ask the owner to choose (--rec, --option, --cause)"),
        ("decision answer", "record the owner's words for D-N (--relayed)"),
    )),
    ("Lead:", (
        ("team create", "create a team"),
        ("task park", "move an unclaimed Ready task to Backlog"),
        ("task promote", "move a Backlog task to Ready"),
        ("task grant", "give a task one more file"),
        ("review accept", "accept a delta a pool member reviewed"),
        ("review withdraw", "take an open review back (--cause, --reason, --park)"),
        ("task pr", "record the pull request for the passing review"),
        ("task merged", "close after a verified merge (--merge-sha)"),
        ("task done", "close with the passing review or owner answer (--merged, --cause)"),
        ("wake approve", "approve a window's wake request"),
    )),
    ("Helper:", (
        ("wake parent-route", "copies of a helper's requests to its parent"),
    )),
)

_HELP_TRAILER = """Codex window (owner opt-in):
  wake enable | confirm | show | disable

Claude Code terminal (owner opt-in):
  wake channel-setup | enable | confirm | show | disable

OpenCode chat on macOS (owner opt-in, enable with --opencode):
  wake enable | confirm | show | disable

Owner only (agents never run these):
  init  uninstall  upgrade  up  down  open  serve  repo attach  slot release --force
  attachments prune  wake resume  wake move  wake approve (without --as)
  status (without --as, for every project)

Files:
  attachment get

Documents (not in the agent skill):
  doc create | update | read | diff | versions | restore | list |
      comment | comments | resolve | review request | review verdict

Run board --version for the installed package version.
Run board COMMAND --help for flags.
"""

_WAIT_LIMIT = 3600.0
_WAIT_POLL = 30.0
_DURATION = re.compile(r"([0-9]+(?:\.[0-9]+)?|\.[0-9]+)([sm]?)")


def _grouped_help() -> str:
    lines = [
        "usage: board [--json] [--as NAME@HANDLE] COMMAND ...",
        "",
        "Work with the local Agent Board.",
        "",
    ]
    for title, rows in _HELP_SECTIONS:
        lines.append(title)
        width = max(len(name) for name, _ in rows) + 2
        lines.extend(f"  {name:<{width}}{text}" for name, text in rows)
        lines.append("")
    return "\n".join(lines) + "\n" + _HELP_TRAILER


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

    def limit_error(self, message: str) -> NoReturn:
        """Exit with a fixed text that names a limit; never echo argument values."""
        self.print_usage(sys.stderr)
        self.exit(2, f"{message}\n")


class _RootParser(_Parser):
    @property
    def version(self) -> str:
        """Look the running version up only for the version action."""
        return installed_version() or "unknown"

    def format_help(self) -> str:
        return _grouped_help()


def _command(
    group: argparse._SubParsersAction[_Parser], name: str, help_text: str,
) -> _Parser:
    # Without a help entry argparse leaves the command out of its listing; it still parses.
    result = group.add_parser(name) if help_text is argparse.SUPPRESS else group.add_parser(name, help=help_text)
    result.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="emit JSON output")
    return result


def _group(
    commands: argparse._SubParsersAction[_Parser], name: str, help_text: str,
) -> argparse._SubParsersAction[_Parser]:
    return _command(commands, name, help_text).add_subparsers(required=True, dest="action", metavar="ACTION")


def _task_commands(commands: argparse._SubParsersAction[_Parser]) -> None:
    handoff = _command(commands, "handoff", "show the current task handoff")
    handoff.add_argument("task")
    read = _command(commands, "read", "read the task thread")
    read.add_argument("task")
    read.add_argument("--all", action="store_true")

    show = _command(commands, "show", _HIDDEN)
    show.add_argument("event")

    tasks = _command(commands, "tasks", "list recent tasks on your channels")
    tasks.add_argument("--channel")
    tasks.add_argument("--unrouted", action="store_true")
    tasks.add_argument("--before")
    tasks.add_argument("--all", action="store_true", help="include completed tasks")

    task = _group(commands, "task", "create, assign, discover, claim or complete tasks")
    claim = _command(task, "claim", "claim, check, or recover your own stale claim")
    claim.add_argument("task")
    checkout = claim.add_mutually_exclusive_group()
    checkout.add_argument("--worktree", help="a fresh claim in this checkout")
    checkout.add_argument("--new-worktree", action="store_true", help="a fresh claim in a generated checkout")
    claim.add_argument("--cause")
    create = _command(task, "create", "create a Ready or Backlog task")
    create.add_argument("channel")
    create.add_argument("--brief", required=True)
    create.add_argument("--backlog", action="store_true", help="create a parked task without waking a builder")
    create.add_argument("--builder")
    create.add_argument("--team")
    create.add_argument("--group")
    create.add_argument("--reviewer")
    create.add_argument("--owned-file", action="append", default=[])
    upcoming = _command(task, "next", "show the oldest ready task you can claim")
    upcoming.add_argument("--channel")
    assign = _command(task, "assign", "route a task by its state (builder, team or reviewer)")
    assign.add_argument("task")
    assign.add_argument("--builder")
    assign.add_argument("--team", help="move to this team (needs --cause)")
    assign.add_argument("--reviewer", metavar="NAME or A,B,...",
                        help="a comma list sets a pool: any eligible member may give the verdict; the first is assigned")
    assign.add_argument("--restart", action="store_true", help="stale task: the same builder starts a new checkout")
    assign.add_argument("--release-coordinator", action="store_true",
                        help="let a builder from another team leave the coordinator seat it holds there")
    assign.add_argument("--cause", help="event on this task that prompted a stale or team change")
    move = _command(task, "move", _HIDDEN)
    move.add_argument("task")
    move.add_argument("--team", required=True, help="existing destination team")
    move.add_argument("--builder", help="reserve the task for this eligible destination builder")
    move.add_argument("--reviewer", help="replace the current reviewer")
    move.add_argument("--cause", required=True, help="event on this task that prompted the move")
    park = _command(task, "park", "move an unclaimed Ready task to Backlog")
    park.add_argument("task")
    park.add_argument("--cause", required=True)
    promote = _command(task, "promote", "move a Backlog task to Ready")
    promote.add_argument("task")
    promote.add_argument("--cause", required=True)
    cancel = _command(task, "cancel", "close an unfinished task with a reason")
    cancel.add_argument("task")
    cancel.add_argument("--reason", required=True)
    cancel.add_argument("--cause")
    own = _command(task, "own", "add one free file to your task's owned paths")
    own.add_argument("task")
    own.add_argument("path")
    own.add_argument("--cause", required=True)
    grant = _command(task, "grant", "give a task one more file")
    grant.add_argument("task")
    grant.add_argument("path")
    grant.add_argument("--cause", required=True)
    reclaim = _command(task, "reclaim", _HIDDEN)
    reclaim.add_argument("task")
    reclaim.add_argument("--cause")
    done = _command(task, "done", "close with the passing review or owner answer")
    done.add_argument("task")
    done.add_argument("--merged", required=True)
    done.add_argument("--cause", required=True)

    pr = _command(task, "pr", "record the GitHub pull request for the passing review")
    pr.add_argument("task")
    pr.add_argument("--url", required=True)
    pr.add_argument("--head", required=True)

    merged = _command(task, "merged", "close after a verified merge")
    merged.add_argument("task")
    merged.add_argument("--merge-sha", required=True)


def _role_commands(commands: argparse._SubParsersAction[_Parser]) -> None:
    for role in ("lead", "coordinator", "team"):
        roles = _group(commands, role, _HIDDEN if role == "coordinator" else "manage team roles")
        take = _command(roles, "take", _HIDDEN if role == "coordinator" else "take the role")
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
    withdraw = _command(review, "withdraw", "take back your open review request, or any as lead")
    withdraw.add_argument("task")
    withdraw.add_argument("--cause", required=True, help="the review request to take back; board handoff T shows the open one")
    withdraw.add_argument("--reason", required=True)
    withdraw.add_argument("--park", action="store_true", help="as lead, also end the claim and move the task to Backlog")

    decision = _group(commands, "decision", "ask the owner and record the answer")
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

    for discussion in (post, question, answer, verdict):
        discussion.add_argument("--attach", action="append", type=Path, metavar="PATH",
                                help="attach a local file (repeatable)")


def _prune_cursor(text: str) -> list[int]:
    from .store_attachments import MAX_FILES

    match = re.fullmatch(r"([0-9]{1,19}):([0-9])", text)
    if match is None or int(match[1]) >= 2**63 or int(match[2]) > MAX_FILES:
        raise argparse.ArgumentTypeError("expected an event number and ordinal")
    return [int(match[1]), int(match[2])]


def _attachment_commands(commands: argparse._SubParsersAction[_Parser]) -> None:
    attachment = _group(commands, "attachment", "retrieve a private copy of a file")
    get = _command(attachment, "get", "save a private copy of an attachment")
    get.add_argument("id", metavar="ATTACHMENT")
    get.add_argument("--out", type=Path, metavar="DIR", help="save to this existing directory")

    attachments = _group(commands, "attachments", "manage stored files from the owner terminal")
    prune = _command(attachments, "prune", "preview or confirm removal of aged attachments from a completed task")
    prune.add_argument("task")
    prune.add_argument("--cursor", type=_prune_cursor, metavar="EVENT_NUMBER:ORDINAL", help="continue from the previous prune window")
    prune.add_argument("--confirm", metavar="PLAN", help="confirm a previously previewed plan")


def _pickup_commands(commands: argparse._SubParsersAction[_Parser]) -> None:
    pickup = _command(commands, "pickup", "confirm that you picked up a request")
    pickup.add_argument("event")
    pickup.add_argument("--commit")

    wake = _group(commands, "wake", "manage wake and parent routing")
    enable = _command(wake, "enable", "request approval for this window")
    method = enable.add_mutually_exclusive_group(required=True)
    method.add_argument("--codex-thread", metavar="UUID")
    method.add_argument("--claude-channel", metavar="UUID")
    method.add_argument("--opencode", action="store_true", help="wake the OpenCode chat that runs this command")
    _command(wake, "channel-setup", "print the Claude terminal launch and MCP config")
    _command(wake, "channel", "serve the Claude terminal channel over stdio").add_argument("--binding", required=True, metavar="UUID")
    hook = _command(wake, "permission", _HIDDEN)  # Run only by the printed Claude hooks.
    hook.add_argument("--binding", required=True, metavar="UUID")
    hook.add_argument("--clear", action="store_true")
    _command(wake, "approve", "approve a wake binding; without --as, the owner confirms it in their own terminal").add_argument("name")
    _command(wake, "confirm", "confirm this window's wake handshake").add_argument("nonce")
    _command(wake, "disable", "turn off wake").add_argument("name", nargs="?")
    _command(wake, "show", "show wake state").add_argument("name", nargs="?")
    move = _command(wake, "move", "move an OpenCode agent to another chat (owner only)")
    move.add_argument("name")
    move.add_argument("--to", required=True, metavar="CHAT", help="the new chat's id, as the refused chat printed it")
    resume = _command(wake, "resume", "resume wake delivery for a paused pair on one task (owner only)")
    resume.add_argument("task", metavar="TASK")
    resume.add_argument("first", metavar="NAME")
    resume.add_argument("second", metavar="NAME")
    route = _command(wake, "parent-route", "set future parent copies")
    route.add_argument("route", choices=("on", "off"))
    route.add_argument("name", nargs="?")


def parser() -> argparse.ArgumentParser:
    """Construct the board command parser."""
    parser = _RootParser(prog="board", description="Work with the local Agent Board.")
    parser.add_argument("--version", action="version", help="print the installed package version")
    parser.add_argument("--json", action="store_true", help="emit JSON output")
    parser.add_argument("--as", dest="selector", metavar="NAME@HANDLE")
    commands = parser.add_subparsers(required=True, dest="command", metavar="COMMAND", parser_class=_Parser)
    mcp = _command(commands, "mcp", "serve board tools over stdio")
    mcp.add_argument("--host", choices=MCP_HOSTS, help="name the app that starts this command, so that each chat acts only as its own agents")
    _doc_commands(commands)

    init = _command(commands, "init", "set up a Git repository and install the agent-board skill")
    init.add_argument("--dry-run", action="store_true", help="preview without writing files or skills")
    init.add_argument("--force", action="store_true", help="replace existing agent-board skill symlinks pointing elsewhere")
    init.add_argument("--no-ci", action="store_true", help="omit the GitHub Actions gate workflow")
    init.add_argument("--dev", action="store_true", help="allow skill links to an editable checkout")
    init.add_argument(
        "--link-skills", action="append", choices=TOOLS, metavar="TOOL",
        help=f"link this tool's skill even if it is not detected ({', '.join(TOOLS)}); repeatable",
    )
    init.add_argument(
        "--mcp", action="append", choices=MCP_APPS, metavar="APP",
        help=f"add the agent-board MCP server entry to this app's user config ({', '.join(MCP_APPS)}); repeatable",
    )
    binding = init.add_mutually_exclusive_group()
    binding.add_argument("--channel", metavar="CHANNEL", help="attach this checkout to the channel from the owner terminal")
    binding.add_argument("--no-attach", action="store_true", help="set up local files and skills only")
    init.add_argument("--branch", metavar="BRANCH", help="working branch to bind to the channel")
    init.add_argument("--create-branch", action="store_true", help="create the working branch from the committed checkout")
    init.set_defaults(execute_local=execute_cli)
    uninstall = _command(commands, "uninstall", "remove package skill links and list project files")
    uninstall.add_argument("--dry-run", action="store_true", help="list project files and preview skill link removal")
    uninstall.set_defaults(execute_local=execute_cli)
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
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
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
    mode.add_argument("--resume", metavar="HANDLE", nargs="?", const="",
                      help="resume your window; without HANDLE, recover it from this host window")
    mode.add_argument("--helper", action="store_true")
    _command(commands, "whoami", "show window identity and saved claims")
    who = _command(commands, "who", "show who is present and what each member holds")
    who.add_argument("--channel")
    who.add_argument("--before", metavar="NAME")
    who.add_argument("--all", action="store_true", help="include archived (long idle) helpers")

    status = _command(commands, "status", "say whether everything works, and the next step for what does not")
    status.set_defaults(execute_local=cli_status.execute)

    slots = _group(commands, "slot", "take turns running shared jobs")
    take = _command(slots, "take", _HIDDEN)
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

    claims = _group(commands, "claim", "check your claim")
    _command(claims, "check", "verify this session can resume").add_argument("task")
    _command(commands, "renew", _HIDDEN).add_argument("task")
    run = _command(commands, "run", "run a command while renewing the claim")
    run.add_argument("--max-seconds", type=float, default=3600.0,
                     help="runtime limit in seconds (default 3600, maximum 14400), before TASK")
    run.add_argument("task")
    run.add_argument("argv", nargs=argparse.REMAINDER, metavar="-- COMMAND")

    _discussion_commands(commands)
    _attachment_commands(commands)
    _pickup_commands(commands)

    pending = _command(commands, "pending", "read a page of pending work without starting a listener")
    pending.add_argument("--after", metavar="EVENT", help="continue at the previous page's next_after event")
    pending.add_argument("--limit", type=int, default=MAX_PAGE_SIZE, metavar="N",
                         help=f"page size from 1 to {MAX_PAGE_SIZE} (default {MAX_PAGE_SIZE})")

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
    wait.add_argument("--timeout", default="30s", metavar="D",
                      help="seconds or minutes, 0 to 60m (default 30s; 0 checks once), for example 45s or 10m")
    wait.add_argument("--task", metavar="TASK", help="only return inbox entries from this task")
    wait.add_argument("--type", metavar="EVENT_TYPES", help="comma-separated public event types")
    listen = _command(commands, "listen", "wait in the background, reconnecting")
    listen.add_argument("--directed", action="store_true", help=(
        "return only duties, direct questions, replies, mentions and helper escalations; "
        "skipped mail stays unread (use board read T or board wait --for-me)"
    ))
    listen.add_argument("--timeout", default="10m", help="overall duration in seconds or minutes (max 60m)")
    ack = _command(commands, "ack", "acknowledge inbox entries")
    ack.add_argument("ids", nargs="*", metavar="ID")
    ack.add_argument("--all", action="store_true", help="acknowledge matching entries through the current newest delivery")
    ack.add_argument("--type", metavar="EVENT_TYPES", help="filter --all by comma-separated public event types")
    ack.add_argument("--task", metavar="TASK", help="filter --all by task id")

    takeover = _command(commands, "takeover", _HIDDEN)
    takeover.add_argument("task")
    checkout = takeover.add_mutually_exclusive_group(required=True)
    checkout.add_argument("--worktree")
    checkout.add_argument("--new-worktree", action="store_true")
    takeover.add_argument("--cause")
    takeover.add_argument("--from", dest="from_claim")
    takeover.add_argument("--base")

    return parser


def _wait_duration(parser: argparse.ArgumentParser, text: str) -> float:
    """Parse a wait duration (seconds or minutes, 0 to 60m); refuse with the limit named, never clamp."""
    match = _DURATION.fullmatch(text)
    if match is None:
        cast(_Parser, parser).limit_error(
            "--timeout takes seconds or minutes from 0 to 60m, for example 45s or 10m (0 checks once).")
    seconds = float(match[1]) * (60 if match[2] == "m" else 1)
    if not math.isfinite(seconds) or seconds > _WAIT_LIMIT:
        cast(_Parser, parser).limit_error("--timeout is at most 60m. Use a value from 0 to 60m, for example 10m.")
    return seconds


def _command_parser(parser: argparse.ArgumentParser, args: argparse.Namespace) -> _Parser:
    """Return the parser of the command that was typed, so a refusal shows its usage."""
    found = parser
    for name in (args.command, getattr(args, "action", None)):
        for action in found._actions:
            if isinstance(action, argparse._SubParsersAction) and name in action.choices:
                found = action.choices[name]
    return cast(_Parser, found)


def serves_tools(words: Sequence[str]) -> bool:
    """Whether ``board`` followed by these words serves the board tools. The parser decides, and what it would print is dropped."""
    command = parser()
    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        try:
            args = command.parse_args(list(words))
            validate(command, args)
        except SystemExit:
            return False
    return bool(args.command == "mcp")


def validate(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Check and normalize parsed command arguments.

    Every message here is fixed text: a refusal never repeats what was typed.
    """
    refuse = _command_parser(parser, args).limit_error
    if args.command == "doc" and args.action in {"create", "update"} and ((args.repo_file is None) != (args.commit is None)):
        refuse("--repo-file and --commit go together.")
    if args.command == "run" or (args.command == "slot" and args.action == "run"):
        if args.command == "run" and not 0 < args.max_seconds <= 14400:
            refuse("--max-seconds takes more than 0 and at most 14400.")
        argv = cast(list[str], args.argv)
        if args.command == "run" and argv and argv[0] == "--":
            argv = argv[1:]
        if not argv:
            refuse("Add the command to run after --.")
        args.argv = argv
    if args.command == "join" and (args.helper or args.resume) and args.kind is None:
        refuse("A helper, or --resume with a handle, also needs --kind.")
    if args.command == "join" and args.resume == "" and args.name is None:
        refuse("--resume without a handle needs your agent name.")
    if args.command == "serve" and not 0 <= args.port <= 65535:
        refuse("--port takes 0 to 65535.")
    if args.command == "task" and args.action == "assign":
        if args.builder is None and args.team is None and args.reviewer is None and not args.restart:
            refuse("Name --builder, --team or --reviewer.")
        if args.release_coordinator and args.builder is None:
            refuse("--release-coordinator needs --builder.")
        if args.reviewer is not None and "," in args.reviewer and (
            args.builder is not None or args.team is not None or args.restart
        ):
            refuse("A reviewer list is set on its own. Change the builder or team in a second command.")
    if getattr(args, "new_worktree", False) and (not args.task or not args.cause):
        refuse("--new-worktree needs a task id and --cause e-N.")
    if args.command == "ack":
        if args.all == bool(args.ids):
            refuse("Give event ids or --all, not both.")
        if not args.all and (args.type is not None or args.task is not None):
            refuse("--type and --task work only with --all.")
    if args.command == "listen":
        duration = _DURATION.fullmatch(args.timeout)
        if duration is None:
            refuse("--timeout takes seconds or minutes, for example 45s or 10m.")
        seconds = float(duration[1]) * (60 if duration[2] == "m" else 1)
        if seconds > 3600:
            refuse("--timeout is at most 60m.")
        args.timeout = seconds
    if args.command == "wait":
        if not args.for_me and (args.type is not None or args.task is not None):
            refuse("--type and --task work only with --for-me.")
        args.timeout_total = _wait_duration(_command_parser(parser, args), args.timeout)
        # Dispatch still makes one server poll; chained polls up to timeout_total land with the new wait.
        args.timeout = min(args.timeout_total, _WAIT_POLL)
        if args.follow:
            from . import cli_wait

            if args.timeout == 0 or (args.after is not None and not 0 <= args.after < 2**63):
                refuse("With --follow, --timeout must be above 0 and --after 0 or higher.")
            if args.page_size is not None and not 1 <= args.page_size <= 50:
                refuse("--page-size takes 1 to 50.")
            if args.retry_delay is not None and not 0.1 <= args.retry_delay <= 30:
                refuse("--retry-delay takes 0.1 to 30 seconds.")
            args.execute_local = cli_wait.execute
        elif any(value is not None for value in (args.after, args.page_size, args.retry_delay)):
            refuse("--after, --page-size and --retry-delay work only with --follow.")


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
