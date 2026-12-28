import copy
import json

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
    """Unblock a thread stuck on a FIFO and say whether it was stuck."""
    import os

    stuck = thread.is_alive()
    if stuck:
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
            os.close(descriptor)
        except OSError:
            pass
        thread.join(2)
    return stuck


def test_fifo_config_is_skipped_without_blocking(env):
    import os
    import stat

    home, record = env
    config = home / ".claude.json"
    os.mkfifo(config)
    thread, box = _within(5, _add, env)
    stuck = _release_fifo(config, thread)
    assert not stuck and "value" in box, "the installer blocked on the FIFO"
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
    stuck = _release_fifo(config, thread)
    assert not stuck and "value" in box, "remove blocked on the FIFO"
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


def _rows(record):
    return json.loads(record.read_text())["entries"]


def _after_save(monkeypatch, number, effect):
    """Run ``effect`` right after the ``number``-th ownership save."""
    real = install_mcp._save_record
    calls = []

    def save(path, entries):
        real(path, entries)
        calls.append(1)
        if len(calls) == number:
            effect()

    monkeypatch.setattr(install_mcp, "_save_record", save)


# --- what uninstall may delete -------------------------------------------------------------------


def _codex_env(env):
    home, _ = env
    (home / ".codex").mkdir()
    return home / ".codex/config.toml"


@pytest.mark.parametrize("left", ["# model = 'o3'\n", "# a note\n", "model = 'o3'\n"])
def test_uninstall_keeps_a_created_toml_file_with_anything_but_whitespace_left(env, left):
    config = _codex_env(env)
    assert _add(env, ("codex",))[0].action == "added"
    config.write_text(left + config.read_text())
    assert _rm(env)[0].action == "removed"
    assert config.read_text() == left


def test_uninstall_keeps_a_created_toml_file_with_a_byte_order_mark(env):
    config = _codex_env(env)
    assert _add(env, ("codex",))[0].action == "added"
    config.write_text("\ufeff" + config.read_text())
    assert _rm(env)[0].action == "kept"
    assert config.read_text().startswith("\ufeff")


@pytest.mark.parametrize("left", ["", "\n", "\n\n  \t\n"])
def test_uninstall_deletes_a_created_toml_file_with_only_whitespace_left(env, left):
    config = _codex_env(env)
    assert _add(env, ("codex",))[0].action == "added"
    text = config.read_text()
    config.write_text(text + left)
    assert _rm(env)[0].action == "removed"
    assert not config.exists()


def test_uninstall_deletes_a_created_json_file_left_empty_or_as_an_empty_object(env):
    home, _ = env
    config = home / ".claude.json"
    assert _add(env)[0].action == "added"
    assert _rm(env)[0].action == "removed"
    assert not config.exists()


def test_uninstall_keeps_a_created_json_file_with_a_byte_order_mark(env):
    home, _ = env
    config = home / ".claude.json"
    assert _add(env)[0].action == "added"
    config.write_text("﻿" + config.read_text())
    assert _rm(env)[0].action == "kept"
    assert config.read_text().startswith("﻿")


# --- the delete-time guard -----------------------------------------------------------------------


def test_delete_is_refused_when_the_bytes_change_just_before(env, monkeypatch):
    home, record = env
    config = home / ".claude.json"
    assert _add(env)[0].action == "added"
    _after_save(monkeypatch, 1, lambda: config.write_text('{"app": "just wrote this"}'))
    change = _rm(env)[0]
    assert change.action == "kept"
    assert "changed" in change.note
    assert config.read_text() == '{"app": "just wrote this"}'
    assert _rows(record)[0]["state"] == "installed"


def test_delete_is_refused_when_the_path_now_resolves_elsewhere(env, monkeypatch):
    home, record = env
    first, second = home / "a.json", home / "b.json"
    second.write_text("{}")
    link = home / ".claude.json"
    link.symlink_to(first)
    assert _add(env)[0].action == "added"
    first_bytes = first.read_bytes()

    def repoint():
        link.unlink()
        link.symlink_to(second)

    _after_save(monkeypatch, 1, repoint)
    change = _rm(env)[0]
    assert change.action == "kept"
    assert change.code == "config_moved"
    assert first.read_bytes() == first_bytes and second.read_text() == "{}"
    assert _rows(record)[0]["state"] == "installed"


# --- special files: the class, not the instance -------------------------------------------------


def test_record_that_is_a_fifo_does_not_hang_add_or_remove(env):
    import os

    home, record = env
    record.parent.mkdir(parents=True)
    os.mkfifo(record)
    for call in (_add, _rm):
        thread, box = _within(5, call, env)
        stuck = _release_fifo(record, thread)
        assert not stuck and "value" in box, f"{call.__name__} blocked on the record FIFO"
        assert box["value"][0].action in {"skipped", "kept"}
    assert not (home / ".claude.json").exists()


def test_config_swapped_for_a_fifo_before_the_write_does_not_block(env, monkeypatch):
    import os

    home, record = env
    config = home / ".claude.json"
    config.write_text("{}")
    real = install_mcp.os.fsync

    def swap(descriptor):
        real(descriptor)
        config.unlink()
        os.mkfifo(config)

    monkeypatch.setattr(install_mcp.os, "fsync", swap)
    thread, box = _within(5, _add, env)
    stuck = _release_fifo(config, thread)
    assert not stuck and "value" in box, "the write re-check blocked on a FIFO"
    assert box["value"][0].action == "skipped"
    assert "regular file" in box["value"][0].note


def test_pending_row_pointing_at_a_fifo_skips_only_that_app(env):
    import os

    home, record = env
    (home / ".cursor").mkdir()
    fifo = home / ".cursor/mcp.json"
    os.mkfifo(fifo)
    record.parent.mkdir(parents=True)
    row = {"app": "grok", "path": str(fifo), "target": str(fifo), "state": "pending", "old_sha": "x", "new_sha": "y"}
    record.write_text(json.dumps({"version": 1, "entries": [row]}))
    thread, box = _within(5, _add, env, ("claude", "grok"))
    stuck = _release_fifo(fifo, thread)
    assert not stuck and "value" in box, "reconcile blocked on the FIFO"
    claude, grok = box["value"]
    assert claude.action == "added"
    assert grok.action == "skipped"


# --- truthful output ----------------------------------------------------------------------------


def test_dry_run_removal_says_the_file_will_be_deleted(env):
    home, _ = env
    assert _add(env)[0].action == "added"
    change = _rm(env, dry_run=True)[0]
    assert change.action == "would remove"
    assert "deleted" in change.note
    (home / ".claude.json").write_text('{"theme": 1, "mcpServers": ' + json.dumps(json.loads((home / ".claude.json").read_text())["mcpServers"]) + "}")
    assert "deleted" not in _rm(env, dry_run=True)[0].note


def test_skip_note_says_what_it_found_in_place_of_the_folder(env):
    home, _ = env
    assert "is missing" in _add(env, ("codex",))[0].note
    (home / ".codex").write_text("a file")
    assert "is not a folder" in _add(env, ("codex",))[0].note
    (home / ".codex").unlink()
    (home / ".codex").symlink_to(home / "nowhere")
    assert "is not a folder" in _add(env, ("codex",))[0].note
    assert not (home / "nowhere").exists()


def test_whole_command_skip_still_prints_the_entry_to_add_by_hand(env, tmp_path):
    home, _ = env
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the state folder should be")
    changes = configure(("claude", "codex"), home=home, record=blocker / "mcp-entries.json")
    assert [c.action for c in changes] == ["skipped", "skipped"]
    assert '"command": "board"' in changes[0].text()
    assert "[mcp_servers.agent-board]" in changes[1].text()


def test_refusing_a_directory_leaks_no_descriptor(env):
    import os

    home, _ = env
    (home / ".claude.json").mkdir()
    _add(env)
    before = len(os.listdir("/dev/fd"))
    for _ in range(100):
        assert _add(env)[0].action == "skipped"
    assert len(os.listdir("/dev/fd")) == before


def test_a_device_is_refused_before_it_is_opened(monkeypatch):
    opened = []
    real = install_mcp.os.open
    monkeypatch.setattr(install_mcp.os, "open", lambda *args, **kw: opened.append(args) or real(*args, **kw))
    with pytest.raises(install_mcp._Unsafe, match="regular file"):
        install_mcp._read_regular("/dev/null")
    assert opened == []
    assert install_mcp._read_regular("/nonexistent-agent-board-path") is None
