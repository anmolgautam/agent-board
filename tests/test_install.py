import os
from pathlib import Path

import pytest

from agent_board import release
from agent_board.errors import NotGitRoot
from agent_board.install import init_repository, install_skills


_TOOL_DIRS = (
    ".claude/skills", ".codex/skills", ".config/opencode/skills", ".cursor/skills",
)


@pytest.fixture
def installation(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(release, "which", lambda _executable: None)
    monkeypatch.setattr(release, "_SYSTEM_APPS", tmp_path / "Applications")
    source = tmp_path / "site-packages/agent_board/skill"
    (source / "scripts").mkdir(parents=True)
    (source / "SKILL.md").write_text("# Agent Board\n")
    gate = Path(__file__).resolve().parents[1] / "skills/agent-board/scripts/gate.sh"
    (source / "scripts/gate.sh").write_bytes(gate.read_bytes())
    monkeypatch.setattr(release, "packaged_skill", lambda: source)
    return home, source


def test_init_fresh_git_repo_and_rerun(git_root, installation):
    home, _ = installation
    checkout_subdir = git_root / "src"
    checkout_subdir.mkdir()
    first = init_repository(checkout_subdir)

    config = git_root / ".board/gate.conf"
    script = git_root / "skills/agent-board/scripts/gate.sh"
    workflow = git_root / ".github/workflows/agent-board-gate.yml"
    assert config.is_file()
    assert os.access(script, os.X_OK)
    assert 'git show "$BASE_SHA:$script"' in workflow.read_text()
    assert '--rules-only' in workflow.read_text()
    assert first.invitation == ""
    assert "git add -f" not in first.text()

    files = (config, script, workflow)
    fingerprints = {path: path.stat().st_ino for path in files}
    second = init_repository(git_root)
    assert {path: path.stat().st_ino for path in files} == fingerprints
    assert {change.action for change in first.changes} == {"created"}
    assert {change.action for change in second.changes} == {"kept"}
    assert not list(home.iterdir())


@pytest.mark.parametrize("install_ci", [True, False])
def test_init_prints_force_add_command_for_ignored_policy(git_root, installation, install_ci):
    from shlex import split

    from agent_board.store_repo import git

    exclude = git_root / ".git/info/exclude"
    with exclude.open("a") as stream:
        stream.write("\n.board/\n")

    result = init_repository(git_root, install_ci=install_ci)
    workflow = ".github/workflows/agent-board-gate.yml"
    expected = "git add -f .board/gate.conf"
    if install_ci:
        expected += f" {workflow}"
    assert result.text().splitlines().count(expected) == 1

    git(git_root, "add", ".")
    assert ".board/gate.conf" not in git(git_root, "ls-files").splitlines()
    git(git_root, *split(expected)[1:])
    staged = git(git_root, "ls-files").splitlines()
    assert ".board/gate.conf" in staged
    assert "skills/agent-board/scripts/gate.sh" in staged
    assert (workflow in staged) is install_ci


def test_init_preserves_existing_project_files(git_root, installation):
    config = git_root / ".board/gate.conf"
    config.parent.mkdir()
    config.write_bytes(b"# custom policy\n")
    workflow = git_root / ".github/workflows/agent-board-gate.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_bytes(b"# custom workflow\n")

    init_repository(git_root)
    assert config.read_bytes() == b"# custom policy\n"
    assert workflow.read_bytes() == b"# custom workflow\n"


def test_init_ci_can_be_declined(git_root, installation):
    init_repository(git_root, install_ci=False)
    assert (git_root / ".board/gate.conf").is_file()
    assert not (git_root / ".github").exists()


@pytest.mark.parametrize("tool_dir", _TOOL_DIRS)
def test_init_places_skill_only_for_present_tool(tool_dir, git_root, installation):
    home, source = installation
    (home / tool_dir).mkdir(parents=True)

    init_repository(git_root)
    link = home / tool_dir / "agent-board"
    assert link.is_symlink()
    assert link.resolve(strict=True) == source
    for absent in set(_TOOL_DIRS) - {tool_dir}:
        assert not (home / absent).exists()


def test_opencode_uses_absolute_xdg_config_location(git_root, installation, tmp_path, monkeypatch):
    _, source = installation
    configuration = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(configuration))
    skills = configuration / "opencode/skills"
    skills.mkdir(parents=True)
    init_repository(git_root)
    assert (skills / "agent-board").resolve(strict=True) == source


def test_skill_install_repairs_old_links_and_keeps_local_directories(installation):
    home, source = installation
    broken, old, custom, already = [home / tool / "agent-board" for tool in _TOOL_DIRS]
    for entry in (broken, old, custom, already):
        entry.parent.mkdir(parents=True)
    broken.symlink_to(home / "missing")
    old.symlink_to(home)
    custom.mkdir()
    (custom / "SKILL.md").write_text("# Local skill\n")
    already.symlink_to(source)
    inode = already.lstat().st_ino

    changes = {change.path: change.action for change in install_skills()}
    assert changes == {broken: "updated", old: "updated", custom: "kept", already: "kept"}
    assert broken.resolve(strict=True) == old.resolve(strict=True) == source
    assert (custom / "SKILL.md").read_text() == "# Local skill\n"
    assert already.lstat().st_ino == inode


def test_init_dry_run_does_not_create_files_directories_or_links(git_root, installation):
    home, _ = installation
    tool = home / ".claude"
    tool.mkdir()
    old = home / ".codex/skills/agent-board"
    old.parent.mkdir(parents=True)
    old_target = home / "missing"
    old.symlink_to(old_target)
    report = init_repository(git_root, dry_run=True, force=True)
    assert {change.action for change in report.changes} == {"would create", "would update"}
    assert {path.name for path in git_root.iterdir()} == {".git"}
    assert list(tool.iterdir()) == []
    assert old.readlink() == old_target


def test_init_requires_git_checkout(tmp_path, installation):
    with pytest.raises(NotGitRoot):
        init_repository(tmp_path)


def test_init_rejects_project_directory_symlink_outside_checkout(git_root, tmp_path, installation):
    from agent_board.install import UnsafeInstallPath

    elsewhere = tmp_path / "outside"
    elsewhere.mkdir()
    (git_root / ".board").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(UnsafeInstallPath):
        init_repository(git_root)
    assert list(elsewhere.iterdir()) == []


def test_editable_links_require_opt_in(git_root, installation, monkeypatch):
    home, tracked = installation
    checkout_skill = tracked.parent / "checkout-skill"
    checkout_skill.symlink_to(tracked, target_is_directory=True)
    monkeypatch.setattr(release, "packaged_skill", lambda: checkout_skill)
    tool = home / ".codex"
    (tool / "skills").mkdir(parents=True)
    link = tool / "skills/agent-board"

    plan = init_repository(git_root)
    assert (git_root / ".board/gate.conf").is_file()
    assert "python -m pip install ." in plan.text()
    assert not link.is_symlink()

    opted_in = init_repository(git_root, dev=True)
    assert link.readlink() == checkout_skill
    assert "follow the working tree" in opted_in.text()
    status = release.check_release(None)
    assert status.stale_skills == ()
    assert status.dev_skills == (link,)
    assert "dev checkout" in status.warning()

    retained = init_repository(git_root)
    assert link.readlink() == checkout_skill
    assert link.is_symlink()
    assert "The skill is current." in retained.text() and "pip install" not in retained.text()


def test_upgrade_from_a_checkout_says_once_that_the_skill_is_current(installation, monkeypatch, tmp_path):
    from agent_board.install import upgrade_installation
    from agent_board.paths import Paths

    home, tracked = installation
    checkout_skill = tracked.parent / "checkout-skill"
    checkout_skill.symlink_to(tracked, target_is_directory=True)
    monkeypatch.setattr(release, "packaged_skill", lambda: checkout_skill)
    for tool in (".claude", ".codex"):
        (home / tool / "skills").mkdir(parents=True)
        (home / tool / "skills/agent-board").symlink_to(checkout_skill)
    text = upgrade_installation(Paths()).text()
    assert text.splitlines()[0] == "The skill is current." and text.count("current") == 1 and "pip install" not in text
    (home / ".codex/skills/agent-board").unlink()
    (home / ".codex/skills/agent-board").symlink_to(tmp_path)
    text = upgrade_installation(Paths()).text()
    assert "The skill is current." in text and text.count("pip install") == 1


def test_wheel_packs_skill_and_installs_links_inside_site_packages(git_root, tmp_path):
    import shutil
    import subprocess
    import sys
    import zipfile

    project = Path(__file__).resolve().parents[1]
    build = tmp_path / "package-source"
    build.mkdir()
    shutil.copyfile(project / "pyproject.toml", build / "pyproject.toml")
    shutil.copytree(project / "src", build / "src", symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    shutil.copytree(project / "skills", build / "skills", symlinks=True)
    bundle = build / "src/agent_board/web_dist"
    (bundle / "assets/nested").mkdir(parents=True, exist_ok=True)
    (bundle / "package-test.html").write_text("<title>Packaging test</title>")
    (bundle / "assets/nested/package-test.js").write_text("export default 1")
    home = tmp_path / "installer-home"
    (home / ".codex").mkdir(parents=True)
    sandbox = tmp_path / "venv"
    wheels = tmp_path / "wheels"
    stubs = tmp_path / "stub-bin"
    stubs.mkdir()
    (stubs / "codex").write_text("#!/bin/sh\nexit 0\n")
    (stubs / "codex").chmod(0o755)
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), PIP_DISABLE_PIP_VERSION_CHECK="1")
    env["PATH"] = os.pathsep.join((str(stubs), env.get("PATH", os.defpath)))
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", str(wheels), str(build)],
        cwd=tmp_path, env=env, check=True, capture_output=True, text=True, timeout=75,
    )
    wheel, = wheels.glob("agent_board_cli-*.whl")
    expected = [
        path.relative_to(build / "skills/agent-board")
        for path in (build / "skills/agent-board").rglob("*") if path.is_file()
    ]
    with zipfile.ZipFile(wheel) as archive:
        for asset in bundle.rglob("*"):
            if asset.is_file():
                assert archive.read(asset.relative_to(build / "src").as_posix()) == asset.read_bytes()
        for path in expected:
            assert archive.read(f"agent_board/skill/{path.as_posix()}") == (build / "skills/agent-board" / path).read_bytes()

    subprocess.run([sys.executable, "-m", "venv", str(sandbox)], check=True, timeout=35)
    python = sandbox / "bin/python"
    subprocess.run(
        [str(python), "-m", "pip", "install", str(wheel)], cwd=git_root, env=env,
        check=True, capture_output=True, text=True, timeout=75,
    )
    board = sandbox / "bin/board"

    def invoke(*args, cwd=git_root):
        result = subprocess.run(
            [str(board), *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    assert "Would create" in invoke("init", "--dry-run")
    assert {path.name for path in git_root.iterdir()} == {".git"}
    assert not (home / ".codex/skills").exists()
    assert "Next:" in invoke("init")
    link = home / ".codex/skills/agent-board"
    installed = link.resolve(strict=True)
    assert "site-packages" in installed.parts
    assert installed.is_relative_to(sandbox)
    assert installed.joinpath("SKILL.md").read_bytes() == (build / "skills/agent-board/SKILL.md").read_bytes()

    relative = "skills/agent-board/scripts/gate.sh"
    gate = build / relative
    packaged_bytes = gate.read_bytes()
    git = ["git", "-C", str(build), "-c", "user.name=Board Test", "-c", "user.email=board-test@example.invalid"]
    for args in (["init", "-q"], ["add", "--", relative, "src/agent_board/skill"], ["commit", "-qm", "Track the gate"]):
        subprocess.run([*git, *args], env=env, check=True, timeout=5)

    def check_source_gate(*, editable):
        for edited in (False, True):
            content = packaged_bytes + (b"# local edit\n" if edited else b"")
            gate.write_bytes(content)
            for flags in (["--dry-run"], []):
                lines = invoke("uninstall", *flags, cwd=build).splitlines()
                row, = [line for line in lines if line.startswith(relative)]
                assert ("matches what init writes now" if editable or not edited else "changed since init") in row
                assert row.endswith(f"git rm -- {relative}")
                assert gate.read_bytes() == content
        gate.write_bytes(packaged_bytes)

    check_source_gate(editable=False)
    invoke("init")  # Restore the wheel link for the upgrade checks below.
    version_cmd = [str(python), "-c", "from agent_board import build_id; print(build_id())"]
    wheel_id = subprocess.check_output(version_cmd, cwd=git_root, env=env, text=True, timeout=10)
    subprocess.run(
        [str(python), "-m", "pip", "install", "--no-deps", "-e", str(build)], cwd=git_root, env=env,
        check=True, capture_output=True, text=True, timeout=75,
    )
    check_resources = [
        str(python), "-c",
        "from agent_board.release import packaged_skill; print(packaged_skill().resolve(strict=True))",
    ]
    assert Path(subprocess.check_output(check_resources, cwd=git_root, env=env, text=True, timeout=10).strip()) == build / "skills/agent-board"
    assert subprocess.check_output(version_cmd, cwd=git_root, env=env, text=True, timeout=10) == wheel_id
    assert "Server is stopped" in invoke("upgrade")
    assert "python -m pip install ." in invoke("init")
    assert link.readlink() == installed
    assert "follow the working tree" in invoke("upgrade", "--dev")
    assert link.resolve(strict=True) == build / "skills/agent-board"
    check_source_gate(editable=True)


def test_explicit_tool_paths_do_not_discover_real_home(git_root, installation, tmp_path, monkeypatch):
    from agent_board.install import upgrade_installation
    from agent_board.paths import Paths

    home, source = installation
    locations = (home / "test-tool/skills", tmp_path / "separate-tool/skills")
    paths = Paths()

    def unexpected(*_args):
        pytest.fail("Install consulted ambient tool or home discovery")

    monkeypatch.setattr(Path, "home", unexpected)
    monkeypatch.setattr(release, "which", unexpected)
    monkeypatch.setattr(release, "probe_server_build", lambda _paths: None)

    init_repository(git_root, home=home, tool_dirs=locations, dry_run=True)
    assert not any(path.exists() for path in locations)
    init_repository(git_root, home=home, tool_dirs=locations)
    assert all((path / "agent-board").resolve(strict=True) == source for path in locations)
    assert {change.action for change in install_skills(home=home, tool_dirs=locations)} == {"kept"}
    result = upgrade_installation(paths, home=home, tool_dirs=locations)
    assert result.release.stale_skills == ()


@pytest.mark.parametrize(
    "content, expected_code",
    [("A title\n=======\n<<<<<<<< heading\n", 0), ("<<<<<<< HEAD\nconflicting text\n>>>>>>> topic\n", 1)],
)
def test_installed_workflow_runs_gate_rules_from_committed_base(git_root, installation, content, expected_code):
    import subprocess
    from textwrap import dedent

    init_repository(git_root)

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Board Test", "-c", "user.email=board@example.invalid", *args],
            cwd=git_root, text=True, timeout=10,
        ).strip()

    git("add", ".")
    git("commit", "-qm", "Install the gate")
    base = git("rev-parse", "HEAD")
    (git_root / "README.md").write_text(content)
    git("add", "README.md")
    git("commit", "-qm", "Add a readme")
    head = git("rev-parse", "HEAD")
    workflow = (git_root / ".github/workflows/agent-board-gate.yml").read_text()
    job = dedent(workflow.split("run: |\n", 1)[1])
    result = subprocess.run(
        ["bash", "-c", job], env={**os.environ, "BASE_SHA": base, "CANDIDATE_SHA": head}, cwd=git_root,
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == expected_code, result.stdout + result.stderr
    if expected_code:
        assert "FAIL grep:conflict-markers" in result.stdout
    else:
        assert "GATE PASS" in result.stdout


@pytest.mark.parametrize("dry_run", [False, True])
def test_init_prints_copyable_channel_invitation(git_root, installation, dry_run):
    result = init_repository(git_root, dry_run=dry_run)
    assert "channel demo" not in result.text()
    assert "Use the agent-board skill and join the Agent Board channel demo." not in result.text()


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("broken", [False, True])
def test_init_conflict_blocks_entire_install(git_root, installation, dry_run, broken):
    home, _ = installation
    (home / ".claude/skills").mkdir(parents=True)
    link = home / ".codex/skills/agent-board"
    link.parent.mkdir(parents=True)
    target = home / "previous"
    if not broken:
        target.mkdir()
    link.symlink_to(target)
    result = init_repository(git_root, dry_run=dry_run)
    assert result.blocked
    assert str(link) in result.text()
    assert "--force" in result.text()
    assert link.readlink() == target
    assert list((home / ".claude/skills").iterdir()) == []
    assert list(git_root.iterdir()) == [git_root / ".git"]


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("folder", [False, True])
def test_init_keeps_real_skill_files_even_with_force(git_root, installation, force, folder):
    home, _ = installation
    link = home / ".codex/skills/agent-board"
    content = link / "SKILL.md" if folder else link
    content.parent.mkdir(parents=True)
    content.write_text("User content")
    result = init_repository(git_root, force=force)
    assert result.blocked
    assert str(link) in result.text()
    assert not link.is_symlink()
    assert content.read_text() == "User content"
    assert list(git_root.iterdir()) == [git_root / ".git"]


def test_init_cli_force_is_explicit_and_previewed(git_root, installation, monkeypatch, capsys):
    import sys

    from agent_board import cli

    home, source = installation
    link = home / ".codex/skills/agent-board"
    link.parent.mkdir(parents=True)
    target = home / "previous"
    target.mkdir()
    link.symlink_to(target)
    (home / ".claude/skills").mkdir(parents=True)
    other = home / ".claude/skills/agent-board"
    monkeypatch.chdir(git_root)
    monkeypatch.setenv("BOARD_HOME", str(home / "data"))
    monkeypatch.setenv("BOARD_STATE", str(home / "state"))

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["board", "init", *args])
        return cli.main(), capsys.readouterr().out

    code, message = invoke()
    assert code != 0
    assert "Conflict ~/.codex/skills/agent-board. Symlink points elsewhere." in message
    assert message.endswith("\nNext: board init --force --dry-run\n")
    assert not other.exists()
    code, preview = invoke("--force", "--dry-run")
    assert code == 0
    assert "Would ask: Add the board tools to Codex? [y/N]" in preview
    assert f"~/.codex/skills/agent-board: Previous target: {target}." in preview
    assert preview.endswith("\nNext: board init --force\n")
    assert not other.exists()
    assert link.readlink() == target
    code, message = invoke("--force")
    assert code == 0
    assert "Codex: skill on, board tools off." in message
    assert link.resolve() == other.resolve() == source
    assert target.is_dir()
    inode = link.lstat().st_ino
    assert invoke()[0] == 0
    assert link.lstat().st_ino == inode


@pytest.mark.parametrize("config_dir", [".claude", ".codex", ".config/opencode", ".cursor"])
def test_init_detects_existing_config_without_skills(config_dir, git_root, installation):
    home, source = installation
    (home / config_dir).mkdir(parents=True)
    assert install_skills() == ()
    init_repository(git_root)
    assert (home / config_dir / "skills/agent-board").resolve(strict=True) == source


@pytest.mark.parametrize("config_dir", [".claude", ".codex"])
def test_existing_skills_directory_still_gets_a_link(config_dir, git_root, installation):
    home, source = installation
    (home / config_dir / "skills").mkdir(parents=True)
    init_repository(git_root)
    assert (home / config_dir / "skills/agent-board").resolve(strict=True) == source


@pytest.mark.parametrize("tool, skills", [("claude", ".claude/skills"), ("codex", ".codex/skills"), ("cursor", ".cursor/skills")])
def test_link_skills_links_a_tool_detection_skips(git_root, installation, tool, skills):
    home, source = installation
    link = home / skills / "agent-board"

    plan = init_repository(git_root, dry_run=True, link_skills=(tool,))
    assert [change.action for change in plan.changes if change.path == link] == ["would create"]
    assert not (home / skills).exists()

    result = init_repository(git_root, link_skills=(tool,))
    assert [change.action for change in result.changes if change.path == link] == ["created"]
    assert link.resolve(strict=True) == source
    assert "--link-skills" not in result.text()


def test_init_link_skills_from_the_cli(git_root, installation, monkeypatch, capsys):
    from agent_board import cli

    home, source = installation
    monkeypatch.chdir(git_root)

    def run(*arguments):
        monkeypatch.setattr("sys.argv", ["board", "init", *arguments])
        return cli.main()

    assert run("--dry-run", "--link-skills", "codex", "--link-skills", "claude") == 0
    out = capsys.readouterr().out
    assert "Would create" in out
    assert not (home / ".codex").exists()
    assert run("--link-skills", "codex") == 0
    assert (home / ".codex/skills/agent-board").resolve(strict=True) == source
    assert (home / ".claude/skills/agent-board").exists() is False
    with pytest.raises(SystemExit):
        run("--link-skills", "vim")


@pytest.mark.parametrize("arguments", [("init", "--dry-run"), ("init",), ("upgrade",)])
def test_symlinked_skills_parent_refuses_before_writing_links(git_root, installation, monkeypatch, capsys, arguments):
    from agent_board import cli

    home, _ = installation
    shared = home / "dotfiles"
    shared.mkdir()
    (home / ".claude/skills").mkdir(parents=True)
    (home / ".codex").mkdir()
    (home / ".codex/skills").symlink_to(shared)
    monkeypatch.chdir(git_root)
    monkeypatch.setattr("sys.argv", ["board", *arguments])
    assert cli.main() == 3
    captured = capsys.readouterr()
    assert "unsafe_install_path" in captured.err and str(home.parent) not in captured.err
    step = "Next: put a real folder in the place of ~/.codex/skills, then run board init\n"
    assert captured.out == (step if arguments[0] == "init" else "")
    assert list(git_root.iterdir()) == [git_root / ".git"]
    assert list(shared.iterdir()) == list((home / ".claude/skills").iterdir()) == []


@pytest.mark.parametrize("executable,tool", [
    ("codex", "codex"), ("claude", "claude"), ("opencode", "opencode"),
    ("cursor", "cursor"), ("cursor-agent", "cursor"),
])
def test_path_only_detection_requires_config_or_opt_in(git_root, installation, monkeypatch, executable, tool):
    home, source = installation
    monkeypatch.setattr(release, "which", lambda name: executable if name == executable else None)
    preview = init_repository(git_root, dry_run=True)
    row = next(entry for entry in preview.tools if entry.tool == tool)
    assert executable in " ".join(row.evidence)
    assert row.action.startswith("skipped") and f"--link-skills {tool}" in row.action
    init_repository(git_root)
    assert not row.destination.parent.parent.exists()
    linked = init_repository(git_root, link_skills=(tool,))
    assert "linked" in next(entry.action for entry in linked.tools if entry.tool == tool)
    assert row.destination.resolve(strict=True) == source


@pytest.mark.parametrize("tool,bundle", [
    ("claude", "Claude.app"), ("codex", "Codex.app"), ("codex", "ChatGPT.app"),
    ("opencode", "OpenCode.app"), ("cursor", "Cursor.app"), ("cursor", "Grok Build.app"),
])
@pytest.mark.parametrize("user_apps", [False, True])
def test_bundle_only_detects_on_macos(git_root, installation, monkeypatch, tool, bundle, user_apps):
    home, _ = installation
    system_apps = home.parent / "system-apps"
    apps = home / "Applications" if user_apps else system_apps
    (apps / bundle).mkdir(parents=True)
    monkeypatch.setattr(release, "_SYSTEM_APPS", system_apps, raising=False)
    monkeypatch.setattr("sys.platform", "darwin")
    row = next(r for r in init_repository(git_root, dry_run=True).tools if r.tool == tool)
    assert str(apps / bundle) in " ".join(row.evidence) and row.action.startswith("skipped")
    monkeypatch.setattr("sys.platform", "linux")
    row = next(r for r in init_repository(git_root, dry_run=True).tools if r.tool == tool)
    assert not row.evidence


def test_init_json_lists_all_tools_and_xdg_plan(git_root, installation, tmp_path, monkeypatch, capsys):
    import json

    from agent_board import cli

    home, source = installation
    config = tmp_path / "custom-config/opencode"
    config.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    monkeypatch.chdir(git_root)

    def rows(*flags):
        monkeypatch.setattr("sys.argv", ["board", "init", "--json", *flags])
        assert cli.main() == 0
        value = json.loads(capsys.readouterr().out)
        return {row["tool"]: row for row in value["tools"]}

    preview = rows("--dry-run")
    assert set(preview) == set(release.TOOLS)
    row = preview["opencode"]
    destination = config / "skills/agent-board"
    assert row["destination"] == str(destination)
    assert str(config) in " ".join(row["evidence"])
    assert row["action"] == "would create parent and link"
    assert not destination.parent.exists()
    real = rows()["opencode"]
    assert real == {**row, "action": "created parent and linked"}
    assert destination.resolve(strict=True) == source
    assert rows()["opencode"]["action"] == "already correct"
    assert not (home / ".config").exists()


def test_force_preserves_git_tracked_dotfile_link(git_root, installation):
    from agent_board.store_repo import git

    home, _ = installation
    git(home, "init")
    link = home / ".codex/skills/agent-board"
    link.parent.mkdir(parents=True)
    link.symlink_to("my-other-skill")
    git(home, "add", "--", str(link))
    assert init_repository(git_root, force=True).blocked
    assert link.readlink() == Path("my-other-skill")
    link.unlink()
    assert init_repository(git_root, force=True).blocked
    assert not link.is_symlink()


def test_upgrade_only_refreshes_existing_links_including_xdg(git_root, installation, monkeypatch):
    from agent_board.install import uninstall_repository, upgrade_installation
    from agent_board.paths import Paths

    home, source = installation
    xdg = home / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setattr(release, "probe_server_build", lambda _paths: None)
    all_paths = release.all_skill_locations()
    init_repository(git_root, link_skills=release.TOOLS)
    assert all(p.resolve(strict=True) == source for p in all_paths)
    xdg_link = xdg / "opencode/skills/agent-board"
    xdg_link.unlink()
    xdg_link.symlink_to("previous-install")
    cursor_link = home / ".cursor/skills/agent-board"
    cursor_link.unlink()
    upgrade_installation(Paths())
    assert xdg_link.resolve(strict=True) == source
    assert not cursor_link.is_symlink()
    uninstall_repository(git_root)
    assert not any(p.is_symlink() for p in all_paths)


def test_force_rechecks_git_tracking_after_plan(git_root, installation, monkeypatch):
    from agent_board import install
    from agent_board.store_repo import git

    home, _ = installation
    git(home, "init")
    link = home / ".codex/skills/agent-board"
    link.parent.mkdir(parents=True)
    link.symlink_to("foreign-skill")
    original = install._write_new

    def stage_after_plan(*args, **kwargs):
        git(home, "add", str(link))
        return original(*args, **kwargs)

    monkeypatch.setattr(install, "_write_new", stage_after_plan)
    assert init_repository(git_root, force=True).blocked
    assert link.readlink() == Path("foreign-skill")


@pytest.mark.parametrize("config", [".codex", ".config"])
def test_init_refuses_redirected_tool_configuration(git_root, installation, config):
    from agent_board.install import UnsafeInstallPath

    home, _ = installation
    redirected = home.parent / "redirected"
    redirected.mkdir()
    (home / config).symlink_to(redirected, target_is_directory=True)
    with pytest.raises(UnsafeInstallPath):
        init_repository(git_root, link_skills=("codex", "opencode"), force=True)
    assert not list(redirected.iterdir())
    assert not (git_root / ".board").exists()


def test_relative_xdg_falls_back_to_home_config(git_root, installation, monkeypatch):
    home, source = installation
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative-xdg")
    (home / ".config/opencode").mkdir(parents=True)
    rows = init_repository(git_root).tools
    row = next(r for r in rows if r.tool == "opencode")
    assert row.destination == home / ".config/opencode/skills/agent-board"
    assert row.destination.resolve(strict=True) == source
