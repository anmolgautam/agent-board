import json
import os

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


def _linked(home):
    """A config path that is a symlink into a dotfiles folder, plus a second file it can be repointed to."""
    dots = home / "dots"
    dots.mkdir()
    first, second = dots / "first.json", dots / "second.json"
    first.write_text('{"a": 1}')
    second.write_text('{"b": 2}')
    link = home / ".claude.json"
    link.symlink_to(first)
    return link, first, second


def _on_config_fsync(monkeypatch, effect, number=2):
    """Run ``effect`` after the config temp file is synced: fsync 1 is the ownership row, 2 the config."""
    real, calls = os.fsync, []

    def fsync(fd):
        real(fd)
        calls.append(1)
        if len(calls) == number:
            effect()

    monkeypatch.setattr(install_mcp.os, "fsync", fsync)


def _repoint(link, target):
    temporary = link.with_name(link.name + ".swap")
    temporary.symlink_to(target)
    os.replace(temporary, link)


# The user's config path must still resolve to the file the plan was made against.


def test_add_refuses_when_the_config_link_is_repointed_before_the_swap(env, monkeypatch):
    home, record = env
    link, first, second = _linked(home)
    _on_config_fsync(monkeypatch, lambda: _repoint(link, second))
    changes = _add(env)
    assert changes[0].action == "skipped" and changes[0].code == "config_moved"
    assert changes[0].json()["code"] == "config_moved"
    assert first.read_bytes() == b'{"a": 1}' and second.read_bytes() == b'{"b": 2}'
    assert os.readlink(link) == str(second)
    assert not list((home / "dots").glob("*.tmp")) and not record.exists()


def test_add_refuses_when_the_link_is_replaced_by_a_file_with_the_same_bytes(env, monkeypatch):
    home, record = env
    link, first, _ = _linked(home)

    def replace():
        link.unlink()
        link.write_bytes(b'{"a": 1}')

    _on_config_fsync(monkeypatch, replace)
    changes = _add(env)
    assert changes[0].action == "skipped" and changes[0].code == "config_moved"
    assert first.read_bytes() == b'{"a": 1}' and link.read_bytes() == b'{"a": 1}' and not link.is_symlink()
    assert not record.exists()


def test_remove_refuses_when_the_config_link_is_repointed_before_the_swap(env, monkeypatch):
    home, record = env
    link, first, second = _linked(home)
    assert _add(env)[0].action == "added"
    installed = first.read_bytes()
    row = json.loads(record.read_text())["entries"][0]
    second.write_bytes(installed)  # same bytes, a different file: only the path check can tell
    _on_config_fsync(monkeypatch, lambda: _repoint(link, second))
    changes = _rm(env)
    assert changes[0].action == "kept" and changes[0].code == "config_moved"
    assert first.read_bytes() == installed and second.read_bytes() == installed
    assert json.loads(record.read_text())["entries"] == [row]
    assert not list((home / "dots").glob("*.tmp"))


def test_an_unchanged_link_still_installs_and_removes(env):
    home, record = env
    link, first, _ = _linked(home)
    assert _add(env)[0].action == "added" and link.is_symlink()
    assert _rm(env)[0].action == "removed"
    assert first.read_bytes() == b'{"a": 1}' and link.is_symlink() and not record.exists()


# Removal proceeds only from a settled installed row.


def _fail_first_snapshot(monkeypatch):
    """The first target read (the reconcile pass) fails once, as a transient I/O error would."""
    real, calls = install_mcp._snapshot, []

    def snapshot(path):
        calls.append(1)
        if len(calls) == 1:
            raise OSError(5, "simulated")
        return real(path)

    monkeypatch.setattr(install_mcp, "_snapshot", snapshot)


def _pending_without_write(env, monkeypatch):
    """Leave a pending row whose config write never happened, as a crash between the two would."""
    real, calls = install_mcp._write_checked, []

    def write(before, data):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(before, data)

    monkeypatch.setattr(install_mcp, "_write_checked", write)
    with pytest.raises(KeyboardInterrupt):
        _add(env)
    monkeypatch.undo()


def test_unsettled_pending_row_never_removes_a_hand_added_entry(env, monkeypatch):
    home, record = env
    config = home / ".claude.json"
    config.write_text("{}")
    _pending_without_write(env, monkeypatch)
    # the user then adds the same entry by hand, byte for byte what the board would have written
    config.write_text(json.dumps({"mcpServers": {"agent-board": ENTRY}}, indent=2) + "\n")
    before = config.read_bytes()
    _fail_first_snapshot(monkeypatch)
    changes = _rm(env)
    assert [change.action for change in changes] == ["kept"] and changes[0].code == "intent_unsettled"
    assert config.read_bytes() == before
    assert json.loads(record.read_text())["entries"][0]["state"] == "pending"


def test_unsettled_pending_row_is_not_offered_for_removal_in_a_dry_run(env, monkeypatch):
    home, record = env
    config = home / ".claude.json"
    config.write_text("{}")
    _pending_without_write(env, monkeypatch)
    config.write_text(json.dumps({"mcpServers": {"agent-board": ENTRY}}, indent=2) + "\n")
    _fail_first_snapshot(monkeypatch)
    changes = _rm(env, dry_run=True)
    assert [change.action for change in changes] == ["kept"] and changes[0].code == "intent_unsettled"


def test_unsettled_removing_row_waits_for_a_clean_read_then_retries(env, monkeypatch):
    home, record = env
    config = home / ".claude.json"
    config.write_text('{"x": 1}')
    assert _add(env)[0].action == "added"
    installed = config.read_bytes()
    real, calls = install_mcp._write_checked, []

    def write(before, data):
        calls.append(1)
        if len(calls) == 2:  # 1: mark removing, 2: the config write
            raise KeyboardInterrupt
        return real(before, data)

    monkeypatch.setattr(install_mcp, "_write_checked", write)
    with pytest.raises(KeyboardInterrupt):
        _rm(env)
    monkeypatch.undo()
    assert json.loads(record.read_text())["entries"][0]["state"] == "removing"
    _fail_first_snapshot(monkeypatch)
    changes = _rm(env)
    assert changes[0].action == "kept" and changes[0].code == "intent_unsettled"
    assert config.read_bytes() == installed
    assert json.loads(record.read_text())["entries"][0]["state"] == "removing"
    monkeypatch.undo()
    assert _rm(env)[0].action == "removed"
    assert json.loads(config.read_text()) == {"x": 1} and not record.exists()


def test_remove_one_refuses_any_row_that_is_not_installed(env):
    home, record = env
    config = home / ".claude.json"
    config.write_text(json.dumps({"mcpServers": {"agent-board": ENTRY}}))
    before = config.read_bytes()
    item = {
        "app": "claude", "path": str(config), "target": os.path.realpath(config), "state": "pending",
        "entry": ENTRY, "created": True,
    }
    ledger = install_mcp._Ledger(record, [item])
    change = install_mcp._remove_one(item, home, False, ledger)
    assert change.action == "kept" and change.code == "intent_unsettled"
    assert config.read_bytes() == before and ledger.entries == [item]
