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
