import copy
import json

import pytest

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


def _nested(depth):
    return "[" * depth + "]" * depth


def _depth_json_accepts_but_deepcopy_rejects():
    for depth in (900, 700, 500, 300):
        text = '{"x":' + _nested(depth) + "}"
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            continue
        try:
            copy.deepcopy(data)
        except RecursionError:
            return depth
    return None


def test_non_utf8_record_fails_closed_for_add_and_remove(env):
    home, record = env
    config = home / ".claude.json"
    config.write_text('{"keep": 1}')
    record.parent.mkdir(parents=True)
    record.write_bytes(b"\xff\xfe")
    assert _add(env)[0].action == "skipped"
    assert _rm(env)[0].action == "kept"
    assert config.read_text() == '{"keep": 1}'
    assert record.read_bytes() == b"\xff\xfe"


def test_deeply_nested_config_is_skipped_not_crashed(env):
    depth = _depth_json_accepts_but_deepcopy_rejects()
    if depth is None:
        pytest.skip("no nesting depth separates json from deepcopy on this interpreter")
    home, record = env
    config = home / ".claude.json"
    config.write_text('{"x":' + _nested(depth) + "}")
    before = config.read_bytes()
    assert _add(env)[0].action == "skipped"
    assert config.read_bytes() == before
    assert not record.exists()


def test_deeply_nested_record_fails_closed(env):
    home, record = env
    config = home / ".claude.json"
    config.write_text('{"keep": 1}')
    record.parent.mkdir(parents=True)
    text = '{"entries": ' + _nested(100_000) + "}"
    record.write_text(text)
    assert _add(env)[0].action == "skipped"
    assert _rm(env)[0].action == "kept"
    assert config.read_text() == '{"keep": 1}'
    assert record.read_text() == text


def _depth_loads_but_indented_dumps_fails():
    for depth in (1200, 1100, 1000, 1300, 1400, 900, 800):
        try:
            data = json.loads(_nested(depth))
        except (ValueError, RecursionError):
            continue
        try:
            json.dumps(data, indent=2)
        except RecursionError:
            return depth
    return None


@pytest.mark.parametrize("state", ["pending", "installed"])
def test_record_too_deep_to_rewrite_fails_closed(env, state):
    depth = _depth_loads_but_indented_dumps_fails()
    if depth is None:
        pytest.skip("no nesting depth separates json loading from indented dumping here")
    home, record = env
    config = home / ".claude.json"
    config.write_text('{"keep": 1}')
    record.parent.mkdir(parents=True)
    owned = config if state == "pending" else home / ".other.json"
    row = (
        '{"app": "claude", "path": ' + json.dumps(str(owned)) + ', "state": "' + state
        + '", "new_sha": "none", "old_sha": "x", "junk": ' + _nested(depth) + "}"
    )
    text = '{"version": 1, "entries": [' + row + "]}"
    record.write_text(text)
    assert _add(env)[0].action == "skipped"
    assert _rm(env)[0].action == "kept"
    assert config.read_text() == '{"keep": 1}'
    assert record.read_text() == text


def _within(seconds, function, *args, **kwargs):
    """Run ``function`` on a daemon thread and fail the test if it has not finished in time."""
    import threading

    box = {}

    def target():
        try:
            box["value"] = function(*args, **kwargs)
        except BaseException as error:  # noqa: BLE001 - re-raised below on the test thread
            box["error"] = error

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(seconds)
    return thread, box


def _release_fifo(path, thread):
    import os

    if thread.is_alive():
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
            os.close(descriptor)
        except OSError:
            pass
        thread.join(2)


def test_fifo_config_is_skipped_without_blocking(env):
    import os
    import stat

    home, record = env
    config = home / ".claude.json"
    os.mkfifo(config)
    thread, box = _within(5, _add, env)
    _release_fifo(config, thread)
    assert "value" in box, "the installer blocked on the FIFO"
    change = box["value"][0]
    assert change.action == "skipped"
    assert "regular file" in change.note
    assert stat.S_ISFIFO(config.lstat().st_mode)
    assert not record.exists()


def test_fifo_in_place_of_installed_config_is_kept_without_blocking(env):
    import os

    home, record = env
    config = home / ".claude.json"
    assert _add(env)[0].action == "added"
    before = record.read_bytes()
    config.unlink()
    os.mkfifo(config)
    thread, box = _within(5, _rm, env)
    _release_fifo(config, thread)
    assert "value" in box, "remove blocked on the FIFO"
    assert box["value"][0].action == "kept"
    assert record.read_bytes() == before


def test_wake_entry_note_is_true_about_the_code(env):
    home, _ = env
    (home / ".claude.json").write_text('{"mcpServers": {"agent-board": {"command": "board", "args": ["wake"]}}}')
    change = _add(env)[0]
    assert change.action == "kept"
    assert "serves both" not in change.note
    assert "wake channel entry" in change.note
    assert "no board tools" in change.note


@pytest.mark.parametrize("app,folder", [("codex", ".codex"), ("grok", ".cursor")])
def test_app_config_folder_is_not_created_for_a_missing_app(env, app, folder):
    home, record = env
    change = _add(env, (app,))[0]
    assert change.action == "skipped"
    assert "does not look installed" in change.note
    assert not (home / folder).exists()
    assert not record.exists()
    assert not _add(env, (app,), dry_run=True)[0].action.startswith("would")


def test_uninstall_restores_no_file_when_the_board_created_it(env):
    home, record = env
    (home / ".codex").mkdir()
    for app, path in (("claude", home / ".claude.json"), ("codex", home / ".codex/config.toml")):
        assert not path.exists()
        assert _add(env, (app,))[0].action == "added"
        assert path.exists()
    assert [change.action for change in _rm(env)] == ["removed", "removed"]
    assert not (home / ".claude.json").exists()
    assert not (home / ".codex/config.toml").exists()
    assert (home / ".codex").is_dir()
    assert not record.exists()


def test_uninstall_restores_an_empty_file_as_empty(env):
    home, _ = env
    config = home / ".claude.json"
    config.write_bytes(b"")
    assert _add(env)[0].action == "added"
    assert _rm(env)[0].action == "removed"
    assert config.read_bytes() == b""


def test_uninstall_keeps_a_created_file_that_gained_other_settings(env):
    home, _ = env
    config = home / ".claude.json"
    assert _add(env)[0].action == "added"
    data = json.loads(config.read_text())
    data["theme"] = "dark"
    config.write_text(json.dumps(data))
    assert _rm(env)[0].action == "removed"
    assert json.loads(config.read_text()) == {"theme": "dark"}


def test_skip_prints_the_entry_to_add_by_hand(env):
    home, _ = env
    (home / ".claude.json").mkdir()
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_bytes(b"\xff")
    claude = _add(env)[0]
    codex = _add(env, ("codex",))[0]
    assert claude.action == codex.action == "skipped"
    assert '"command": "board"' in claude.text()
    assert "[mcp_servers.agent-board]" in codex.text()
