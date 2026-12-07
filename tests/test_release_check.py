from pathlib import Path

import pytest

import agent_board
from agent_board import client, release
from agent_board.paths import Paths
from helpers_server import http_board as http_board


@pytest.fixture
def installed_skill(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(release, "which", lambda _executable: None)
    source = tmp_path / "site-packages/agent_board/skill"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("# Agent Board\n")
    monkeypatch.setattr(release, "packaged_skill", lambda: source)
    return home, source


def test_release_check_identifies_stale_and_copied_skills(installed_skill):
    home, source = installed_skill
    claude = home / ".claude/skills/agent-board"
    codex = home / ".codex/skills/agent-board"
    cursor = home / ".cursor/skills/agent-board"
    opencode = home / ".config/opencode/skills/agent-board"
    for link in (claude, codex, cursor, opencode):
        link.parent.mkdir(parents=True)
    claude.symlink_to(source)
    codex.symlink_to(home / "old-checkout")
    cursor.mkdir()
    (cursor / "SKILL.md").write_text("# Local skill\n")

    status = release.check_release(agent_board.build_id())
    assert status.cli == status.server == agent_board.build_id()
    assert status.stale_skills == (codex, cursor)
    hint = status.warning()
    assert hint and "board upgrade" in hint and "skill" in hint


@pytest.mark.parametrize("remote", ["legacy", "59ce8b5006992a7f"])
def test_release_check_indicates_restart_for_mismatched_server(remote, installed_skill):
    status = release.check_release(remote)
    assert status.restart_required
    hint = status.warning()
    assert hint and "board upgrade" in hint and release.RESTART_COMMAND in hint


def test_server_probe_is_read_only_and_reports_actual_build(http_board, installed_skill):
    assert release.probe_server_build(Paths()) == agent_board.build_id()


def test_server_probe_distinguishes_absence_from_legacy(http_board, installed_skill, monkeypatch):
    from agent_board import BUILD_HEADER, server

    send_header = server._Handler.send_header

    def omit_build(handler, name, value):
        if name != BUILD_HEADER:
            send_header(handler, name, value)

    monkeypatch.setattr(server._Handler, "send_header", omit_build)
    assert release.probe_server_build(Paths()) == "legacy"
    monkeypatch.setenv("BOARD_STATE", str(Path(Paths().state) / "absent"))
    assert release.probe_server_build(Paths()) is None


def test_first_cli_reply_warns_once_about_stale_skill(http_board, installed_skill, capsys):
    from helpers_server import BUILDER

    home, _ = installed_skill
    skill = home / ".codex/skills/agent-board"
    skill.parent.mkdir(parents=True)
    skill.symlink_to(home / "old-checkout")

    paths = Paths()
    selector = http_board.tokens[BUILDER].split(".", 1)[0]
    connection = client.Client(paths.socket, paths.read_session(selector))
    with client.check_server_build(check_skills=True):
        for _ in range(2):
            connection.request("GET", "/whoami")

    stderr = capsys.readouterr().err
    assert stderr.count("board upgrade") == 1
    assert ".codex/skills/agent-board" in stderr


def test_upgrade_relays_restart_then_confirms_without_stopping_server(installed_skill, monkeypatch):
    from agent_board.install import upgrade_installation

    home, source = installed_skill
    link = home / ".codex/skills/agent-board"
    link.parent.mkdir(parents=True)
    link.symlink_to(home / "old-checkout")
    builds = iter(("59ce8b5006992a7f", agent_board.build_id()))
    monkeypatch.setattr(release, "probe_server_build", lambda _paths: next(builds))

    first = upgrade_installation(Paths())
    assert first.release.restart_required
    assert release.RESTART_COMMAND in first.text()
    assert link.resolve(strict=True) == source

    later = upgrade_installation(Paths())
    assert not later.release.restart_required
    assert "Server and CLI match" in later.text()
    assert agent_board.build_id() in later.text()


def test_build_id_includes_packaged_skill_bytes(tmp_path, monkeypatch):
    package = tmp_path / "agent_board"
    package.mkdir()
    module = package / "__init__.py"
    module.write_text("# example\n")
    tracked_skill = tmp_path / "tracked-skill"
    tracked_skill.mkdir()
    skill = tracked_skill / "SKILL.md"
    skill.write_text("# v1\n")
    (package / "skill").symlink_to(tracked_skill, target_is_directory=True)

    fingerprint = agent_board.build_id.__wrapped__
    monkeypatch.setattr(agent_board, "__file__", str(module))
    before = fingerprint()
    skill.write_text("# v2\n")
    assert fingerprint() != before


def test_whoami_reports_stale_skill_to_stderr(http_board, installed_skill, monkeypatch, capsys):
    import json
    import sys

    from agent_board import cli
    from helpers_server import BUILDER

    home, _ = installed_skill
    skill = home / ".codex/skills/agent-board"
    skill.parent.mkdir(parents=True)
    skill.symlink_to(home / "old-checkout")
    token = http_board.tokens[BUILDER]
    selector = token.split(".", 1)[0]

    monkeypatch.setattr(sys, "argv", ["board", "--as", selector, "--json", "whoami"])
    assert cli.main() == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["name"] == BUILDER
    assert "board upgrade" in output.err
    assert str(skill) in output.err
