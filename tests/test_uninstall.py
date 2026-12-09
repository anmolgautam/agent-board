import json
import os
from pathlib import Path
import subprocess

import pytest

from agent_board import release
from agent_board.errors import NotGitRoot
from agent_board.install import UnsafeInstallPath, init_repository, uninstall_repository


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
    assert len(result.changes) == 6
    assert not (git_root / ".board").exists()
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


def test_uninstall_text_explains_service_and_state_removal(git_root, installation):
    from agent_board.paths import Paths

    init_repository(git_root)
    paths = Paths()
    sentinels = []
    for directory in (paths.home, paths.state):
        directory.mkdir(parents=True, exist_ok=True)
        sentinel = directory / "sentinel"
        sentinel.write_text(f"keep {directory.name}\n")
        sentinels.append((sentinel, sentinel.read_text()))
    text = uninstall_repository(git_root).text(paths)
    assert "board down" in text
    assert str(paths.home) in text and str(paths.state) in text
    for sentinel, content in sentinels:
        assert sentinel.read_text() == content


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




def _record(root):
    return json.loads((root / ".board/installed.json").read_text())


def _commit(root, *paths):
    subprocess.run(["git", "-C", str(root), "add", "-f", "--", *paths], check=True, timeout=5)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Board Test", "-c", "user.email=board-test@example.invalid",
         "commit", "-q", "--no-gpg-sign", "-m", "test"],
        check=True, timeout=5,
    )


def _source_checkout(git_root, monkeypatch):
    """Lay out a checkout like the Agent Board source, with the package skill linked to skills/."""
    gate = Path(__file__).resolve().parents[1] / "skills/agent-board/scripts/gate.sh"
    script = git_root / "skills/agent-board/scripts/gate.sh"
    script.parent.mkdir(parents=True)
    script.write_bytes(gate.read_bytes())
    script.chmod(0o755)
    (git_root / "skills/agent-board/SKILL.md").write_text("# Agent Board\n")
    package = git_root / "src/agent_board"
    package.mkdir(parents=True)
    (package / "skill").symlink_to("../../skills/agent-board", target_is_directory=True)
    _commit(git_root, "skills", "src")
    monkeypatch.setattr(release, "packaged_skill", (package / "skill").absolute)
    return script


@pytest.mark.parametrize("edited", [False, True])
def test_source_checkout_keeps_its_tracked_gate_script(git_root, installation, monkeypatch, edited):
    script = _source_checkout(git_root, monkeypatch)
    if edited:
        with script.open("a") as stream:
            stream.write("# local edit\n")
    content = script.read_bytes()
    for dry_run in (True, False):
        result = uninstall_repository(git_root, dry_run=dry_run)
        assert script.read_bytes() == content
        assert all(change.path != script or change.action == "kept" for change in result.changes)


def test_source_checkout_init_then_uninstall_keeps_its_gate_script(git_root, installation, monkeypatch):
    script = _source_checkout(git_root, monkeypatch)
    content = script.read_bytes()
    init_repository(git_root)
    assert "skills/agent-board/scripts/gate.sh" not in {entry["path"] for entry in _record(git_root)["created"]}
    uninstall_repository(git_root)
    assert script.read_bytes() == content
    assert not (git_root / ".board/gate.conf").exists()


def test_uninstall_keeps_files_and_directories_that_existed_before_init(git_root, installation):
    from importlib.resources import files

    workflow = _files(git_root)[2]
    workflow.parent.mkdir(parents=True)
    workflow.write_bytes(files("agent_board").joinpath("templates/gate-rules.yml").read_bytes())
    (git_root / ".board").mkdir()
    init_repository(git_root, install_ci=False)
    uninstall_repository(git_root)
    assert workflow.is_file()
    assert (git_root / ".board").is_dir()
    assert not (git_root / ".board/gate.conf").exists()
    assert not (git_root / ".board/installed.json").exists()
    assert not (git_root / "skills").exists()


def test_uninstall_removes_unchanged_files_after_a_package_upgrade(git_root, installation):
    _, source = installation
    init_repository(git_root)
    with (source / "scripts/gate.sh").open("a") as stream:
        stream.write("# newer release\n")
    result = uninstall_repository(git_root)
    assert not _files(git_root)[1].exists()
    assert {change.action for change in result.changes} == {"removed"}


def test_init_records_only_what_it_created_and_keeps_entries_on_rerun(git_root, installation):
    import hashlib

    workflow = _files(git_root)[2]
    workflow.parent.mkdir(parents=True)
    workflow.write_text("# my own workflow\n")
    init_repository(git_root)
    first = _record(git_root)
    paths = [entry["path"] for entry in first["created"]]
    assert first["schema"] == 1
    assert paths == [
        ".board", ".board/gate.conf",
        "skills", "skills/agent-board", "skills/agent-board/scripts", "skills/agent-board/scripts/gate.sh",
    ]
    script = next(entry for entry in first["created"] if entry["path"].endswith("gate.sh"))
    assert script["kind"] == "file" and script["mode"] == 0o755
    assert script["sha256"] == hashlib.sha256(_files(git_root)[1].read_bytes()).hexdigest()
    init_repository(git_root)
    assert _record(git_root) == first
    workflow.unlink()
    init_repository(git_root)
    assert [entry["path"] for entry in _record(git_root)["created"]] == [*paths, ".github/workflows/agent-board-gate.yml"]
    workflow.write_text("# my own workflow\n")
    result = uninstall_repository(git_root)
    assert workflow.read_text() == "# my own workflow\n"
    assert any(change.path == workflow and change.action == "kept" for change in result.changes)


def test_init_dry_run_writes_no_record(git_root, installation):
    init_repository(git_root, dry_run=True)
    assert not (git_root / ".board").exists()


def _legacy_install(git_root):
    init_repository(git_root)
    (git_root / ".board/installed.json").unlink(missing_ok=True)


def test_legacy_uninstall_removes_matching_untracked_and_clean_tracked_files(git_root, installation):
    _legacy_install(git_root)
    config, script, workflow = _files(git_root)
    _commit(git_root, ".board/gate.conf")
    result = uninstall_repository(git_root)
    assert {change.action for change in result.changes} == {"removed"}
    assert not config.exists() and not script.exists() and not workflow.exists()
    for directory in (".board", "skills/agent-board/scripts", ".github/workflows"):
        assert (git_root / directory).is_dir()


def test_legacy_uninstall_keeps_a_modified_tracked_file_that_matches_the_template(git_root, installation):
    _legacy_install(git_root)
    config = _files(git_root)[0]
    template = config.read_bytes()
    config.write_text("# committed policy\n")
    _commit(git_root, ".board/gate.conf")
    config.write_bytes(template)
    result = uninstall_repository(git_root)
    assert config.read_bytes() == template
    assert [change.path for change in result.changes if change.action == "kept"] == [config]


def test_legacy_uninstall_keeps_files_when_git_cannot_confirm(git_root, installation, monkeypatch):
    from agent_board import install

    _legacy_install(git_root)
    real = install.git

    def no_status(root, *args, **kwargs):
        if args[0] == "status":
            raise NotGitRoot()
        return real(root, *args, **kwargs)

    monkeypatch.setattr(install, "git", no_status)
    result = uninstall_repository(git_root)
    assert all(path.is_file() for path in _files(git_root))
    assert {change.action for change in result.changes if change.path in _files(git_root)} == {"kept"}


@pytest.mark.parametrize("content", [b"not json", b'{"schema": 1, "created": [{"path": "src/main.py", "kind": "file", "sha256": "' + b"0" * 64 + b'", "mode": 420}]}'])
def test_unreadable_record_is_kept_and_names_no_other_file(git_root, installation, content):
    other = git_root / "src/main.py"
    other.parent.mkdir()
    other.write_text("print('hello')\n")
    _legacy_install(git_root)
    record = git_root / ".board/installed.json"
    record.write_bytes(content)
    result = uninstall_repository(git_root)
    assert record.read_bytes() == content
    assert other.read_text() == "print('hello')\n"
    assert any(change.path == record and change.action == "kept" for change in result.changes)
    assert not _files(git_root)[0].exists()


def test_uninstall_refuses_a_symlinked_project_parent(git_root, installation):
    init_repository(git_root)
    config, script, workflow = _files(git_root)
    relocated = git_root / "ci/workflows"
    relocated.mkdir(parents=True)
    (relocated / workflow.name).write_bytes(workflow.read_bytes())
    workflow.unlink()
    workflow.parent.rmdir()
    workflow.parent.symlink_to(relocated, target_is_directory=True)
    for dry_run in (True, False):
        with pytest.raises(UnsafeInstallPath):
            uninstall_repository(git_root, dry_run=dry_run)
    assert (relocated / workflow.name).is_file()
    assert config.is_file() and script.is_file()


def test_uninstall_refuses_a_symlinked_skills_parent(git_root, installation, tmp_path):
    home, source = installation
    init_repository(git_root)
    shared = tmp_path / "shared-skills"
    shared.mkdir()
    (shared / "agent-board").symlink_to(source, target_is_directory=True)
    claude = home / ".claude/skills"
    (claude / "agent-board").unlink()
    claude.rmdir()
    claude.symlink_to(shared, target_is_directory=True)
    for dry_run in (True, False):
        with pytest.raises(UnsafeInstallPath):
            uninstall_repository(git_root, dry_run=dry_run)
    assert (shared / "agent-board").is_symlink()
    assert _files(git_root)[0].is_file()
    assert (home / ".codex/skills/agent-board").is_symlink()


def test_symlinked_skills_parent_without_a_skill_does_not_block(git_root, installation, tmp_path):
    home, _ = installation
    shared = tmp_path / "shared-skills"
    shared.mkdir()
    init_repository(git_root)
    (home / ".cursor").mkdir()
    (home / ".cursor/skills").symlink_to(shared, target_is_directory=True)
    uninstall_repository(git_root)
    assert not _files(git_root)[0].exists()


def test_cli_maps_a_path_loop_to_unsafe_install_path(git_root, installation, monkeypatch, capsys, tmp_path):
    from agent_board import cli

    init_repository(git_root)
    config, _, workflow = _files(git_root)
    workflow.unlink()
    workflow.parent.rmdir()
    workflow.parent.symlink_to("workflows", target_is_directory=True)
    monkeypatch.chdir(git_root)
    for arguments in (["uninstall", "--dry-run"], ["uninstall"]):
        monkeypatch.setattr("sys.argv", ["board", *arguments])
        assert cli.main() == 3
        captured = capsys.readouterr()
        assert "unsafe_install_path" in captured.err
        assert str(tmp_path) not in captured.err and str(tmp_path) not in captured.out
        assert config.is_file()
