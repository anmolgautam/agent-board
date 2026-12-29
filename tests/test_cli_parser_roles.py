"""Parser behaviour for the role-grouped command set (CLI consolidation, T8)."""

from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError
import re

import pytest

from agent_board import cli_parser
from agent_board.cli_parser import parser, validate

SECTIONS = [
    "Every agent:", "Builder:", "Reviewer:", "Team coordinator (the lead too):", "Lead:", "Helper:",
    "Codex window (owner opt-in):", "Owner only (agents never run these):", "Documents (not in the agent skill):",
]
EVERY_AGENT = ["join", "whoami", "who", "wait", "listen", "pending", "pickup", "ack", "read", "handoff", "post", "ask", "answer", "tasks"]
BUILDER = ["task next", "task claim", "claim check", "task own", "run", "review request", "slot run", "slot who"]
COORDINATOR = ["lead take", "team take", "task create", "task assign", "task cancel", "decision ask", "decision answer"]
LEAD = ["team create", "task park", "task promote", "task grant", "review accept", "review withdraw", "task pr", "task merged", "task done",
        "wake approve"]
LEGACY_WORDS = ["takeover", "renew", "show", "coordinator", "task move", "task reclaim", "slot take"]
LEGACY_FORMS = [
    ["listen"], ["pickup", "e-1"], ["takeover", "T1", "--new-worktree", "--cause", "e-1"], ["renew", "T1"],
    ["show", "e-1"], ["decision", "ask", "T1", "q", "--rec", "r", "--option", "a", "--cause", "e-1"],
    ["decision", "answer", "D-1", "--relayed", "x"], ["claim", "check", "T1"], ["task", "next"],
    ["task", "move", "T1", "--team", "x", "--cause", "e-1"], ["task", "grant", "T1", "p", "--cause", "e-1"],
    ["task", "reclaim", "T1"], ["task", "done", "T1", "--merged", "s", "--cause", "e-1"],
    ["task", "merged", "T1", "--merge-sha", "s"], ["lead", "take", "c"], ["coordinator", "take", "c"],
    ["team", "take", "c", "t"], ["slot", "take", "s"], ["wait", "--needs-me"], ["wait", "--for-me"],
]


def _help() -> str:
    return parser().format_help()


def _sections(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    current = None
    for line in text.splitlines():
        if line in SECTIONS:
            current = line
            out[current] = ""
        elif current and line.strip() == "" and out[current]:
            current = None
        elif current:
            out[current] += line + "\n"
    return out


def _fails(args: list[str], capsys) -> str:
    command = parser()
    with pytest.raises(SystemExit) as error:
        validate(command, command.parse_args(args))
    assert error.value.code == 2
    return capsys.readouterr().err


def test_help_has_one_section_per_role_in_order():
    text = _help()
    positions = [text.index(title) for title in SECTIONS]
    assert positions == sorted(positions)
    assert text.startswith("usage: board [--json] [--as NAME@HANDLE] COMMAND ...")
    assert "Work with the local Agent Board." in text
    assert text.rstrip().endswith("Run board COMMAND --help for flags.")


@pytest.mark.parametrize(("installed_name", "expected_lookups"), [
    ("agent-board-cli", ["agent-board-cli"]),
    ("agent-board", ["agent-board-cli", "agent-board"]),
])
def test_version_reads_current_distribution_then_legacy(installed_name, expected_lookups, monkeypatch, capsys):
    lookups = []

    def installed_version(name):
        lookups.append(name)
        if name != installed_name:
            raise PackageNotFoundError(name)
        return "8.9.10"

    monkeypatch.setattr(cli_parser, "version", installed_version)
    with pytest.raises(SystemExit) as exit_info:
        parser().parse_args(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out == "8.9.10\n"
    assert lookups == expected_lookups


@pytest.mark.parametrize("title, commands", [
    ("Every agent:", EVERY_AGENT), ("Builder:", BUILDER), ("Team coordinator (the lead too):", COORDINATOR),
    ("Lead:", LEAD), ("Reviewer:", ["review verdict"]), ("Helper:", ["wake parent-route"]),
])
def test_each_role_lists_its_commands(title, commands):
    rows = [re.split(r"\s{2,}|\s(?=\S+ ?$)", line.strip())[0] for line in _sections(_help())[title].splitlines()]
    body = _sections(_help())[title]
    for command in commands:
        assert re.search(rf"^\s+{re.escape(command)}\s", body, re.M), (title, command)
    assert len(rows) == len(commands)


def test_every_command_sits_in_exactly_one_section():
    sections = _sections(_help())
    seen: dict[str, str] = {}
    for title in SECTIONS[:5] + SECTIONS[5:6]:
        for line in sections[title].splitlines():
            name = re.match(r"\s+(\S+(?: \S+)?)\s{2,}", line) or re.match(r"\s+(\S+ \S+)\s", line)
            word = name[1]
            assert word not in seen, (word, seen.get(word), title)
            seen[word] = title
    assert len(seen) == len(EVERY_AGENT + BUILDER + COORDINATOR + LEAD) + 2


def test_owner_codex_and_document_sections_name_their_commands():
    sections = _sections(_help())
    owner = sections["Owner only (agents never run these):"]
    for word in ("init", "uninstall", "upgrade", "up", "down", "open", "serve", "repo attach", "slot release --force", "wake resume", "wake move"):
        assert word in owner
    assert "wake enable | confirm | show | disable" in sections["Codex window (owner opt-in):"]
    assert "doc create | update | read" in sections["Documents (not in the agent skill):"]


@pytest.mark.parametrize("word", LEGACY_WORDS)
def test_help_does_not_list_removed_names(word):
    assert not re.search(rf"^\s+{re.escape(word)}\s", _help(), re.M)


def test_help_does_not_expand_every_subcommand():
    assert "{doc,init" not in _help()


@pytest.mark.parametrize("group, hidden", [
    ("task", ["move", "reclaim"]), ("slot", ["take"]),
])
def test_group_help_hides_removed_subcommands(group, hidden, capsys):
    with pytest.raises(SystemExit) as error:
        parser().parse_args([group, "--help"])
    assert error.value.code == 0
    out = capsys.readouterr().out
    for name in hidden:
        assert not re.search(rf"^\s+{name}\s", out, re.M), name


@pytest.mark.parametrize("args", LEGACY_FORMS)
def test_legacy_commands_still_parse_until_dispatch_moves(args):
    assert parser().parse_args(args).command == args[0]


@pytest.mark.parametrize("value, seconds", [
    ("0", 0.0), ("0s", 0.0), ("45", 45.0), ("45s", 45.0), ("10m", 600.0), ("1.5m", 90.0), ("60m", 3600.0), ("3600s", 3600.0),
])
def test_wait_timeout_accepts_seconds_and_minutes_up_to_sixty_minutes(value, seconds):
    command = parser()
    args = command.parse_args(["wait", "--timeout", value])
    validate(command, args)
    assert args.timeout_total == seconds


def test_wait_timeout_default_is_thirty_seconds():
    command = parser()
    args = command.parse_args(["wait"])
    validate(command, args)
    assert args.timeout_total == 30.0


@pytest.mark.parametrize("value", ["61m", "3601s", "3601", "1000m"])
def test_wait_timeout_above_sixty_minutes_is_an_error_naming_the_limit(value, capsys):
    err = _fails(["wait", "--timeout", value], capsys)
    assert "60m" in err and "--timeout" in err


@pytest.mark.parametrize("value", ["abc", "-1", "1h", "inf", "nan", "", "1e3", "10 m"])
def test_wait_timeout_bad_value_is_an_error_naming_the_format(value, capsys):
    err = _fails(["wait", "--timeout", value], capsys)
    assert "--timeout" in err and "10m" in err


def test_wait_timeout_error_does_not_echo_the_value(capsys):
    assert "secretvalue" not in _fails(["wait", "--timeout", "secretvalue"], capsys)


def test_wait_poll_timeout_stays_within_one_server_poll_until_chaining_lands():
    command = parser()
    args = command.parse_args(["wait", "--timeout", "10m"])
    validate(command, args)
    assert args.timeout == 30.0 and args.timeout_total == 600.0


def test_wait_follow_keeps_its_own_timeout_rules(capsys):
    command = parser()
    args = command.parse_args(["wait", "--follow", "--timeout", "3s"])
    validate(command, args)
    assert args.timeout == 3.0
    assert _fails(["wait", "--follow", "--timeout", "0"], capsys)
    assert "60m" in _fails(["wait", "--follow", "--timeout", "61m"], capsys)


def test_a_withdrawal_names_the_request_it_takes_back(capsys):
    assert "--cause" in _fails(["review", "withdraw", "T1", "--reason", "On hold"], capsys)
    args = parser().parse_args(["review", "withdraw", "T1", "--cause", "e-3", "--reason", "On hold", "--park"])
    assert (args.cause, args.reason, args.park) == ("e-3", "On hold", True)
