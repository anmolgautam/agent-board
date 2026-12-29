"""board init finishes setup: skill stays on, tools wait for a yes, one Next line."""

from pathlib import Path
import os
import pty
import select
import stat
import subprocess
import sys
import time

import pytest

from agent_board import cli_lifecycle, cli_parser, install, install_mcp, release
from agent_board.paths import Paths


class _Output:
    def __init__(self):
        self.payload = None
        self.text = ""

    def show(self, payload, text):
        self.payload, self.text = payload, text


@pytest.fixture
def world(tmp_path, monkeypatch, git_root):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "board-home"))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "board-state"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(release, "which", lambda _name: None)
    monkeypatch.setattr("agent_board.install_setup.which", lambda _name: None)
    monkeypatch.setattr(release, "_SYSTEM_APPS", tmp_path / "Applications")
    source = tmp_path / "pkg/skill"
    (source / "scripts").mkdir(parents=True)
    (source / "SKILL.md").write_text("# Agent Board\n")
    gate = Path(__file__).resolve().parents[1] / "skills/agent-board/scripts/gate.sh"
    (source / "scripts/gate.sh").write_bytes(gate.read_bytes())
    monkeypatch.setattr(release, "packaged_skill", lambda: source)
    monkeypatch.chdir(git_root)
    return home, git_root


def _detect(home, *tools):
    for tool in tools:
        if tool == "claude":
            (home / ".claude").mkdir(exist_ok=True)
        elif tool == "codex":
            (home / ".codex").mkdir(exist_ok=True)
        elif tool == "grok":
            (home / ".grok").mkdir(exist_ok=True)
        elif tool == "cursor":
            (home / ".cursor").mkdir(exist_ok=True)
        elif tool == "opencode":
            (home / ".config/opencode").mkdir(parents=True, exist_ok=True)


def _init(*extra, answers=(), terminal=False, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: terminal)
        replies = iter(answers)
        monkeypatch.setattr("builtins.input", lambda _prompt="": next(replies))
        typed_replies = iter(answers)
        monkeypatch.setattr("agent_board.cli_owner.typed_answer", lambda _prompt="": next(typed_replies))
    args = cli_parser.parser().parse_args(["init", "--no-attach", "--dev", *extra])
    out = _Output()
    code = install.execute_cli(args, Paths(), out)
    return code, out


def _next_lines(text):
    return [line for line in text.splitlines() if line.startswith("Next:")]


def test_init_without_a_terminal_asks_nothing_and_changes_no_app_settings(world, monkeypatch):
    home, _ = world
    _detect(home, "claude", "codex", "cursor")
    code, out = _init(terminal=False, monkeypatch=monkeypatch)
    assert code == 0
    assert "Add the board tools" not in out.text
    assert "No app settings were changed." in out.text
    assert "channel demo" not in out.text
    assert not (home / ".claude.json").exists()
    assert len(_next_lines(out.text)) == 1
    assert out.text.rstrip().endswith(_next_lines(out.text)[0])


def test_dry_run_previews_the_questions_and_writes_nothing(world, monkeypatch):
    home, repo = world
    _detect(home, "claude")
    code, out = _init("--dry-run", terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert "Would ask: Add the board tools to Claude Code? [y/N]" in out.text
    assert "Nothing was asked or changed." in out.text
    assert not (home / ".claude.json").exists()
    assert not (repo / ".board/gate.conf").exists()
    assert out.text.rstrip().endswith("Next: board init")


def test_a_yes_adds_the_tools_and_keeps_a_private_backup(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    (home / ".claude.json").write_text("{}\n")
    code, out = _init(answers=("y",), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    backup = home / ".claude.json.agent-board-backup"
    assert backup.is_file()
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert "agent-board" in (home / ".claude.json").read_text()
    assert "Claude Code: skill on, board tools on." in out.text
    assert "Board tools configured. Reopen this app's chat to load them." in out.text
    assert "Kept a copy of the old file at" in out.text
    assert len(_next_lines(out.text)) == 1


def test_a_yes_prints_no_backup_when_the_old_file_was_missing(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    code, out = _init(answers=("y",), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert (home / ".claude.json").is_file()
    assert "Kept a copy of the old file" not in out.text


def test_a_no_leaves_the_skill_on_and_the_tools_off(world, monkeypatch):
    home, _ = world
    _detect(home, "codex")
    code, out = _init(answers=("n", "n"), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert "Codex: skill on, board tools off." in out.text
    assert not (home / ".codex/config.toml").exists()
    assert (home / ".codex/skills/agent-board").exists()


def test_grok_without_cursor_counts_as_installed(world, monkeypatch):
    home, _ = world
    _detect(home, "grok")
    code, out = _init(answers=("n",), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert "Grok Build" in out.text
    assert "~/.cursor is missing" in out.text
    assert "Cursor will see the tools too." in out.text
    assert not (home / ".cursor").exists()


def test_grok_yes_creates_cursor_files_only_after_the_yes(world, monkeypatch):
    home, _ = world
    _detect(home, "grok")
    code, out = _init(answers=("y",), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert (home / ".cursor/mcp.json").is_file()
    assert "Grok Build: skill on, board tools on." in out.text


def test_an_existing_entry_is_named_only_by_its_file(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    (home / ".claude.json").write_text(
        '{"mcpServers":{"agent-board":{"command":"other-board","args":["mcp","--token","secret-value"]}}}\n'
    )
    code, out = _init(answers=("y",), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert "already has an agent-board entry" in out.text
    assert "secret-value" not in out.text
    assert "other-board" not in out.text
    assert "other-board" in (home / ".claude.json").read_text()


def test_everything_already_on_says_so_first(world, monkeypatch):
    home, repo = world
    _detect(home, "claude")
    _init(answers=("y",), terminal=True, monkeypatch=monkeypatch)
    code, out = _init(terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert "Everything is set up." not in out.text
    assert "Add the board tools" not in out.text
    assert (repo / ".board/gate.conf").is_file()


def test_init_never_prints_the_fixed_channel_demo(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    _, out = _init(terminal=False, monkeypatch=monkeypatch)
    assert "channel demo" not in out.text
    assert "Use the agent-board skill and join the Agent Board channel demo." not in out.text


def test_an_earlier_backup_is_not_overwritten(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    (home / ".claude.json").write_text("{}\n")
    backup = home / ".claude.json.agent-board-backup"
    backup.write_text("keep-me\n")
    os.chmod(backup, 0o600)
    _init(answers=("y",), terminal=True, monkeypatch=monkeypatch)
    assert backup.read_text() == "keep-me\n"


def test_codex_wake_asks_with_the_found_path(world, monkeypatch):
    home, board_home = world[0], Path(os.environ["BOARD_HOME"])
    _detect(home, "codex")
    binary = home / "bin" / "codex"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setattr(release, "which", lambda name: str(binary) if name == "codex" else None)
    monkeypatch.setattr("agent_board.install_setup.which", lambda name: str(binary) if name == "codex" else None)
    code, out = _init(answers=("n", "y"), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert f"Codex found at {binary}" in out.text
    assert f"Use {binary} to deliver wakes to individually approved Codex chats? [y/N]" in out.text
    path_file = board_home / "codex-path"
    assert path_file.read_text() == f"{binary}\n"
    assert stat.S_IMODE(path_file.stat().st_mode) & 0o022 == 0
    assert "Restart the board when no agent is in the middle of work: board down, then board up." in out.text


def test_mcp_flag_keeps_a_private_backup_of_an_undetected_app(world, monkeypatch):
    home, _ = world
    (home / ".claude.json").write_text("{}\n")
    code, out = _init("--mcp", "claude", terminal=False, monkeypatch=monkeypatch)
    assert code == 0
    backup = home / ".claude.json.agent-board-backup"
    assert backup.is_file()
    assert backup.read_text() == "{}\n"
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert "Kept a copy of the old file at" in out.text


def test_backup_is_private_when_it_is_created(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    (home / ".claude.json").write_text("{}\n")
    seen: list[int] = []
    real_open = os.open

    def watch(path, flags, mode=0o777, **kwargs):
        descriptor = real_open(path, flags, mode, **kwargs)
        if str(path).endswith(".agent-board-backup") and flags & os.O_CREAT:
            seen.append(stat.S_IMODE(os.fstat(descriptor).st_mode))
        return descriptor

    monkeypatch.setattr(os, "open", watch)
    old = os.umask(0)
    try:
        _init(answers=("y",), terminal=True, monkeypatch=monkeypatch)
    finally:
        os.umask(old)
    assert seen == [0o600]


def test_no_ci_next_names_only_the_gate_files_that_were_written(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    _, out = _init("--no-ci", terminal=False, monkeypatch=monkeypatch)
    nxt = _next_lines(out.text)[0]
    assert ".board/gate.conf" in nxt
    assert "skills/agent-board/scripts/gate.sh" in nxt
    assert "agent-board-gate.yml" not in nxt


def test_a_second_run_does_not_ask_to_commit_unchanged_gate_files(world, monkeypatch):
    home, repo = world
    _detect(home, "claude")
    _init(terminal=False, monkeypatch=monkeypatch)
    code, out = _init(terminal=False, monkeypatch=monkeypatch)
    assert code == 0
    nxt = _next_lines(out.text)[0]
    assert "git commit" in nxt
    assert (repo / ".board/gate.conf").is_file()


def test_grok_disclosure_is_printed_before_the_question(world, monkeypatch, capsys):
    home, _ = world
    _detect(home, "grok")
    seen: list[str] = []

    def ask(prompt=""):
        seen.append(capsys.readouterr().out + prompt)
        return "n"

    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", ask)
    monkeypatch.setattr("agent_board.cli_owner.typed_answer", ask)
    args = cli_parser.parser().parse_args(["init", "--no-attach", "--dev"])
    out = _Output()
    install.execute_cli(args, Paths(), out)
    assert seen
    assert "Cursor will see the tools too." in seen[0]


def test_typed_answer_is_used_instead_of_standard_input(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    asked: list[str] = []

    def typed(prompt: str) -> str:
        asked.append(prompt)
        return "n"

    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr("agent_board.cli_owner.typed_answer", typed)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "y")
    args = cli_parser.parser().parse_args(["init", "--no-attach", "--dev"])
    out = _Output()
    install.execute_cli(args, Paths(), out)
    assert asked
    assert not (home / ".claude.json").exists()
    assert "Board tools for Claude Code stay off." in out.text


def test_status_is_printed_before_the_claude_question(world, monkeypatch, capsys):
    home, _ = world
    _detect(home, "claude")
    seen: list[str] = []

    def ask(prompt=""):
        seen.append(capsys.readouterr().out + prompt)
        return "n"

    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", ask)
    monkeypatch.setattr("agent_board.cli_owner.typed_answer", ask)
    args = cli_parser.parser().parse_args(["init", "--no-attach", "--dev"])
    out = _Output()
    install.execute_cli(args, Paths(), out)
    assert seen
    assert "Claude Code: skill on, board tools off." in seen[0]


def test_a_broken_file_is_not_backed_up_when_nothing_changes(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    (home / ".claude.json").write_text("{not json\n")
    code, out = _init(answers=("y",), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert not (home / ".claude.json.agent-board-backup").exists()
    assert (home / ".claude.json").read_text() == "{not json\n"
    assert "Kept a copy of the old file" not in out.text


def test_nested_json_does_not_traceback(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    nested = "{\"a\":" * 2000 + "1" + "}" * 2000
    (home / ".claude.json").write_text(nested)
    code, out = _init("--mcp", "claude", terminal=False, monkeypatch=monkeypatch)
    assert code == 0
    assert (home / ".claude.json").read_text() == nested
    assert len(_next_lines(out.text)) == 1


def test_an_empty_env_is_the_same_tools_entry(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    (home / ".claude.json").write_text(
        '{"mcpServers":{"agent-board":{"type":"stdio","command":"board","args":["mcp"],"env":{}}}}\n'
    )
    code, out = _init(terminal=False, monkeypatch=monkeypatch)
    assert code == 0
    assert "already has an agent-board entry" not in out.text
    assert "Claude Code: skill on, board tools on." in out.text


def test_json_keeps_the_mcp_field_for_a_foreign_entry(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    (home / ".claude.json").write_text('{"mcpServers":{"agent-board":{"command":"other"}}}\n')
    args = cli_parser.parser().parse_args(["init", "--no-attach", "--dev", "--mcp", "claude", "--json"])
    out = _Output()
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: False)
    code = install.execute_cli(args, Paths(), out)
    assert code == 0
    assert out.payload is not None
    assert "mcp" in out.payload
    assert out.payload["mcp"][0]["action"] == "kept"


def test_a_skill_conflict_still_ends_with_one_next_line(world, monkeypatch):
    home, _ = world
    skill = home / ".claude/skills/agent-board"
    skill.parent.mkdir(parents=True)
    skill.write_text("not a link\n")
    code, out = _init(terminal=False, monkeypatch=monkeypatch)
    assert code == 3
    assert len(_next_lines(out.text)) == 1
    assert out.text.rstrip().endswith(_next_lines(out.text)[0])


def test_an_untrusted_codex_path_is_refused(world, monkeypatch):
    home, board_home = world[0], Path(os.environ["BOARD_HOME"])
    _detect(home, "codex")
    binary = home / "bin" / "codex"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o777)
    binary.parent.chmod(0o777)
    monkeypatch.setattr(release, "which", lambda name: str(binary) if name == "codex" else None)
    monkeypatch.setattr("agent_board.install_setup.which", lambda name: str(binary) if name == "codex" else None)
    code, out = _init(answers=("n", "y"), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert not (board_home / "codex-path").exists()
    assert "Wrote the Codex path" not in out.text
    assert "codex" in out.text.lower()


def test_no_found_app_does_not_invite_claude_by_default(world, monkeypatch):
    from agent_board.install_setup import _next_line

    home, repo = world
    paths = Paths()
    binding = {"action": "created", "channel": "shop", "checkout": str(repo), "lead": None}
    nxt = _next_line(paths, binding, (), home, dry_run=False, everything=False)
    assert "Claude Code" not in nxt
    assert "shop" in nxt


def _pty_init(repo, home, *extra, answers=(), interrupt=False, timeout=12):
    env = os.environ.copy()
    for marker in ("BOARD_AS", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT"):
        env.pop(marker, None)
    env["HOME"] = str(home)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    argv = [sys.executable, "-c", "from agent_board.cli import main; raise SystemExit(main())", "init", "--dev", *extra]
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(repo)
        os.execve(sys.executable, argv, env)
        os._exit(127)
    out = b""
    sent = 0
    deadline = time.time() + timeout
    status = None
    replies = [answer.encode() + b"\n" for answer in answers]
    while time.time() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.2)
        if fd in ready:
            try:
                chunk = os.read(fd, 8192)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
            text = out.decode("utf-8", "replace")
            prompts = text.count("[y/N]")
            if interrupt and prompts and sent == 0:
                os.write(fd, b"\x03")
                sent = 1
            while not interrupt and sent < prompts and sent < len(replies):
                os.write(fd, replies[sent])
                sent += 1
        waited_pid, waited_status = os.waitpid(pid, os.WNOHANG)
        if waited_pid == pid:
            status = waited_status
            break
    if status is None:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        raise AssertionError(f"init did not finish:\n{out.decode('utf-8', 'replace')}")
    return os.waitstatus_to_exitcode(status), out.decode("utf-8", "replace")


def _commit_gate(repo):
    subprocess.run(["git", "-C", str(repo), "add", "-f", ".board/gate.conf", "skills/agent-board/scripts/gate.sh",
                    ".github/workflows/agent-board-gate.yml"], check=True, timeout=5)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Board Test", "-c", "user.email=board@test",
                    "commit", "-qm", "Add the Agent Board gate"], check=True, timeout=5)


def test_terminal_dry_run_prints_the_whole_preview(world, monkeypatch):
    home, repo = world
    _detect(home, "claude")
    code, text = _pty_init(repo, home, "--dry-run", "--no-attach")
    assert code == 0
    assert "Would create" in text
    assert "Would ask: Add the board tools to Claude Code? [y/N]" in text
    assert "Nothing was asked or changed." in text
    assert text.rstrip().endswith("Next: board init")
    assert not (repo / ".board/gate.conf").exists()


def test_a_terminal_question_is_printed_once(world, monkeypatch):
    home, repo = world
    _detect(home, "claude")
    code, text = _pty_init(repo, home, "--no-attach", answers=("n",))
    assert code == 0
    assert text.count("Add the board tools to Claude Code? [y/N]") == 1
    assert "Board tools for Claude Code stay off." in text
    assert text.rstrip().splitlines()[-1].startswith("Next:")


def test_next_after_the_commit_is_a_real_attach_command(world, monkeypatch):
    home, repo = world
    _detect(home, "claude")
    _init(terminal=False, monkeypatch=monkeypatch)
    _commit_gate(repo)
    code, out = _init(terminal=False, monkeypatch=monkeypatch)
    assert code == 0
    nxt = _next_lines(out.text)
    assert len(nxt) == 1
    assert "<channel>" not in nxt[0]
    assert "<branch>" not in nxt[0]
    assert f"--channel {repo.name}" in nxt[0]
    assert "--create-branch" in nxt[0]


def test_a_failed_write_keeps_an_older_backup(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    real = home / "dotfiles"
    real.mkdir()
    (real / ".claude.json").write_text("{}\n")
    older = real / ".claude.json.agent-board-backup"
    older.write_text("older-backup\n")
    os.chmod(older, 0o600)
    (home / ".claude.json").symlink_to(real / ".claude.json")

    def fail_write(_before, _data):
        raise OSError("disk full")

    monkeypatch.setattr(install_mcp, "_write_checked", fail_write)
    code, out = _init(answers=("y",), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert older.read_text() == "older-backup\n"
    assert (home / ".claude.json").is_symlink()
    assert (real / ".claude.json").read_text() == "{}\n"


def test_a_short_backup_write_does_not_change_the_settings(world, monkeypatch):
    home, _ = world
    _detect(home, "claude")
    original = '{"keep": true, "pad": "' + ("x" * 200) + '"}\n'
    (home / ".claude.json").write_text(original)
    real_write = os.write

    def short_write(fd, data):
        if len(data) > 8:
            return real_write(fd, data[:8])
        return real_write(fd, data)

    monkeypatch.setattr(os, "write", short_write)
    code, out = _init(answers=("y",), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert (home / ".claude.json").read_text() == original
    backup = home / ".claude.json.agent-board-backup"
    if backup.exists():
        assert backup.read_bytes() == original.encode()


def test_codex_wake_saves_the_path_on_PATH(world, monkeypatch):
    home, board_home = world[0], Path(os.environ["BOARD_HOME"])
    _detect(home, "codex")
    real = home / "lib" / "codex.js"
    real.parent.mkdir()
    real.write_text("#!/bin/sh\n")
    real.chmod(0o755)
    link = home / "bin" / "codex"
    link.parent.mkdir()
    link.symlink_to(real)
    monkeypatch.setattr(release, "which", lambda name: str(link) if name == "codex" else None)
    monkeypatch.setattr("agent_board.install_setup.which", lambda name: str(link) if name == "codex" else None)
    code, out = _init(answers=("n", "y"), terminal=True, monkeypatch=monkeypatch)
    assert code == 0
    assert f"Codex found at {link}" in out.text
    assert str(real) not in out.text
    assert (board_home / "codex-path").read_text() == f"{link}\n"


def test_ctrl_c_stops_and_ends_with_next(world, monkeypatch):
    home, repo = world
    _detect(home, "claude")
    code, text = _pty_init(repo, home, "--no-attach", interrupt=True)
    assert "Add the board tools to Claude Code? [y/N]" in text
    assert text.rstrip().endswith("Next: board init")
    assert "Board tools for Claude Code stay off." not in text

