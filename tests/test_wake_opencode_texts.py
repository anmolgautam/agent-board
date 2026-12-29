"""The texts about waking an OpenCode chat agree with each other and with the commands."""

import json
from pathlib import Path
import re

import pytest

from agent_board import cli_parser, reachability
from agent_board.mcp_tools import _WAKE_SETUP

ROOT = Path(__file__).resolve().parents[1]
GUIDE, CARD, SKILL = "docs/guide.md", "skills/agent-board/references/wake.md", "skills/agent-board/SKILL.md"
HEADING = "## Wake an OpenCode chat\n"
ENABLE = "board wake enable --opencode"


def _text(path):
    return (ROOT / path).read_text()


def _section(path):
    text = _text(path)
    start = text.index(HEADING)
    return text[start:text.index("\n## ", start + 1)]


def _row(path, start):
    return next(line for line in _text(path).splitlines() if line.startswith(start))


def test_every_text_names_the_same_option():
    help_text = cli_parser.parser().format_help()
    texts = {GUIDE: _section(GUIDE), CARD: _section(CARD), SKILL: _row(SKILL, "| OpenCode"),
             "join": reachability.note("opencode", "NAME"), "tool": _WAKE_SETUP["opencode"]}
    for place, text in texts.items():
        assert "wake enable --opencode" in text, place
    assert "OpenCode chat on macOS (owner opt-in, enable with --opencode)" in help_text
    given = cli_parser.parser().parse_args(ENABLE.split()[1:])
    assert given.opencode is True and given.codex_thread is None


@pytest.mark.parametrize("path", [GUIDE, CARD])
def test_the_commands_of_the_section_exist(path):
    commands = re.findall(r"board (?:--as [A-Z]+@HANDLE )?(?:wake|mcp|pending|pickup|listen)\b[^`\n]*", _section(path))
    assert len(commands) >= 6
    for command in commands:
        cli_parser.parser().parse_args(command.split()[1:])


@pytest.mark.parametrize("fact", [
    "full rights", "without asking", "no OpenCode window is open", "paid model turn", "macOS only",
    "until you write in it", "one notice can still", "labelled **Agent Board**", "Only you can approve", "never starts OpenCode",
])
def test_the_guide_says_what_the_owner_must_know(fact):
    assert fact in " ".join(_section(GUIDE).split())


def test_the_card_tells_a_woken_chat_not_to_poll():
    card = " ".join(_section(CARD).split())
    assert "Do not run your own listener or polling loop in a woken chat" in card
    assert "Agent Board" in card and "full rights" in card and "paid model turn" in card


def test_no_text_still_says_that_opencode_has_no_wake():
    assert "No wake" not in _row(GUIDE, "| OpenCode | [") and "#wake-an-opencode-chat" in _row(GUIDE, "| OpenCode | [")
    # Older releases had no OpenCode wake, so only the newest notes count.
    newest = _text("CHANGELOG.md").split("\n## ")[1]
    for path, text in ((GUIDE, _text(GUIDE)), (CARD, _text(CARD)), ("CHANGELOG.md", newest)):
        for line in text.splitlines():
            if "active listener" in line or "active-session listener" in line or line.startswith("| Other hosts"):
                assert "OpenCode" not in line, (path, line)
    assert "Other tools are not woken" not in _text(GUIDE)


def test_the_setup_for_opencodes_tools_starts_the_right_process():
    block = re.search(r"```json\n(\{[^`]*\"servers\"[^`]*)```", (ROOT / "docs/guide.md").read_text())
    assert block is not None
    server = json.loads(block[1])["mcp"]["servers"]["agent-board"]
    assert server["type"] == "local"
    program, *arguments = server["command"]
    parsed = cli_parser.parser().parse_args(arguments)
    assert (program, parsed.command, parsed.host) == ("board", "mcp", "opencode")


def test_the_guide_explains_the_words_of_the_owner_page():
    page = (ROOT / "web-v2/src/features/agents/reach.ts").read_text()
    guide = (ROOT / "docs/guide.md").read_text()
    assert 'wake_on_hold: "wake is on hold"' in page
    assert "**wake is on hold**" in guide
