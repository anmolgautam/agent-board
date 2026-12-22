import json
import os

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
