"""The skill's MCP card lists exactly the tools the board registers, with their real arguments."""

from pathlib import Path
import re
import shlex

import pytest

from agent_board import mcp_tools
from test_named_commands import _refusal

SKILL = Path(__file__).resolve().parents[1] / "skills/agent-board"
CARD = SKILL / "references/mcp.md"
_TOOL = re.compile(r"\bboard_[a-z_]*[a-z]\b")
_CODE = re.compile(r"`([^`]+)`")
_SAMPLES = {"T": "T1", "e-N": "e-1", "Q-N": "Q-1", "KIND": "claude"}
# A name in the same style that is a field of every reply, not a tool.
_FIELDS = {"board_text"}
SCHEMAS = {str(tool["name"]): tool["inputSchema"] for tool in mcp_tools.tool_descriptors()}


def _rows() -> list[tuple[str, str, str]]:
    """Return the tool, needs and shell cells of the card's tool table."""
    text = CARD.read_text() if CARD.exists() else ""
    cells = [[cell.strip() for cell in line.strip("|").split("|")] for line in text.splitlines() if line.startswith("|")]
    return [(row[1].strip("`"), row[2], row[3]) for row in cells if len(row) == 4 and row[1].startswith("`board_")]


def test_every_registered_tool_has_a_row():
    assert {tool for tool, _, _ in _rows()} == set(SCHEMAS)


def test_the_skill_names_only_registered_tools():
    assert CARD.exists()
    for path in sorted(SKILL.rglob("*.md")):
        assert set(_TOOL.findall(path.read_text())) - _FIELDS <= set(SCHEMAS), path.name


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_a_row_names_what_the_tool_needs(name):
    needs = [cell for tool, cell, _ in _rows() if tool == name]
    assert needs
    for cell in needs:
        required, _, optional = cell.partition("optional")
        if name == "board_join":
            mode = re.search(r"`mode` (\w+)", required)
            assert mode is not None
            fixed, extra = mcp_tools._JOIN_MODES[mode[1]]
            expected = {"mode", "kind", *fixed}, {*extra, "op_key"}
        else:
            expected = set(SCHEMAS[name]["required"]), set(SCHEMAS[name]["properties"]) - set(SCHEMAS[name]["required"])
        assert (set(_CODE.findall(required)), set(_CODE.findall(optional))) == expected
    if name == "board_join":
        assert len(needs) == len(mcp_tools._JOIN_MODES)


def test_every_shell_command_on_the_card_parses():
    commands = [code for line in (CARD.read_text() if CARD.exists() else "").splitlines()
                for code in _CODE.findall(line) if code.startswith("board ")]
    assert len(commands) > len(SCHEMAS)
    argvs = [[_SAMPLES.get(word, word) for word in shlex.split(code)[1:]] for code in commands]
    assert [argv for argv in argvs if _refusal(argv) is not None] == []


def test_the_skill_sends_a_chat_with_tools_to_the_card():
    skill = (SKILL / "SKILL.md").read_text()
    section = skill[skill.index("## If this chat has the board tools"):skill.index("## Listen and pick up work")]
    assert "references/mcp.md" in section and "| [Board tools (MCP)](references/mcp.md) |" in skill
    for text in (section, CARD.read_text()):
        assert "No board tool listens for you or wakes an idle chat." in text
    for step in ("`board_join`", "`resume`", "`board task claim T --new-worktree --cause e-N`", "`board_ack`"):
        assert step in section


def test_only_a_request_addressed_to_the_chat_is_picked_up():
    skill = (SKILL / "SKILL.md").read_text()
    owed = next(line for line in skill.splitlines() if line.startswith("- **Work through what you owe:**"))
    pending, pickup = (next(line for line in CARD.read_text().splitlines() if f"| `{tool}` |" in line)
                       for tool in ("board_pending", "board_pickup"))
    for text in (owed, CARD.read_text()):
        assert "only for a request addressed to you" in text and "original event ID" in text
    assert "`board_pickup` for each" not in owed and "[What arrives](#drain-a-wake-notice)" in owed
    assert "helpers" in pending and "addressed to me, not to a helper" in pickup
