import json
import subprocess
import sys

import pytest

from agent_board import cli, cli_parser, install, install_mcp, release
from agent_board.paths import Paths


class _Output:
    def __init__(self):
        self.payload = None
        self.text = ""

    def show(self, payload, text):
        self.payload, self.text = payload, text


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".claude/skills").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=5)
    source = tmp_path / "pkg/skill"
    (source / "scripts").mkdir(parents=True)
    (source / "SKILL.md").write_text("# Agent Board\n")
    gate = install.Path(__file__).resolve().parents[1] / "skills/agent-board/scripts/gate.sh"
    (source / "scripts/gate.sh").write_bytes(gate.read_bytes())
    monkeypatch.setattr(release, "packaged_skill", lambda: source)
    monkeypatch.setattr(release, "which", lambda _name: None)
    monkeypatch.setattr(release, "_SYSTEM_APPS", tmp_path / "Applications")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "board-home"))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "board-state"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    # These would move the target outside the temporary home.
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.chdir(repo)
    return home, repo


def _init(*extra, mcp=()):
    args = cli_parser.parser().parse_args(["init", "--no-attach", *extra])
    args.mcp = list(mcp)
    out = _Output()
    code = install.execute_cli(args, Paths(), out)
    return code, out


def test_init_without_the_flag_writes_no_mcp_config(world):
    home, _ = world
    code, out = _init()
    assert code == 0 and "mcp" not in out.payload
    assert not (home / ".claude.json").exists()


def test_init_dry_run_previews_and_writes_nothing(world):
    home, _ = world
    (home / ".codex").mkdir()
    code, out = _init("--dry-run", mcp=["claude", "codex"])
    assert code == 0
    assert "would add" in out.text.lower() and '"command": "board"' in out.text
    assert [row["action"] for row in out.payload["mcp"]] == ["would add"] * 2
    assert not (home / ".claude.json").exists() and not (home / ".codex/config.toml").exists()
    _, grok = _init("--dry-run", mcp=["grok"])
    assert [row["action"] for row in grok.payload["mcp"]] == ["skipped"]
    assert not (home / ".cursor").exists()


def test_init_then_uninstall_round_trip(world, capsys, monkeypatch):
    home, _ = world
    (home / ".cursor").mkdir()
    code, out = _init(mcp=["claude", "grok"])
    assert code == 0 and [row["action"] for row in out.payload["mcp"]] == ["added"] * 2
    assert "agent-board" in json.loads((home / ".claude.json").read_text())["mcpServers"]
    assert install_mcp.record_path(Paths().home).exists()
    monkeypatch.setattr(sys, "argv", ["board", "uninstall", "--dry-run"])
    assert cli.main() == 0
    text = capsys.readouterr().out
    assert "MCP claude: Would delete ~/.claude.json. The board created it, and nothing else is in it.\n" in text
    assert "Would remove ~" not in text and "will be deleted" not in text
    assert "agent-board" in json.loads((home / ".claude.json").read_text())["mcpServers"]
    monkeypatch.setattr(sys, "argv", ["board", "uninstall"])
    assert cli.main() == 0
    text = capsys.readouterr().out
    assert "MCP claude: Deleted ~/.claude.json. The board created it, and nothing else was in it.\n" in text and "Removed ~" not in text
    assert not (home / ".claude.json").exists() and not (home / ".cursor/mcp.json").exists()
    assert not install_mcp.record_path(Paths().home).exists()


def _uninstall(monkeypatch, capsys, *options):
    monkeypatch.setattr(sys, "argv", ["board", "uninstall", *options])
    assert cli.main() == 0
    return capsys.readouterr().out


def test_uninstall_does_not_call_the_settings_file_removed(world, capsys, monkeypatch):
    home, _ = world
    (home / ".codex").mkdir()
    before = {home / ".claude.json": '{"theme": "dark"}\n', home / ".codex/config.toml": 'model = "x"\n'}
    for path, text in before.items():
        path.write_text(text)
    _init(mcp=["claude", "codex"])
    for name in ("claude: Would take the board tools out of ~/.claude.json", "codex: Would take the board tools out of ~/.codex/config.toml"):
        assert f"MCP {name}. The rest of the file would stay as it is.\n" in _uninstall(monkeypatch, capsys, "--dry-run")
    rows = json.loads(_uninstall(monkeypatch, capsys, "--dry-run", "--json"))["mcp"]
    assert [(row["action"], row["note"]) for row in rows] == [("would remove", "")] * 2
    assert set(rows[0]) == {"app", "path", "action", "note", "hint", "code", "backup", "state"}
    text = _uninstall(monkeypatch, capsys)
    for name in ("claude: Took the board tools out of ~/.claude.json", "codex: Took the board tools out of ~/.codex/config.toml"):
        assert f"MCP {name}. The rest of the file is unchanged.\n" in text
    assert "Removed ~" not in text and {path: path.read_text() for path in before} == before


def test_uninstall_does_not_call_a_missing_file_kept(world, capsys, monkeypatch):
    home, _ = world
    _init(mcp=["claude"])
    (home / ".claude.json").unlink()
    text = _uninstall(monkeypatch, capsys)
    assert "MCP claude: ~/.claude.json is gone already. Nothing to remove.\n" in text and "Kept ~" not in text


def test_uninstall_does_not_say_that_nothing_was_found_after_taking_the_tools_out(world, capsys, monkeypatch, tmp_path):
    _init(mcp=["claude"])
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(empty)
    monkeypatch.setattr(install, "uninstall_repository", lambda *_, **__: install.UninstallResult((), (), empty))
    assert "Nothing from board init was found." not in _uninstall(monkeypatch, capsys)
    assert "Nothing from board init was found." in _uninstall(monkeypatch, capsys)


def test_uninstall_without_a_record_touches_no_config(world, capsys, monkeypatch):
    home, _ = world
    (home / ".claude.json").write_text('{"mcpServers": {"agent-board": {"command": "mine"}}}')
    monkeypatch.setattr(sys, "argv", ["board", "uninstall"])
    cli.main()
    assert (home / ".claude.json").read_text() == '{"mcpServers": {"agent-board": {"command": "mine"}}}'
    assert "MCP" not in capsys.readouterr().out


def test_init_warns_about_a_shadowing_project_file(world):
    _, repo = world
    (repo / ".mcp.json").write_text('{"mcpServers": {"agent-board": {"command": "z"}}}')
    _, out = _init("--dry-run", mcp=["claude"])
    assert "shadow" in out.text


def test_init_mcp_flag_end_to_end_in_a_temp_home(world, capsys, monkeypatch):
    home, _ = world
    (home / ".cursor").mkdir()
    monkeypatch.setattr(sys, "argv", ["board", "init", "--no-attach", "--mcp", "claude", "--dry-run"])
    assert cli.main() == 0
    out = capsys.readouterr().out
    mcp = [line for line in out.splitlines() if line.startswith("MCP")]
    assert mcp[0].startswith("MCP claude: Would add ~/.claude.json") and not any(str(home) in line for line in mcp)
    assert not (home / ".claude.json").exists()
    monkeypatch.setattr(sys, "argv", ["board", "init", "--no-attach", "--mcp", "claude", "--mcp", "grok"])
    assert cli.main() == 0
    assert (home / ".claude.json").exists() and (home / ".cursor/mcp.json").exists()


def test_init_rejects_an_unknown_mcp_app(world, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["board", "init", "--mcp", "vim"])
    with pytest.raises(SystemExit):
        cli.main()
