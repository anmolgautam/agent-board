import fcntl
import json
import os
import tomllib

import pytest

from agent_board import install_mcp
from agent_board.install_mcp import configure, remove

ENTRY = {"type": "stdio", "command": "board", "args": ["mcp"]}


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


def test_toml_uninstall_without_final_newline_then_user_profile(env):
    home, _ = env
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text("a = 1")
    _add(env, ("codex",))
    with (home / ".codex/config.toml").open("a") as stream:
        stream.write("[profile.x]\nmodel = 'm'\n")
    changes = _rm(env)
    assert changes[0].action == "removed"
    assert tomllib.loads((home / ".codex/config.toml").read_text()) == {"a": 1, "profile": {"x": {"model": "m"}}}


def test_null_entry_is_foreign_and_never_duplicated(env):
    home, record = env
    original = '{"mcpServers": {"agent-board": null}}'
    (home / ".claude.json").write_text(original)
    changes = _add(env)
    assert changes[0].action == "kept"
    assert (home / ".claude.json").read_text() == original and not record.exists()


def test_record_survives_a_parse_failure_and_retry_removes(env):
    home, record = env
    _add(env)
    good = (home / ".claude.json").read_text()
    (home / ".claude.json").write_text("{broken")
    assert _rm(env)[0].action == "kept" and record.exists()
    (home / ".claude.json").write_text(good)
    assert _rm(env)[0].action == "removed" and not record.exists()


def test_retargeted_symlink_is_not_edited(env):
    home, record = env
    one, two = home / "one.json", home / "two.json"
    one.write_text("{}")
    link = home / ".claude.json"
    link.symlink_to(one)
    _add(env)
    two.write_text(one.read_text())
    link.unlink()
    link.symlink_to(two)
    before = two.read_bytes()
    assert _rm(env)[0].action == "kept"
    assert two.read_bytes() == before and record.exists()


def test_user_edit_after_install_drops_ownership(env):
    home, record = env
    _add(env)
    data = json.loads((home / ".claude.json").read_text())
    data["mcpServers"]["agent-board"]["command"] = "mine"
    (home / ".claude.json").write_text(json.dumps(data))
    assert _rm(env)[0].action == "kept" and not record.exists()


def test_manual_removal_then_reinstall_keeps_one_record(env):
    home, record = env
    _add(env)
    (home / ".claude.json").write_text('{"mcpServers": {}}')
    assert _add(env)[0].action == "added"
    items = json.loads(record.read_text())["entries"]
    assert len(items) == 1
    assert _rm(env)[0].action == "removed"
    assert json.loads((home / ".claude.json").read_text()) == {"mcpServers": {}}


def test_unreadable_record_fails_closed(env):
    home, record = env
    _add(env)
    before = (home / ".claude.json").read_bytes()
    record.write_text("not json")
    assert _rm(env)[0].action == "kept"
    assert _add(env, ("grok",))[0].action == "skipped"
    assert (home / ".claude.json").read_bytes() == before
    assert not (home / ".cursor/mcp.json").exists()


def test_another_board_command_holding_the_lock_skips(env, monkeypatch):
    monkeypatch.setattr(install_mcp, "_LOCK_SECONDS", 0.1)
    home, record = env
    record.parent.mkdir(parents=True)
    with (record.parent / (record.name + ".lock")).open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        changes = _add(env)
    assert changes[0].action == "skipped" and "another" in changes[0].note.lower()
    assert not (home / ".claude.json").exists()


def test_file_changed_between_read_and_write_is_not_overwritten(env, monkeypatch):
    home, record = env
    (home / ".claude.json").write_text("{}")

    def meddle(*_args):
        (home / ".claude.json").write_text('{"user": "edit"}')
        return []

    monkeypatch.setattr(install_mcp, "_shadows", meddle)
    changes = _add(env)
    assert changes[0].action == "skipped" and "changed" in changes[0].note
    assert (home / ".claude.json").read_text() == '{"user": "edit"}' and not record.exists()


def test_empty_formatted_json_object_round_trips_bytes(env):
    home, _ = env
    original = '{\n  "mcpServers": {\n  }\n}\n'
    (home / ".claude.json").write_text(original)
    _add(env)
    _rm(env)
    assert (home / ".claude.json").read_text() == original


def test_crlf_files_stay_crlf(env):
    home, _ = env
    (home / ".codex").mkdir()
    for name, original in ((".claude.json", '{\r\n  "a": 1\r\n}\r\n'), (".codex/config.toml", 'a = 1\r\n')):
        (home / name).write_bytes(original.encode())
    _add(env, ("claude", "codex"))
    for name in (".claude.json", ".codex/config.toml"):
        data = (home / name).read_bytes()
        assert b"\n" in data and data.count(b"\n") == data.count(b"\r\n")
    _rm(env)
    assert (home / ".claude.json").read_bytes() == b'{\r\n  "a": 1\r\n}\r\n'
    assert (home / ".codex/config.toml").read_bytes() == b"a = 1\r\n"


def test_output_uses_home_relative_paths(env):
    home, _ = env
    dry = _add(env, ("claude", "codex"), dry_run=True)
    assert all(str(home) not in c.text() and str(home) not in json.dumps(c.json()) for c in dry)
    assert "~/.claude.json" in dry[0].text()
    real = _add(env, ("claude",))
    assert "~/.claude.json" in _rm(env, dry_run=True)[0].text() and real


def test_permission_error_skips_one_app_and_continues(env):
    home, record = env
    (home / ".cursor").mkdir()
    (home / ".claude.json").write_text("{}")
    (home / ".claude.json").chmod(0)
    try:
        changes = _add(env, ("claude", "grok"))
    finally:
        (home / ".claude.json").chmod(0o600)
    assert [c.action for c in changes] == ["skipped", "added"]
    assert str(home) not in changes[0].text()
    assert [i["app"] for i in json.loads(record.read_text())["entries"]] == ["grok"]


def test_inline_toml_servers_table_gets_actionable_skip(env):
    home, _ = env
    (home / ".codex").mkdir()
    original = 'mcp_servers = { other = { command = "x" } }\n'
    (home / ".codex/config.toml").write_text(original)
    changes = _add(env, ("codex",))
    assert changes[0].action == "skipped" and "inline" in changes[0].note and "args" in changes[0].note
    assert (home / ".codex/config.toml").read_text() == original


def test_first_install_dry_run_shows_the_json_wrapper(env):
    preview = _add(env, dry_run=True)[0].preview
    assert json.loads(preview) == {"mcpServers": {"agent-board": ENTRY}}


def test_existing_mode_is_kept_and_target_is_replaced(env, monkeypatch):
    home, _ = env
    target = home / ".claude.json"
    target.write_text("{}")
    target.chmod(0o640)
    calls = []
    real = os.replace
    monkeypatch.setattr(install_mcp.os, "replace", lambda a, b: (calls.append(b), real(a, b))[1])
    _add(env)
    assert target.stat().st_mode & 0o777 == 0o640
    assert any(os.path.realpath(c) == os.path.realpath(target) for c in calls)
