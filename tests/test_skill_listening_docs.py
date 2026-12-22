from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "skills/agent-board"


def test_skill_says_registered_is_not_listening():
    text = (ROOT / "SKILL.md").read_text()
    assert "Registered is not listening." in text
    assert "board wake show" in text
    assert "`quiet`" in text and "`waiting`" in text
    assert "only confirmed listener" in text


def test_wake_card_has_choice_table_first():
    text = (ROOT / "references/wake.md").read_text()
    heading = "## Choose how this window hears the board"
    assert heading in text
    assert text.index(heading) < text.index("## Connect this window")
    for row in ("Foreground listen", "Codex queue wake", "Claude Code terminal channel", "Other hosts"):
        assert row in text


def test_woken_mcp_chat_is_told_where_the_request_text_is():
    wake = (ROOT / "references/wake.md").read_text()
    section = wake[wake.index("## Receive a request"):wake.index("## Check, revoke or reroute")]
    for step in ("`board_pending`", "`board_pickup`", "`board_text`", "`board_answer`", "`board_ack`", "`board_read`"):
        assert step in section
    skill = (ROOT / "SKILL.md").read_text()
    row = next(line for line in skill.splitlines() if line.startswith("| Assignment, question or owner answer"))
    assert "`board_text`" in row
    assert "`board pickup` (CLI) also clears that inbox delivery" in row
    assert "`board_pickup` does not" in row and "`board_ack e-N`" in row
    assert "`board pickup` (CLI) also clears its inbox delivery" in section
    assert "`board_pickup` does not clear" in section
