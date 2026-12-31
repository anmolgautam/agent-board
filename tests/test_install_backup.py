"""The copy of an app's settings that is made before they change."""

import errno
import os
from pathlib import Path
import stat

import pytest

from agent_board import install_mcp

SETTINGS = '{"keep": true, "pad": "' + "x" * 5000 + '"}\n'
NAME = ".claude.json.agent-board-backup"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "me"
    home.mkdir()
    (home / ".claude.json").write_text(SETTINGS)
    return home


def add(home: Path) -> install_mcp.McpChange:
    change, = install_mcp.configure(["claude"], home=home, record=install_mcp.record_path(home.parent / "board"), env={})
    return change


def fail(*_args: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def test_a_link_and_an_older_copy_survive_a_failing_write(home, monkeypatch):
    """The settings are a link into a folder that holds an older copy of the same name."""
    dotfiles = home / "dotfiles"
    dotfiles.mkdir()
    (home / ".claude.json").rename(dotfiles / ".claude.json")
    (home / ".claude.json").symlink_to(dotfiles / ".claude.json")
    (dotfiles / NAME).write_text("older\n")
    with monkeypatch.context() as patched:
        patched.setattr(install_mcp, "_write_checked", lambda before, data: fail() if before.path.endswith(".claude.json") else real(before, data))
        change = add(home)
    assert change.action == "skipped" and "No space left" in change.note and change.backup == ""
    assert (dotfiles / NAME).read_text() == "older\n" and not (home / NAME).exists()
    assert (home / ".claude.json").is_symlink() and (dotfiles / ".claude.json").read_text() == SETTINGS
    change = add(home)
    assert change.action == "added" and change.backup == f"~/{NAME}"
    assert (home / NAME).read_text() == SETTINGS and (dotfiles / NAME).read_text() == "older\n" and (home / ".claude.json").is_symlink()


real = install_mcp._write_checked


class _Slow:
    """A file that takes a few bytes at a time, and stops taking any after ``limit``."""

    def __init__(self, stream, limit: int) -> None:
        self._stream, self._left = stream, limit

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self._stream.close()

    def write(self, data) -> int:
        part = data[:min(1000, self._left)]
        self._left -= len(part)
        return self._stream.write(part)


@pytest.mark.parametrize("limit, action", [(10**6, "added"), (1000, "skipped")])
def test_a_short_write_goes_on_or_leaves_everything_as_it_was(home, monkeypatch, limit, action):
    opened = os.fdopen
    monkeypatch.setattr(install_mcp.os, "fdopen", lambda fd, *args, **kwargs: (
        _Slow(opened(fd, *args, **kwargs), limit) if kwargs.get("buffering") == 0 else opened(fd, *args, **kwargs)
    ))
    change = add(home)
    assert change.action == action
    if action == "added":
        assert (home / NAME).read_text() == SETTINGS
    else:
        assert not (home / NAME).exists() and (home / ".claude.json").read_text() == SETTINGS and change.backup == ""


def test_the_copy_is_on_the_disk_before_the_settings_change(home, monkeypatch):
    seen = []
    sync = os.fsync
    monkeypatch.setattr(install_mcp.os, "fsync", lambda fd: (seen.append(os.fstat(fd).st_ino), sync(fd))[1])
    monkeypatch.setattr(install_mcp, "_write_checked", lambda before, data: (
        before.path.endswith(".claude.json") and seen.append("settings"), real(before, data))[1])
    assert add(home).action == "added"
    assert seen.index((home / NAME).stat().st_ino) < seen.index("settings")


def test_the_copy_is_private_from_its_first_moment(home, monkeypatch):
    modes = []
    opened = os.open

    def watch(path, flags, mode=0o777, **kwargs):
        fd = opened(path, flags, mode, **kwargs)
        if str(path).endswith("-backup"):
            modes.append(stat.S_IMODE(os.fstat(fd).st_mode))
        return fd

    monkeypatch.setattr(install_mcp.os, "open", watch)
    before = os.umask(0)
    try:
        add(home)
    finally:
        os.umask(before)
    assert modes == [0o600]


def test_a_link_in_the_place_of_the_copy_is_not_followed(home, tmp_path):
    (home / NAME).symlink_to(tmp_path / "victim")
    assert add(home).backup == f"~/{NAME}.2"
    assert not (tmp_path / "victim").exists()


def test_there_is_an_end_to_the_copies(home):
    for number in range(1, 101):
        install_mcp._copy_name(home / ".claude.json", number).touch()
    change = add(home)
    assert change.action == "skipped" and (home / ".claude.json").read_text() == SETTINGS


def test_no_copy_when_nothing_changes(home):
    add(home)
    (home / NAME).unlink()
    assert add(home).action == "kept" and not (home / NAME).exists()


def test_codex_words_stand_in_one_place(tmp_path, monkeypatch):
    """An entry from before those words changed still counts as on, and can still be removed."""
    home, record = tmp_path / "me", install_mcp.record_path(tmp_path / "board")
    (home / ".codex").mkdir(parents=True)
    install_mcp.configure(["codex"], home=home, record=record)
    monkeypatch.setattr(install_mcp, "_TOML_ENTRY", {"command": "board", "args": ["mcp", "--host", "codex"]})
    assert install_mcp.configure(["codex"], home=home, record=record)[0].state == "on"
    assert install_mcp.remove(record=record, home=home)[0].action == "removed"
