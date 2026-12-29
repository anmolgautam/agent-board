"""What the owner sees when they run `board init`: each situation as one whole text, exactly."""

import json
import os
import subprocess

import pytest

from helpers_init import COMMIT, CREATED, Computer, computer  # noqa: F401

RELOAD = "Board tools configured. Reopen this app's chat to load them.\n"
FIRST_USE = {
    "Claude Code": "Claude Code asks you to approve the agent-board server on first use; "
                   "to skip per-call prompts allow mcp__agent-board in its permissions.\n",
    "Codex": "Codex asks before running tools from a new server; approve agent-board, and expect the same prompt in headless runs.\n",
    "Grok Build": "Approve the agent-board server in Grok Build or Cursor (Settings, MCP) and allow its tool calls.\n",
}
OPENCODE = "OpenCode: It uses the board in its shell. Nothing to add.\n"
RESTART = "Wrote the Codex path. Restart the board when no agent is in the middle of work: board down, then board up.\n"
NOT_RUNNING = "The board is not running, so this cannot tell whether the project is attached.\n"
ALL_ON = f"Claude Code: skill on, board tools on.\nCodex: skill on, board tools on.\nGrok Build: skill on, board tools on.\n{OPENCODE}"


def ask(label, extra=""):
    return f"{label}: skill on, board tools off.\nAdd the board tools to {label}?{extra} [y/N] "


def added(label, file, backup=True):
    kept = f"Kept a copy of the old file at ~/{file}.agent-board-backup\n" if backup else ""
    return f"y\n{kept}{label}: skill on, board tools on.\n{RELOAD}{FIRST_USE[label]}"


def attached(name):
    folder = f"~/projects/{name}"
    paste = f"Use the Agent Board skill in {folder}. Join channel {name} as"
    return (
        f"Attached {folder} to channel {name} on branch {name}-work.\nLead seat open.\n\n"
        f"Open Claude Code in {folder} and paste:\n{paste} lead.\n\n"
        f"Open Codex in {folder} and paste:\n{paste} builder.\n\n"
        f"Open Grok Build in {folder} and paste:\n{paste} builder.\n\n"
        f"Open OpenCode in {folder} and paste:\n{paste} builder.\n\n"
        "Every agent can build and review. The lead decides for each task.\n\n"
        f"Next: open Claude Code in {folder} and paste: {paste} lead.\n"
    )


def ready(computer: Computer, *, wake: bool = False) -> None:
    """Every app has the skill and the board tools."""
    computer.app("claude", "codex", "grok", tools="on")
    computer.app("opencode")
    computer.skill("claude", "codex", "grok", "opencode")
    if wake:
        computer.codex_path(computer.program())


def test_a_new_mac_says_yes_to_everything(computer):
    computer.app("claude", "codex", "grok", "opencode")
    codex = computer.program()
    with computer.board():
        code, text = computer.run(answers="yyyy")
    assert text == (
        f"{CREATED}\n"
        f"{ask('Claude Code')}{added('Claude Code', '.claude.json')}\n"
        f"{ask('Codex')}{added('Codex', '.codex/config.toml')}"
        f"Codex found at {codex}\nUse {codex} to deliver wakes to individually approved Codex chats? [y/N] y\n{RESTART}\n"
        f"{ask('Grok Build', ' Cursor will see the tools too.')}{added('Grok Build', '.cursor/mcp.json')}\n"
        f"{OPENCODE}\n{COMMIT}"
    )
    assert code == 0


def test_a_stands_for_attaching_after_the_commit(computer):
    ready(computer)
    computer.commit_gate()
    with computer.board():
        code, text = computer.run("--channel", "shop", "--branch", "shop-work", "--create-branch")
    assert (code, text) == (0, attached("shop"))


def test_b_grok_without_cursor_says_yes(computer):
    (computer.home / ".grok").mkdir()
    code, text = computer.run(answers="y")
    assert text == (
        f"{CREATED}\nGrok Build: skill off, board tools off.\n"
        "Grok Build uses Cursor's skill and tools files. ~/.cursor is missing. Cursor will see the tools too.\n"
        "Create ~/.cursor and add the board tools to Grok Build? [y/N] "
        f"{added('Grok Build', '.cursor/mcp.json', backup=False)}\n{COMMIT}"
    )
    assert code == 0 and (computer.home / ".cursor/skills/agent-board/SKILL.md").is_file()


def test_b_grok_without_cursor_says_no(computer):
    (computer.home / ".grok").mkdir()
    code, text = computer.run(answers="n")
    assert text == (
        f"{CREATED}\nGrok Build: skill off, board tools off.\n"
        "Grok Build uses Cursor's skill and tools files. ~/.cursor is missing. Cursor will see the tools too.\n"
        "Create ~/.cursor and add the board tools to Grok Build? [y/N] n\n"
        f"Board tools for Grok Build stay off. Run board init --mcp grok when you want them.\n\n{COMMIT}"
    )
    assert code == 0 and not (computer.home / ".cursor").exists()


def test_c_everything_on_and_the_board_is_stopped(computer):
    ready(computer, wake=True)
    computer.commit_gate()
    code, text = computer.run()
    assert (code, text) == (0, f"{ALL_ON}Codex wake: path already set.\n\n{NOT_RUNNING}\nNext: board up && board init\n")


def test_c_everything_on_and_attached(computer):
    ready(computer, wake=True)
    computer.commit_gate()
    with computer.board() as store:
        computer.run("--channel", "shop", "--branch", "shop-work", "--create-branch")
        store.join("claude-lead", "claude", channels=["shop"])
        store.coordinator_take("claude-lead", "shop")
        code, text = computer.run()
    assert (code, text) == (0, (
        "Everything is set up.\n\nAlready attached ~/projects/shop to channel shop on branch shop-work.\nLead: claude-lead.\n\n"
        "Next: board open\n"
    ))


def test_d_a_second_project(computer):
    ready(computer)
    computer.commit_gate()
    blog = computer.folder("blog")
    with computer.board():
        computer.run("--channel", "shop", "--branch", "shop-work", "--create-branch")
        code, text = computer.run(project=blog)
        assert (code, text) == (0, f"{CREATED}\n{ALL_ON}\n{COMMIT}")
        text = computer.paste(text, project=blog)
        assert text.endswith(f"{ALL_ON}\nNext: board init --channel blog --branch blog-work --create-branch\n")
        assert computer.paste(text, project=blog) == attached("blog")


def test_e_no_to_one_app(computer):
    computer.app("claude", "codex", "grok")
    code, text = computer.run(answers="yny")
    assert text == (
        f"{CREATED}\n{ask('Claude Code')}{added('Claude Code', '.claude.json')}\n"
        f"{ask('Codex')}n\nBoard tools for Codex stay off. Run board init --mcp codex when you want them.\n\n"
        f"{ask('Grok Build', ' Cursor will see the tools too.')}{added('Grok Build', '.cursor/mcp.json')}\n{COMMIT}"
    )
    assert code == 0 and "agent-board" not in (computer.home / ".codex/config.toml").read_text()


def test_f_another_entry_with_our_name(computer):
    computer.app("claude")
    settings = computer.home / ".claude.json"
    settings.write_text(json.dumps({"mcpServers": {"agent-board": {"command": "other-board", "args": ["--token", "secret-value"]}}}))
    before = settings.read_bytes()
    code, text = computer.run()
    assert text == (
        f"{CREATED}\nClaude Code: skill on, board tools off.\n"
        "~/.claude.json already has an agent-board entry. It starts other-board. That entry was left as it is. "
        f"Remove or rename it yourself, then run board init --mcp claude.\n\n{COMMIT}"
    )
    assert code == 0 and settings.read_bytes() == before


def test_g_no_terminal(computer):
    computer.app("claude", "codex", "grok", "opencode")
    codex = computer.program()
    code, text = computer.run(terminal=False)
    off = "skill on, board tools off.\nTo add the board tools: board init --mcp"
    assert text == (
        f"{CREATED}\nClaude Code: {off} claude\n\nCodex: {off} codex\nCodex found at {codex}\n"
        f"To allow Codex wake: run board init in your own terminal.\n\nGrok Build: {off} grok\n\n{OPENCODE}\n"
        f"No app settings were changed.\n\n{COMMIT}"
    )
    assert code == 0


@pytest.mark.parametrize("terminal", [True, False])
def test_h_dry_run(computer, terminal):
    computer.app("claude", "codex", "grok", "opencode")
    codex = computer.program()
    before = files(computer)
    code, text = computer.run("--dry-run", terminal=terminal)
    off = "skill off, board tools off. Would link the skill. Would ask: Add the board tools to"
    assert text == (
        f"{CREATED.replace('Created', 'Would create')}\n"
        f"Claude Code: {off} Claude Code? [y/N]\nCodex: {off} Codex? [y/N]\nCodex found at {codex}\n"
        f"Would ask: Use {codex} to deliver wakes to individually approved Codex chats? [y/N]\n"
        f"Grok Build: {off} Grok Build? Cursor will see the tools too. [y/N]\n{OPENCODE}\n"
        "Nothing was asked or changed.\n\nNext: board init\n"
    )
    assert code == 0 and files(computer) == before


def test_the_harness_ends_a_program_that_reaches_for_the_real_home(computer):
    real = subprocess.check_output(["/bin/sh", "-c", 'eval echo "~$(id -un)"'], text=True, env={"PATH": "/usr/bin:/bin"}, timeout=5).strip()
    touched = os.path.join(real, ".agent-board-test-must-not-exist")
    with pytest.raises(AssertionError, match="TOUCHED THE REAL HOME"):
        computer.run("--dry-run", terminal=False, TEST_TOUCH=touched)
    assert not os.path.lexists(touched)


def files(computer):
    return {path: path.read_bytes() for path in sorted(computer.home.rglob("*")) if path.is_file() and ".git" not in path.parts}
