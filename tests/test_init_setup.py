"""The details of `board init`: answers, settings files, Ctrl-C and the options."""

import json
import os
import stat

import pytest

from helpers_init import COMMIT, CREATED, ON, computer, next_step  # noqa: F401

ASK_CLAUDE = "Claude Code: skill on, board tools off.\nAdd the board tools to Claude Code? [y/N] "
STAY_OFF = "Board tools for Claude Code stay off. Run board init --mcp claude when you want them.\n"
STOPPED = "\nStopped. Changed until then: the gate files, the skill links"


def has_tools(computer, file=".claude.json"):
    path = computer.home / file
    return path.exists() and "agent-board" in path.read_text()


# Answers.


@pytest.mark.parametrize("answer, shown", [("", "\n"), ("n", "n\n"), ("yep", "yep\n"), ("\x04", None)])
def test_anything_but_yes_is_a_no(computer, answer, shown):
    computer.app("claude")
    code, text = computer.run(answers=[answer])
    assert code == 0 and not has_tools(computer)
    assert STAY_OFF in text and next_step(text) == COMMIT.removeprefix("Next: ").strip()
    if shown is not None:
        assert text == f"{CREATED}\n{ASK_CLAUDE}{shown}{STAY_OFF}\n{COMMIT}"


@pytest.mark.parametrize("answer", ["y", "Y", " yes "])
def test_yes_can_be_written_in_these_ways(computer, answer):
    computer.app("claude")
    assert computer.run(answers=[answer])[0] == 0 and has_tools(computer)


def test_keys_typed_before_the_question_do_not_answer_it(computer):
    computer.app("claude")
    code, text = computer.run(answers="n", early="y\ny\n")
    assert code == 0 and STAY_OFF in text and not has_tools(computer)


# Ctrl-C.


def test_ctrl_c_stops_everything_and_says_what_was_changed(computer):
    computer.app("claude", "codex", "grok")
    code, text = computer.run("--no-ci", answers=["y", "\x03"])
    assert code == 130 and has_tools(computer) and not has_tools(computer, ".codex/config.toml")
    assert "Grok Build" not in text and "Board tools for Codex stay off" not in text
    assert text.endswith(
        f"Add the board tools to Codex? [y/N] ^C\n{STOPPED}, the settings of Claude Code.\n\nNext: board init --no-ci\n"
    ) and text.count("Kept a copy") == 1


def test_ctrl_c_with_nothing_changed(computer):
    computer.app("claude")
    computer.skill("claude")
    computer.commit_gate()
    code, text = computer.run(answers=["\x03"])
    assert code == 130 and text.endswith("^C\n\nStopped. Nothing was changed.\n\nNext: board init\n")


def test_ctrl_c_right_after_the_settings_were_replaced(computer):
    computer.app("claude")
    code, text = computer.run(answers="y", TEST_INTERRUPT="replace:.claude.json")
    copy = computer.home / ".claude.json.agent-board-backup"
    assert code == 130 and has_tools(computer) and copy.read_text() == "{}\n"
    assert text.endswith(
        f"y\n{STOPPED}, the settings of Claude Code.\n"
        "Kept a copy of the old file at ~/.claude.json.agent-board-backup\n\nNext: board init\n"
    )
    assert "Claude Code: skill on, board tools on." in computer.run()[1]


def test_ctrl_c_right_after_the_codex_path_was_saved(computer):
    computer.app("codex", tools="on")
    program = computer.program()
    code, text = computer.run(answers="y", TEST_INTERRUPT="replace:codex-path")
    assert code == 130 and computer.path_file.read_text() == f"{program}\n"
    assert text.endswith(f"y\n{STOPPED}, the Codex path.\n\nNext: board init\n") and "Kept a copy" not in text


@pytest.mark.parametrize("interrupt, changed", [("link:gate.conf", "the gate files"), ("symlink:agent-board", "the gate files, the skill links")])
def test_ctrl_c_while_the_files_are_written(computer, interrupt, changed):
    computer.app("claude")
    code, text = computer.run(TEST_INTERRUPT=interrupt)
    assert (code, text) == (130, f"Stopped. Changed until then: {changed}.\n\nNext: board init\n")


def test_ctrl_c_without_a_terminal_is_told_too(computer):
    computer.app("claude")
    code, text = computer.run("--mcp", "claude", terminal=False, TEST_INTERRUPT="replace:.claude.json")
    assert code == 130 and f"{STOPPED}, the settings of Claude Code.\nKept a copy" in text and next_step(text) == "board init --mcp claude"


# Settings files.


def test_the_copy_is_private_and_complete_and_an_earlier_one_stays(computer):
    computer.app("claude")
    settings, copy = computer.home / ".claude.json", computer.home / ".claude.json.agent-board-backup"
    settings.write_text('{"theme": "dark"}\n')
    copy.write_text("mine\n")
    code, text = computer.run(answers="y")
    second = copy.with_name(f"{copy.name}.2")
    assert code == 0 and "Kept a copy of the old file at ~/.claude.json.agent-board-backup.2\n" in text
    assert copy.read_text() == "mine\n" and second.read_text() == '{"theme": "dark"}\n'
    assert stat.S_IMODE(second.stat().st_mode) == 0o600


def test_no_copy_is_named_when_there_was_no_file(computer):
    computer.app("claude", tools=None)
    _, text = computer.run(answers="y")
    assert has_tools(computer) and "Kept a copy" not in text


@pytest.mark.parametrize("content", ["{not json\n", '{"a":' * 2000 + "1" + "}" * 2000, "[]", '{"mcpServers": []}'])
def test_a_file_that_cannot_be_read_is_named_and_not_asked_about(computer, content):
    computer.app("claude", "grok")
    settings = computer.home / ".claude.json"
    settings.write_text(content)
    code, text = computer.run(answers="y")
    assert code == 0 and settings.read_text() == content and not list(computer.home.glob("*.agent-board-backup"))
    assert "Claude Code: skill on, board tools unknown.\n~/.claude.json: The file " in text
    assert "Grok Build: skill on, board tools on." in text


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_an_error_in_one_app_does_not_stop_the_next(computer):
    computer.app("claude", "codex", "grok")
    locked = computer.home / ".codex/config.toml"
    locked.chmod(0)
    code, text = computer.run(answers="yy")
    assert code == 0 and has_tools(computer) and has_tools(computer, ".cursor/mcp.json")
    assert "~/.codex/config.toml: Could not access the file (Permission denied); nothing was changed." in text
    next_step(text)


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everywhere")
def test_a_folder_that_cannot_be_created_ends_only_that_app(computer):
    computer.app("opencode")
    computer.skill("opencode")
    (computer.base / "Applications/Cursor.app").mkdir()
    computer.home.chmod(0o500)
    try:
        code, text = computer.run(answers="y")
    finally:
        computer.home.chmod(0o700)
    assert code == 0 and "Could not set up Grok Build (Permission denied).\n" in text and "OpenCode" in text
    assert not (computer.home / ".cursor").exists()
    next_step(text)


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everywhere")
def test_a_copy_that_cannot_be_written_leaves_the_settings_alone(computer):
    computer.app("codex")
    folder, settings = computer.home / ".codex", computer.home / ".codex/config.toml"
    computer.skill("codex")
    before = settings.read_bytes()
    folder.chmod(0o500)
    try:
        code, text = computer.run(answers="y")
    finally:
        folder.chmod(0o700)
    assert code == 0 and settings.read_bytes() == before and "Kept a copy" not in text
    assert "Codex: skill on, board tools unknown.\n~/.codex/config.toml: Could not keep a private copy of the old file" in text


@pytest.mark.parametrize("entry", [
    {"type": "stdio", "command": "board", "args": ["mcp"], "env": {}}, {"command": "board", "args": ["mcp"]},
    {"command": "/opt/tools/bin/board", "args": ["mcp"]},
])
def test_an_entry_that_starts_the_board_tools_counts_as_on(computer, entry):
    computer.app("claude")
    (computer.home / ".claude.json").write_text(json.dumps({"mcpServers": {"agent-board": entry}}))
    _, text = computer.run()
    assert "Claude Code: skill on, board tools on.\n" in text and "already has" not in text


@pytest.mark.parametrize("entry", [
    {"command": "board", "args": ["mcp"], "disabled": True}, {"command": "board", "args": ["wake", "channel"]}, {"url": "http://localhost"}, 7,
])
def test_an_entry_that_does_something_else_is_left_and_named(computer, entry):
    computer.app("claude")
    settings = computer.home / ".claude.json"
    settings.write_text(json.dumps({"mcpServers": {"agent-board": entry}}))
    before = settings.read_bytes()
    _, text = computer.run()
    assert "Claude Code: skill on, board tools off.\n~/.claude.json already has an agent-board entry." in text
    assert settings.read_bytes() == before


@pytest.mark.parametrize("args", [(), ("--mcp", "claude")])
def test_the_tools_under_another_name_are_on_and_named(computer, args):
    computer.app("claude")
    settings = computer.home / ".claude.json"
    settings.write_text(json.dumps({"mcpServers": {"my\x1b[31mboard": {"command": "board", "args": ["mcp"]}}}))
    before = settings.read_bytes()
    _, text = computer.run(*args)
    assert "Claude Code: skill on, board tools on.\nThey are in ~/.claude.json under the name my?[31mboard.\n" in text
    assert "\x1b" not in text and settings.read_bytes() == before


def test_what_hides_the_entry_in_this_project_is_said_after_the_yes(computer):
    computer.app("claude")
    (computer.project / ".mcp.json").write_text(ON["claude"])
    _, text = computer.run(answers="y")
    assert ".mcp.json in this project names agent-board and would shadow the user entry" in text


@pytest.mark.parametrize("value, words", [("", "CLAUDE_CONFIG_DIR is set but empty"), ("nowhere", "CLAUDE_CONFIG_DIR is not an absolute path")])
def test_a_wrong_folder_variable_is_named_instead_of_a_question(computer, value, words):
    computer.app("claude")
    _, text = computer.run(CLAUDE_CONFIG_DIR=value)
    assert words in text and "[y/N]" not in text and "Run the app once" not in text


def test_settings_that_were_moved_are_still_offered(computer):
    computer.program()
    moved = computer.base / "moved"
    moved.mkdir()
    _, text = computer.run(answers="yn", CODEX_HOME=str(moved))
    assert "Codex: ~/.codex is missing. To link the skill there: board init --link-skills codex\n" in text
    assert (moved / "config.toml").exists() and "Codex: skill off, board tools on." in text


def test_an_app_that_never_ran_is_not_asked_about(computer):
    (computer.base / "Applications/Claude.app").mkdir()
    (computer.base / "Applications/OpenCode.app").mkdir()
    _, text = computer.run()
    assert text == (
        f"{CREATED}\nClaude Code: skill off, board tools off.\n"
        "Claude Code: ~/.claude is missing. Run the app once, then run board init again.\n\n"
        f"OpenCode: ~/.config/opencode is missing. Run the app once, then run board init again.\n\n{COMMIT}"
    )


def test_without_any_app(computer):
    assert computer.run() == (0, f"{CREATED}\n{COMMIT}")


# --mcp, --json and --dry-run.


def test_mcp_is_a_direct_yes_also_for_an_app_that_was_not_found(computer):
    (computer.home / ".claude.json").write_text("{}\n")
    code, text = computer.run("--mcp", "claude", terminal=False)
    assert code == 0 and has_tools(computer) and "[y/N]" not in text and "No app settings were changed" not in text
    assert (computer.home / ".claude.json.agent-board-backup").read_text() == "{}\n"
    assert "Kept a copy of the old file at ~/.claude.json.agent-board-backup\nClaude Code: skill off, board tools on.\nAdded to ~/.claude.json.\n" in text


def test_json_keeps_its_fields(computer):
    computer.app("claude", "grok")
    (computer.home / ".claude.json").write_text('{"mcpServers": {"agent-board": {"command": "other"}}}')
    code, reply = computer.json("--mcp", "grok", "--mcp", "claude", "--mcp", "codex", terminal=False)
    assert code == 0 and set(reply) == {"text", "tools", "mcp", "next"} and len(reply["tools"]) == 4
    assert [(row["app"], row["action"]) for row in reply["mcp"]] == [("grok", "added"), ("claude", "kept"), ("codex", "skipped")]
    assert {"app", "path", "action", "note", "hint", "code"} <= set(reply["mcp"][0])
    assert reply["text"].endswith(f"\nNext: {reply['next']}")
    assert "mcp" not in computer.json(terminal=False)[1]


def test_json_in_a_terminal_asks_nothing(computer):
    computer.app("claude")
    code, reply = computer.json()
    assert code == 0 and not has_tools(computer) and "To add the board tools" in reply["text"]


def test_a_preview_leads_to_the_same_command(computer):
    computer.app("claude")
    code, text = computer.run("--dry-run", "--no-ci", "--mcp", "claude")
    assert code == 0 and next_step(text) == "board init --no-ci --mcp claude" and not has_tools(computer)
    assert "MCP claude: Would add ~/.claude.json" in text and "agent-board-gate.yml" not in text
    computer.paste(text)
    assert has_tools(computer)
