import errno
import os
from pathlib import Path
import subprocess

import pytest

from agent_board import cli, install, release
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


def _commit(root, *paths):
    subprocess.run(["git", "-C", str(root), "add", "-f", "--", *paths], check=True, timeout=5)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Board Test", "-c", "user.email=board-test@example.invalid",
         "commit", "-q", "--no-gpg-sign", "-m", "test"],
        check=True, timeout=5,
    )


def _source_checkout(git_root):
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
    return script, package / "skill"


def _uninstall_cli(directory, monkeypatch, capsys, *, dry_run):
    monkeypatch.chdir(directory)
    monkeypatch.setattr("sys.argv", ["board", "uninstall", *(["--dry-run"] if dry_run else [])])
    assert cli.main() == 0
    captured = capsys.readouterr()
    assert not captured.err
    return captured.out.splitlines()


def _listed(lines, relative, *, matches, tracked):
    status = "matches what init writes now" if matches else "changed since init"
    command = "git rm" if tracked else "rm"
    row, = [line for line in lines if str(relative) in line]
    assert row.startswith(str(relative)) and status in row
    assert row.endswith(f"  {command} -- {relative}")


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("edited", [False, True])
def test_uninstall_lists_and_preserves_project_files(git_root, installation, monkeypatch, capsys, dry_run, edited):
    home, source = installation
    init_repository(git_root)
    paths = _files(git_root)
    _commit(git_root, str(paths[0].relative_to(git_root)))
    if edited:
        for path in paths:
            path.write_bytes(b"edited bytes\x00\xff")
    before = {path: path.read_bytes() for path in paths}
    lines = _uninstall_cli(paths[0].parent, monkeypatch, capsys, dry_run=dry_run)
    hint, = [line for line in lines if "checkout root" in line]
    assert hint.startswith("Run these commands from the checkout root")
    assert str(git_root) not in hint
    assert lines[lines.index(hint) + 1].startswith(".board/gate.conf ")
    for path in paths:
        assert path.read_bytes() == before[path]
        _listed(lines, path.relative_to(git_root), matches=not edited, tracked=path == paths[0])
    assert lines[-1] == "Uninstall left these project files in place."
    for tool in (".claude", ".codex"):
        skills = home / tool / "skills"
        assert skills.is_dir()
        link = skills / "agent-board"
        if dry_run:
            assert link.readlink() == source
        else:
            assert not link.is_symlink()


@pytest.mark.parametrize("editable", [False, True], ids=["wheel", "editable"])
@pytest.mark.parametrize("edited", [False, True])
def test_source_checkout_keeps_its_tracked_gate_script(git_root, installation, monkeypatch, capsys, editable, edited):
    script, alias = _source_checkout(git_root)
    if editable:
        monkeypatch.setattr(release, "packaged_skill", lambda: alias)
    if edited:
        with script.open("a") as stream:
            stream.write("# local edit\n")
    content = script.read_bytes()
    for dry_run in (True, False):
        lines = _uninstall_cli(git_root, monkeypatch, capsys, dry_run=dry_run)
        assert script.read_bytes() == content
        _listed(lines, script.relative_to(git_root), matches=editable or not edited, tracked=True)


@pytest.mark.parametrize("missing_git", [True, False], ids=["missing-git", "outside-checkout"])
def test_uninstall_without_git_root(git_root, installation, tmp_path, monkeypatch, capsys, missing_git):
    init_repository(git_root)
    root = tmp_path / "plain-directory"
    root.mkdir()
    for src, dst in zip(_files(git_root), _files(root), strict=True):
        dst.parent.mkdir(parents=True)
        dst.write_bytes(src.read_bytes())
    if missing_git:
        _commit(git_root, ".board/gate.conf")
        root = git_root
        monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    before = {path: path.read_bytes() for path in _files(root)}
    for dry_run in (True, False):
        lines = _uninstall_cli(root, monkeypatch, capsys, dry_run=dry_run)
        for path, expected in before.items():
            assert path.read_bytes() == expected
            _listed(lines, path.relative_to(root), matches=True, tracked=False)


def test_stray_install_record_is_ignored(git_root, installation):
    record = git_root / ".board/installed.json"
    record.parent.mkdir()
    record.write_bytes(b"local notes")
    for dry_run in (True, False):
        init_repository(git_root, dry_run=dry_run)
        assert record.read_bytes() == b"local notes"
        text = uninstall_repository(git_root, dry_run=dry_run).text()
        assert "installed.json" not in text
        assert record.read_bytes() == b"local notes"


def test_uninstall_rechecks_skill_link_before_removal(git_root, installation, tmp_path, monkeypatch):
    home, source = installation
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    ours, swapped, other = (home / name / "skills/agent-board" for name in (".claude", ".codex", ".cursor"))
    other.parent.mkdir(parents=True)
    ours.symlink_to(source)
    swapped.symlink_to(source)
    other.symlink_to(foreign)
    remove = install._remove

    def swap_then_remove(step):
        if swapped.readlink() == source:
            swapped.unlink()
            swapped.symlink_to(foreign)
        return remove(step)

    monkeypatch.setattr(install, "_remove", swap_then_remove)
    result = uninstall_repository(git_root)
    assert not ours.is_symlink()
    assert swapped.readlink() == other.readlink() == foreign
    assert {entry.path for entry in result.changes if entry.action == "kept" and entry.path.name == "agent-board"} == {swapped, other}
    assert "project files" not in result.text()


def test_case_insensitive_wheel_skill_target(git_root, installation):
    home, source = installation
    alias = source.with_name(source.name.upper())
    if not alias.exists() or not alias.samefile(source):
        pytest.skip("requires a case-insensitive filesystem")
    link = home / ".codex/skills/agent-board"
    link.symlink_to(alias)
    assert any(c.path == link and c.action == "would remove" for c in uninstall_repository(git_root, dry_run=True).changes)
    uninstall_repository(git_root)
    assert not link.is_symlink()


@pytest.mark.parametrize("checkout", ["none", "home", "parent"])
def test_uninstall_from_home_removes_owned_links(installation, monkeypatch, capsys, checkout):
    home, source = installation
    if checkout != "none":
        root = home if checkout == "home" else home.parent
        subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=5)
    links = [home / tool / "skills/agent-board" for tool in (".claude", ".codex")]
    for link in links:
        link.symlink_to(source)
    for dry_run in (True, False):
        lines = _uninstall_cli(home, monkeypatch, capsys, dry_run=dry_run)
        action = "Would remove the link" if dry_run else "Removed the link"
        for link in links:
            assert f"{action} {link}" in lines
            assert link.is_symlink() == dry_run


def test_uninstall_outside_checkout_removes_owned_xdg_link(installation, tmp_path, monkeypatch, capsys):
    _, source = installation
    directory = tmp_path / "settings"
    xdg = directory / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    link = xdg / "opencode/skills/agent-board"
    link.parent.mkdir(parents=True)
    link.symlink_to(source)
    _uninstall_cli(directory, monkeypatch, capsys, dry_run=False)
    assert not link.is_symlink()


def test_uninstall_keeps_tool_link_inside_project(git_root, installation, monkeypatch, capsys):
    _, source = installation
    monkeypatch.setenv("XDG_CONFIG_HOME", str(git_root / "config"))
    link = git_root / "config/opencode/skills/agent-board"
    link.parent.mkdir(parents=True)
    link.symlink_to(source)
    for dry_run in (True, False):
        lines = _uninstall_cli(git_root, monkeypatch, capsys, dry_run=dry_run)
        assert link.readlink() == source
        assert f"Kept {link}. Skill link is inside the project." in lines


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


def test_uninstall_lists_through_a_symlinked_project_parent(git_root, installation):
    init_repository(git_root)
    config, script, workflow = _files(git_root)
    relocated = git_root / "ci/workflows"
    relocated.mkdir(parents=True)
    (relocated / workflow.name).write_bytes(workflow.read_bytes())
    workflow.unlink()
    workflow.parent.rmdir()
    workflow.parent.symlink_to(relocated, target_is_directory=True)
    for dry_run in (True, False):
        result = uninstall_repository(git_root, dry_run=dry_run)
        _listed(result.text().splitlines(), workflow.relative_to(git_root), matches=True, tracked=False)
    assert (relocated / workflow.name).is_file()
    assert config.is_file() and script.is_file()


@pytest.mark.parametrize("tracked", [False, True])
def test_uninstall_omits_command_for_external_parent(git_root, installation, tmp_path, monkeypatch, capsys, tracked):
    init_repository(git_root)
    config, _, workflow = _files(git_root)
    relative = workflow.relative_to(git_root)
    if tracked:
        _commit(git_root, str(relative))
    shared = tmp_path / "shared-workflows"
    workflow.parent.rename(shared)
    workflow.parent.symlink_to(shared)
    content = (shared / workflow.name).read_bytes()
    for dry_run in (True, False):
        lines = _uninstall_cli(git_root, monkeypatch, capsys, dry_run=dry_run)
        row, = [line for line in lines if str(relative) in line]
        assert row.startswith(str(relative)) and "outside this checkout" in row
        assert "rm --" not in row and str(tmp_path) not in row
        assert (shared / workflow.name).read_bytes() == content
        _listed(lines, config.relative_to(git_root), matches=True, tracked=False)


@pytest.mark.parametrize("location", ["tracked", "untracked", "outside"])
def test_uninstall_lists_unreadable_gate_config(git_root, installation, tmp_path, monkeypatch, capsys, location):
    home, _ = installation
    init_repository(git_root)
    config, script, _ = _files(git_root)
    relative = config.relative_to(git_root)
    if location == "tracked":
        _commit(git_root, str(relative))
    elif location == "outside":
        shared = tmp_path / "shared-board"
        config.parent.rename(shared)
        config.parent.symlink_to(shared)
    content = config.read_bytes()
    real_open = os.open

    def deny_config(path, *args, **kwargs):
        if path == config:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny_config)
    link = home / ".claude/skills/agent-board"
    for dry_run in (True, False):
        lines = _uninstall_cli(git_root, monkeypatch, capsys, dry_run=dry_run)
        row, = [line for line in lines if str(relative) in line]
        assert row.startswith(str(relative)) and "could not compare" in row
        if location == "outside":
            assert "outside this checkout" in row and "rm --" not in row
        else:
            command = "git rm" if location == "tracked" else "rm"
            assert row.endswith(f"  {command} -- {relative}")
        assert config.read_bytes() == content
        _listed(lines, script.relative_to(git_root), matches=True, tracked=False)
        assert link.is_symlink() == dry_run


def test_uninstall_refuses_a_symlinked_skills_parent(git_root, installation, tmp_path):
    home, source = installation
    init_repository(git_root)
    shared = tmp_path / "shared-skills"
    shared.mkdir()
    (shared / "agent-board").symlink_to(source, target_is_directory=True)
    skills = home / ".codex/skills"
    (skills / "agent-board").unlink()
    skills.rmdir()
    skills.symlink_to(shared, target_is_directory=True)
    for dry_run in (True, False):
        with pytest.raises(UnsafeInstallPath):
            uninstall_repository(git_root, dry_run=dry_run)
    assert (shared / "agent-board").is_symlink()
    assert _files(git_root)[0].is_file()
    assert (home / ".claude/skills/agent-board").is_symlink()


def test_symlinked_skills_parent_without_a_skill_does_not_block(git_root, installation, tmp_path):
    home, _ = installation
    shared = tmp_path / "shared-skills"
    shared.mkdir()
    init_repository(git_root)
    (home / ".cursor").mkdir()
    (home / ".cursor/skills").symlink_to(shared, target_is_directory=True)
    uninstall_repository(git_root)
    assert _files(git_root)[0].exists()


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


def test_init_writes_no_install_record(git_root, installation):
    init_repository(git_root)
    assert not (git_root / ".board/installed.json").exists()


@pytest.mark.parametrize("loop", [True, False], ids=["loop", "permission-denied"])
def test_unresolvable_target_keeps_only_the_foreign_link(git_root, installation, monkeypatch, capsys, loop):
    home, source = installation
    ours = home / ".claude/skills/agent-board"
    ours.symlink_to(source)
    foreign = home / ".codex/skills/agent-board"
    target = foreign.name if loop else "private-skill"
    foreign.symlink_to(target)
    if not loop:
        stat = os.stat

        def deny_target(path, *args, **kwargs):
            if path == target and kwargs.get("dir_fd") is not None:
                raise PermissionError(errno.EACCES, "Permission denied")
            return stat(path, *args, **kwargs)

        monkeypatch.setattr(os, "stat", deny_target)
    for dry_run in (True, False):
        lines = _uninstall_cli(git_root, monkeypatch, capsys, dry_run=dry_run)
        assert f"Kept {foreign}. Link points elsewhere." in lines
        assert foreign.readlink() == Path(target)
        assert ours.is_symlink() == dry_run


def test_uninstall_lists_only_project_files(git_root, installation):
    config, _, _ = _files(git_root)
    config.mkdir(parents=True)
    (config / "keep").write_bytes(b"local notes")
    result = uninstall_repository(git_root)
    assert str(config.relative_to(git_root)) not in result.text()
    assert "project files" not in result.text() and "checkout root" not in result.text()
    assert (config / "keep").read_bytes() == b"local notes"


def test_uninstall_keeps_link_when_readlink_is_denied(git_root, installation, monkeypatch, capsys):
    home, source = installation
    ours = home / ".claude/skills/agent-board"
    foreign = home / ".codex/skills/agent-board"
    ours.symlink_to(source)
    foreign.symlink_to("other-skill")
    parent = foreign.parent.stat()
    real_readlink = os.readlink

    def deny_foreign_link(path, *, dir_fd=None):
        if dir_fd is not None and path == foreign.name and os.path.samestat(os.fstat(dir_fd), parent):
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_readlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "readlink", deny_foreign_link)
    for dry_run in (True, False):
        lines = _uninstall_cli(git_root, monkeypatch, capsys, dry_run=dry_run)
        assert f"Kept {foreign}. Link points elsewhere." in lines
        assert foreign.readlink() == Path("other-skill")
        assert ours.is_symlink() == dry_run


def test_uninstall_preserves_indexed_skill_and_lists_retained_parent(git_root, installation):
    home, source = installation
    subprocess.run(["git", "init", "-q", str(home)], check=True, timeout=5)
    tracked = home / ".claude/skills/agent-board"
    untracked = home / ".codex/skills/agent-board"
    tracked.symlink_to(source)
    untracked.symlink_to(source)
    _commit(home, ".claude")
    for dry in (True, False):
        result = uninstall_repository(git_root, dry_run=dry)
        assert tracked.readlink() == source
        assert untracked.is_symlink() == dry
        assert any(c.path == tracked and "track" in c.note.lower() for c in result.skill_links)
        assert any(c.path == untracked.parent and c.action == "kept" for c in result.skill_links)


def test_uninstall_rechecks_index_when_link_is_staged_after_planning(git_root, installation, monkeypatch):
    from agent_board.store_repo import git

    home, source = installation
    git(home, "init")
    link = home / ".codex/skills/agent-board"
    link.symlink_to(source)
    remove = install._remove

    def stage_then_remove(step):
        git(home, "add", str(link))
        return remove(step)

    monkeypatch.setattr(install, "_remove", stage_then_remove)
    result = uninstall_repository(git_root)
    assert link.readlink() == source
    assert any(row.path == link and "track" in row.note.lower() for row in result.skill_links)
