import os
from pathlib import Path

import pytest

from agent_board import release
from agent_board.install import init_repository, uninstall_repository


@pytest.fixture
def installation(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(release, "which", lambda _executable: None)
    source = tmp_path / "site-packages/agent_board/skill"
    (source / "scripts").mkdir(parents=True)
    (source / "SKILL.md").write_text("# Agent Board\n")
    gate = Path(__file__).resolve().parents[1] / "skills/agent-board/scripts/gate.sh"
    (source / "scripts/gate.sh").write_bytes(gate.read_bytes())
    monkeypatch.setattr(release, "packaged_skill", lambda: source)
    for tool in (".claude/skills", ".codex/skills"):
        (home / tool).mkdir(parents=True)
    return home, source


def _files(root):
    return (
        root / ".board/gate.conf",
        root / "skills/agent-board/scripts/gate.sh",
        root / ".github/workflows/agent-board-gate.yml",
    )


def test_uninstall_removes_what_init_created(git_root, installation):
    home, _ = installation
    init_repository(git_root)
    result = uninstall_repository(git_root)
    assert {change.action for change in result.changes} == {"removed"}
    assert len(result.changes) == 5
    for path in _files(git_root):
        assert not path.exists()
    assert not (git_root / "skills").exists()
    assert not (git_root / ".github").exists()
    assert not (home / ".claude/skills/agent-board").is_symlink()
    assert (home / ".claude/skills").is_dir()
    again = uninstall_repository(git_root)
    assert again.changes == ()


def test_uninstall_leaves_changed_files_and_lists_them(git_root, installation):
    init_repository(git_root)
    config, script, workflow = _files(git_root)
    config.write_text("# custom policy\n")
    result = uninstall_repository(git_root)
    kept = [change for change in result.changes if change.action == "kept"]
    assert [change.path for change in kept] == [config]
    assert config.read_text() == "# custom policy\n"
    assert not script.exists() and not workflow.exists()
    assert str(config) in result.text()


def test_uninstall_never_touches_links_or_directories_pointing_elsewhere(git_root, installation, tmp_path):
    home, _ = installation
    elsewhere = tmp_path / "other-skill"
    elsewhere.mkdir()
    foreign = home / ".claude/skills/agent-board"
    foreign.symlink_to(elsewhere, target_is_directory=True)
    local = home / ".codex/skills/agent-board"
    local.mkdir()
    (local / "SKILL.md").write_text("mine\n")
    result = uninstall_repository(git_root)
    assert foreign.readlink() == elsewhere
    assert (local / "SKILL.md").read_text() == "mine\n"
    assert {change.action for change in result.changes} == {"kept"}
    assert elsewhere.is_dir()


def test_uninstall_finds_links_without_the_tool_present(git_root, installation):
    home, source = installation
    link = home / ".cursor/skills/agent-board"
    link.parent.mkdir(parents=True)
    link.symlink_to(source, target_is_directory=True)
    uninstall_repository(git_root)
    assert not link.is_symlink()
    assert source.is_dir()


def test_uninstall_dry_run_changes_nothing(git_root, installation):
    home, _ = installation
    init_repository(git_root)
    before = sorted(str(p) for p in git_root.rglob("*") if ".git/" not in str(p))
    result = uninstall_repository(git_root, dry_run=True)
    assert {change.action for change in result.changes} == {"would remove"}
    assert before == sorted(str(p) for p in git_root.rglob("*") if ".git/" not in str(p))
    assert (home / ".claude/skills/agent-board").is_symlink()


def test_uninstall_text_explains_service_and_state_removal(git_root, installation, tmp_path):
    from agent_board.paths import Paths

    init_repository(git_root)
    state = tmp_path / "state"
    state.mkdir()
    paths = Paths()
    text = uninstall_repository(git_root).text(paths)
    assert "board down" in text
    assert str(paths.home) in text and str(paths.state) in text
    assert state.is_dir()


def test_uninstall_command_runs_from_the_cli(git_root, installation, monkeypatch, capsys):
    from agent_board import cli

    init_repository(git_root)
    monkeypatch.chdir(git_root)
    monkeypatch.setenv("BOARD_HOME", str(git_root.parent / "board-home"))
    monkeypatch.setenv("BOARD_STATE", str(git_root.parent / "board-state"))

    def run(*arguments):
        monkeypatch.setattr("sys.argv", ["board", *arguments])
        return cli.main()

    assert run("uninstall", "--dry-run") == 0
    assert "Would remove" in capsys.readouterr().out
    assert _files(git_root)[0].is_file()
    assert run("uninstall") == 0
    assert not _files(git_root)[0].exists()


def test_uninstall_does_not_follow_symlinked_project_parents(git_root, installation, tmp_path):
    init_repository(git_root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "agent-board-gate.yml").write_bytes(_files(git_root)[2].read_bytes())
    workflows = git_root / ".github/workflows"
    for item in workflows.iterdir():
        item.unlink()
    workflows.rmdir()
    workflows.symlink_to(outside, target_is_directory=True)
    uninstall_repository(git_root)
    assert (outside / "agent-board-gate.yml").is_file()
    assert os.path.islink(workflows)
