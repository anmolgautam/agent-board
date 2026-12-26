import json
import os
import tomllib

import pytest

from agent_board import install_mcp
from agent_board.errors import InvalidInput
from agent_board.install_mcp import configure, remove

ENTRY = {"type": "stdio", "command": "board", "args": ["mcp"]}


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return home, tmp_path / "state" / "mcp-entries.json"


def _run(env, apps=("claude", "codex", "grok"), **kw):
    home, record = env
    return configure(apps, home=home, record=record, **kw)


def _folders(home, *names):
    for name in names:
        (home / name).mkdir()


def test_apps_with_a_missing_config_folder_are_skipped_and_nothing_is_created(env):
    home, record = env
    changes = _run(env)
    assert [c.action for c in changes] == ["added", "skipped", "skipped"]
    assert not (home / ".codex").exists() and not (home / ".cursor").exists()
    assert [c.app for c in changes if c.action == "skipped"] == ["codex", "grok"]


def test_creates_missing_config_files_inside_existing_app_folders(env):
    home, _ = env
    _folders(home, ".codex", ".cursor")
    changes = _run(env)
    assert [c.action for c in changes] == ["added"] * 3
    assert json.loads((home / ".claude.json").read_text())["mcpServers"]["agent-board"] == ENTRY
    cursor = json.loads((home / ".cursor/mcp.json").read_text())["mcpServers"]["agent-board"]
    assert cursor["command"] == "board" and cursor["args"] == ["mcp"]
    codex = tomllib.loads((home / ".codex/config.toml").read_text())
    assert codex["mcp_servers"]["agent-board"] == {"command": "board", "args": ["mcp"]}


def test_dry_run_writes_nothing_and_shows_the_entry(env):
    home, record = env
    _folders(home, ".codex", ".cursor")
    changes = _run(env, dry_run=True)
    assert all(c.action == "would add" for c in changes)
    assert '"command": "board"' in changes[0].preview
    assert not (home / ".claude.json").exists() and not record.exists()


def test_json_edit_keeps_every_other_byte(env):
    home, _ = env
    original = '{\n    "numbers": [1,  2.50, 1e3],\n\t"mcpServers": {\n        "other": {"command": "x"}\n    },\n    "tail": "\\u00e9"\n}\n'
    (home / ".claude.json").write_text(original)
    _run(env, ("claude",))
    text = (home / ".claude.json").read_text()
    data = json.loads(text)
    assert data["mcpServers"]["other"] == {"command": "x"} and data["mcpServers"]["agent-board"] == ENTRY
    assert text.startswith('{\n    "numbers": [1,  2.50, 1e3],\n\t"mcpServers": {\n        "other": {"command": "x"}')
    assert text.endswith('\n    },\n    "tail": "\\u00e9"\n}\n')


def test_adds_servers_object_when_absent_and_handles_empty_object(env):
    home, _ = env
    (home / ".claude.json").write_text('{"a": 1}')
    (home / ".cursor").mkdir()
    (home / ".cursor/mcp.json").write_text("{\n  \"mcpServers\": {}\n}\n")
    _run(env, ("claude", "grok"))
    assert json.loads((home / ".claude.json").read_text())["a"] == 1
    assert "agent-board" in json.loads((home / ".claude.json").read_text())["mcpServers"]
    assert "agent-board" in json.loads((home / ".cursor/mcp.json").read_text())["mcpServers"]


def test_toml_append_keeps_existing_text(env):
    home, _ = env
    (home / ".codex").mkdir()
    original = 'model = "x"   # keep\n\n[mcp_servers.other]\ncommand = "y"'
    (home / ".codex/config.toml").write_text(original)
    _run(env, ("codex",))
    text = (home / ".codex/config.toml").read_text()
    assert text.startswith(original)
    assert tomllib.loads(text)["mcp_servers"]["agent-board"]["args"] == ["mcp"]


def test_never_overwrites_an_entry_the_board_did_not_write(env):
    home, record = env
    foreign = '{"mcpServers": {"agent-board": {"command": "mine"}}}'
    (home / ".claude.json").write_text(foreign)
    (home / ".codex").mkdir()
    toml = '[mcp_servers.agent-board]\ncommand = "mine"\n'
    (home / ".codex/config.toml").write_text(toml)
    changes = _run(env, ("claude", "codex"))
    assert [c.action for c in changes] == ["kept", "kept"]
    assert (home / ".claude.json").read_text() == foreign
    assert (home / ".codex/config.toml").read_text() == toml
    assert not record.exists()
    assert "not written by the board" in changes[0].note


def test_identical_unrecorded_entry_is_still_not_claimed(env):
    home, record = env
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"agent-board": ENTRY}}))
    changes = _run(env, ("claude",))
    assert changes[0].action == "kept" and not record.exists()
    assert remove(record=record) == ()


def test_wake_entry_is_named_and_left_alone(env):
    home, _ = env
    wake = {"type": "stdio", "command": "board", "args": ["--as", "a@b", "wake", "channel", "--binding", "x"]}
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"agent-board": wake}}))
    changes = _run(env, ("claude",))
    assert changes[0].action == "kept" and "wake channel" in changes[0].note


def test_second_run_is_idempotent_and_owned_entry_is_kept(env):
    home, _ = env
    _run(env, ("claude",))
    first = (home / ".claude.json").read_bytes()
    changes = _run(env, ("claude",))
    assert changes[0].action == "kept" and "already" in changes[0].note.lower()
    assert (home / ".claude.json").read_bytes() == first


def test_remove_deletes_only_recorded_entries_and_keeps_the_rest(env):
    home, record = env
    (home / ".claude.json").write_text('{\n  "keep": 1,\n  "mcpServers": {\n    "other": {"command": "x"}\n  }\n}\n')
    _folders(home, ".codex", ".cursor")
    _run(env)
    changes = remove(record=record)
    assert sorted(c.action for c in changes) == ["removed"] * 3
    claude = json.loads((home / ".claude.json").read_text())
    assert claude == {"keep": 1, "mcpServers": {"other": {"command": "x"}}}
    assert not (home / ".cursor/mcp.json").exists()
    assert not (home / ".codex/config.toml").exists()
    assert (home / ".cursor").is_dir() and (home / ".codex").is_dir()
    assert not record.exists()


def test_remove_restores_original_bytes_when_entry_was_appended(env):
    home, record = env
    original = '{\n  "mcpServers": {\n    "other": {"command": "x"}\n  }\n}\n'
    (home / ".claude.json").write_text(original)
    (home / ".codex").mkdir()
    toml = 'model = "x"\n'
    (home / ".codex/config.toml").write_text(toml)
    _run(env, ("claude", "codex"))
    remove(record=record)
    assert (home / ".claude.json").read_text() == original
    assert (home / ".codex/config.toml").read_text() == toml


def test_remove_keeps_an_entry_the_user_changed_since(env):
    home, record = env
    _run(env, ("claude",))
    data = json.loads((home / ".claude.json").read_text())
    data["mcpServers"]["agent-board"]["command"] = "other"
    (home / ".claude.json").write_text(json.dumps(data))
    changes = remove(record=record)
    assert changes[0].action == "kept" and "changed" in changes[0].note
    assert json.loads((home / ".claude.json").read_text())["mcpServers"]["agent-board"]["command"] == "other"


def test_remove_dry_run_and_missing_file(env):
    home, record = env
    _folders(home, ".cursor")
    _run(env, ("claude", "grok"))
    before = (home / ".claude.json").read_bytes()
    assert {c.action for c in remove(record=record, dry_run=True)} == {"would remove"}
    assert (home / ".claude.json").read_bytes() == before and record.exists()
    (home / ".cursor/mcp.json").unlink()
    actions = {c.app: c.action for c in remove(record=record)}
    assert actions == {"claude": "removed", "grok": "kept"}
    assert not record.exists()


def test_unparseable_config_is_refused_untouched(env):
    home, record = env
    (home / ".claude.json").write_text('{"broken": ')
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text("= nope")
    changes = _run(env, ("claude", "codex"))
    assert [c.action for c in changes] == ["skipped", "skipped"]
    assert (home / ".claude.json").read_text() == '{"broken": '
    assert not record.exists()


def test_project_files_naming_agent_board_warn_about_shadowing(env, tmp_path):
    root = tmp_path / "repo"
    _folders(env[0], ".codex", ".cursor")
    (root / ".cursor").mkdir(parents=True)
    (root / ".codex").mkdir()
    (root / ".mcp.json").write_text('{"mcpServers": {"agent-board": {"command": "z"}}}')
    (root / ".cursor/mcp.json").write_text('{"mcpServers": {"agent-board": {}}}')
    (root / ".codex/config.toml").write_text("[mcp_servers.agent-board]\ncommand = 'z'\n")
    notes = {c.app: c.note for c in _run(env, project=root, dry_run=True)}
    assert ".mcp.json" in notes["claude"] and "shadow" in notes["claude"]
    assert ".cursor/mcp.json" in notes["grok"]
    assert ".codex/config.toml" in notes["codex"] and "trusted" in notes["codex"]


def test_claude_per_project_entry_shadows_user_scope(env):
    home, _ = env
    (home / ".claude.json").write_text(json.dumps({"projects": {"/p": {"mcpServers": {"agent-board": {}}}}}))
    changes = _run(env, ("claude",), dry_run=True)
    assert "project entry" in changes[0].note and "shadow" in changes[0].note


def test_write_is_atomic_and_keeps_mode_and_symlink(env, monkeypatch):
    home, _ = env
    target = home / "dotfiles/claude.json"
    target.parent.mkdir()
    target.write_text("{}")
    target.chmod(0o600)
    (home / ".claude.json").symlink_to(target)
    replaced = []
    real = os.replace
    monkeypatch.setattr(install_mcp.os, "replace", lambda a, b: (replaced.append((a, b)), real(a, b))[1])
    _run(env, ("claude",))
    assert (home / ".claude.json").is_symlink()
    assert "agent-board" in json.loads(target.read_text())["mcpServers"]
    assert target.stat().st_mode & 0o777 == 0o600
    assert replaced and not list(target.parent.glob("*.tmp"))


def test_approval_hints_name_each_app(env):
    notes = {c.app: c.hint for c in _run(env)}
    assert all(notes[app] for app in ("claude", "codex", "grok"))
    assert "approve" in notes["grok"].lower()


def test_unknown_app_is_rejected(env):
    with pytest.raises(InvalidInput):
        _run(env, ("vim",))
