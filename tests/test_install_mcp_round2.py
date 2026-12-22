import json
import os
import tomllib

import pytest

from agent_board import install_mcp
from agent_board.install_mcp import configure, remove


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return home, tmp_path / "state" / "mcp-entries.json"


def _add(env, apps=("claude",), **kw):
    home, record = env
    return configure(apps, home=home, record=record, **kw)


def _rm(env, **kw):
    home, record = env
    return remove(home=home, record=record, **kw)


def _fail_save_on(monkeypatch, number, effect=None, error=OSError):
    real = install_mcp._save_record
    calls = []

    def save(record, entries):
        calls.append(1)
        if len(calls) == number:
            if effect:
                effect()
            raise error(5, "simulated")
        return real(record, entries)

    monkeypatch.setattr(install_mcp, "_save_record", save)


def test_app_save_after_the_temp_file_fsync_is_not_overwritten(env, monkeypatch):
    home, _ = env
    config = home / ".claude.json"
    config.write_text("{}")
    real, calls = os.fsync, []

    def fsync(fd):
        real(fd)
        calls.append(1)
        if len(calls) == 2:  # the first fsync is the ownership intent, the second is the config temp file
            config.write_text('{"app": "saved"}')

    monkeypatch.setattr(install_mcp.os, "fsync", fsync)
    changes = _add(env)
    assert changes[0].action == "skipped" and "changed" in changes[0].note
    assert config.read_text() == '{"app": "saved"}'
    assert not list(home.glob(".claude.json.*.tmp"))


def test_failed_ownership_finalize_keeps_a_dangling_symlink_and_reconciles(env, monkeypatch):
    home, record = env
    target = home / "dots/claude.json"
    target.parent.mkdir()
    link = home / ".claude.json"
    link.symlink_to(target)
    _fail_save_on(monkeypatch, 2)
    changes = _add(env)
    assert changes[0].action == "added" and "ownership" in changes[0].note.lower()
    assert link.is_symlink() and "agent-board" in json.loads(target.read_text())["mcpServers"]
    monkeypatch.undo()
    assert _rm(env)[0].action == "removed"
    assert link.is_symlink() and json.loads(target.read_text()) == {}
    assert not record.exists()


def test_first_ownership_failure_leaves_config_untouched(env, monkeypatch):
    home, _ = env
    (home / ".claude.json").write_text("{}")
    _fail_save_on(monkeypatch, 1)
    changes = _add(env)
    assert changes[0].action == "skipped" and "nothing was changed" in changes[0].note
    assert (home / ".claude.json").read_text() == "{}"


def test_app_edit_after_config_write_is_never_rolled_back(env, monkeypatch):
    home, _ = env
    config = home / ".claude.json"
    config.write_text("{}")
    _fail_save_on(monkeypatch, 2, effect=lambda: config.write_text('{"app": "newer"}'))
    changes = _add(env)
    assert changes[0].action == "added"
    assert config.read_text() == '{"app": "newer"}'


def test_crash_before_the_config_write_reconciles_to_nothing(env, monkeypatch):
    home, record = env
    (home / ".claude.json").write_text("{}")
    real = install_mcp._write_checked
    calls = []

    def write(before, data):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(before, data)

    monkeypatch.setattr(install_mcp, "_write_checked", write)
    with pytest.raises(KeyboardInterrupt):
        _add(env)
    monkeypatch.undo()
    assert json.loads(record.read_text())["entries"][0]["state"] == "pending"
    assert _rm(env) == () and (home / ".claude.json").read_text() == "{}" and not record.exists()


def test_removal_record_failure_reports_the_real_change_and_reconciles(env, monkeypatch):
    home, record = env
    _add(env)
    _fail_save_on(monkeypatch, 2)  # 1: mark removing, 2: drop the row
    changes = _rm(env)
    assert changes[0].action == "removed" and "ownership" in changes[0].note.lower()
    assert json.loads((home / ".claude.json").read_text()) == {}
    monkeypatch.undo()
    # the user adds an entry again with different surrounding bytes: the stale row must not claim it
    (home / ".claude.json").write_text(
        '{"x": 1, "mcpServers": {"agent-board": {"type": "stdio", "command": "board", "args": ["mcp"]}}}'
    )
    before = (home / ".claude.json").read_bytes()
    assert _rm(env) == ()
    assert (home / ".claude.json").read_bytes() == before and not record.exists()


def test_removal_first_record_failure_changes_nothing(env, monkeypatch):
    home, record = env
    _add(env)
    before = (home / ".claude.json").read_bytes()
    _fail_save_on(monkeypatch, 1)
    changes = _rm(env)
    assert changes[0].action == "kept" and "nothing was removed" in changes[0].note
    assert (home / ".claude.json").read_bytes() == before and record.exists()


def test_empty_formatted_object_keeps_its_padding_on_install(env):
    home, _ = env
    original = '{\n  "mcpServers": {\n\t\n  }\n}\n'
    (home / ".claude.json").write_text(original)
    _add(env)
    text = (home / ".claude.json").read_text()
    assert text.startswith('{\n  "mcpServers": {') and text.endswith("\n\t\n  }\n}\n")
    assert "agent-board" in json.loads(text)["mcpServers"]
    _rm(env)
    assert (home / ".claude.json").read_text() == original


def test_whitespace_only_json_config_is_refused_untouched(env):
    home, record = env
    (home / ".claude.json").write_text("  \n")
    changes = _add(env)
    assert changes[0].action == "skipped"
    assert (home / ".claude.json").read_text() == "  \n" and not record.exists()


def test_nested_key_named_mcp_servers_does_not_block_codex(env):
    home, _ = env
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text('[mcp_servers.other.env]\nmcp_servers = "x"\n')
    assert _add(env, ("codex",))[0].action == "added"
    assert "agent-board" in tomllib.loads((home / ".codex/config.toml").read_text())["mcp_servers"]
