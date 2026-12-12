import errno
from itertools import count
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from agent_board import cli, cli_run, client
from agent_board.client import Client
from agent_board.errors import BoardError
from agent_board.paths import Paths


_SESSION = {"name": "builder", "handle": "abcd", "secret": "a" * 64}
_SELECTOR = "builder@abcd"
_SANDBOX = ("sandbox_denied Your sandbox blocks the board's socket or state folder; "
            "ask the owner to allow it (see docs/guide.md)\n")
_UNREACHABLE = "unreachable: No board is running in this state directory. Fix: ask the owner to run board up, or check BOARD_STATE.\n"


def _run_cli(monkeypatch, capsys, args, expected):
    monkeypatch.setattr(sys, "argv", ["board", *args])
    assert cli.main() == 3
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == expected


@pytest.mark.parametrize("number, expected", [
    (errno.EPERM, _SANDBOX),
    (errno.EACCES, _SANDBOX),
    (errno.ENOENT, _UNREACHABLE),
    (errno.ECONNREFUSED, "unreachable: The board socket refused the connection. Check that the board is running and try again.\n"),
], ids=["eperm", "eacces", "missing", "refused"])
def test_join_socket_errors(monkeypatch, capsys, number, expected, git_root):
    monkeypatch.chdir(git_root)
    calls = []
    clock = [0.0]
    monkeypatch.setattr(client, "monotonic", lambda: clock[0])
    monkeypatch.setattr(client, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))

    def fail_connect(sock, path):
        assert sock.family == socket.AF_UNIX
        calls.append(path)
        raise OSError(number, _SESSION["secret"], path)

    monkeypatch.setattr(socket.socket, "connect", fail_connect)
    _run_cli(monkeypatch, capsys, ["join", "builder", "--kind", "codex"], expected)
    assert set(calls) == {str(Paths().socket)}
    assert len(calls) > 1 if number == errno.ECONNREFUSED else len(calls) == 1


@pytest.mark.parametrize("number", [errno.EPERM, errno.EACCES, errno.EROFS],
                         ids=["eperm", "eacces", "erofs"])
def test_whoami_reports_denied_session_read(monkeypatch, capsys, number):
    session_path = Paths().sessions / _SELECTOR
    open_file = os.open

    def fail_session_open(path, *args, **kwargs):
        if path == session_path:
            raise OSError(number, _SESSION["secret"], path)
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", fail_session_open)
    _run_cli(monkeypatch, capsys, ["--as", _SELECTOR, "whoami"], _SANDBOX)


@pytest.mark.parametrize("number", [errno.EPERM, errno.EACCES, errno.EROFS],
                         ids=["eperm", "eacces", "erofs"])
def test_join_reports_denied_session_save_after_reply(monkeypatch, capsys, number, git_root):
    monkeypatch.chdir(git_root)
    paths = Paths()

    def fail_session_replace(source, destination):
        assert destination == paths.sessions / _SELECTOR
        raise OSError(number, _SESSION["secret"], destination)

    def join_reply(client, method, path, **fields):
        assert (method, path) == ("POST", "/join")
        return _SESSION

    monkeypatch.setattr(Client, "request", join_reply)
    monkeypatch.setattr(Path, "replace", fail_session_replace)
    _run_cli(monkeypatch, capsys, ["join", "builder", "--kind", "codex"], _SANDBOX)
    assert list(paths.sessions.iterdir()) == []


def test_join_reports_denied_session_directory_before_request(monkeypatch, capsys, git_root):
    monkeypatch.chdir(git_root)
    session_dir = Paths().sessions
    mkdir = Path.mkdir

    def fail_session_mkdir(path, *args, **kwargs):
        if path == session_dir:
            raise OSError(errno.EROFS, _SESSION["secret"], path)
        return mkdir(path, *args, **kwargs)

    def unexpected_request(*args, **kwargs):
        pytest.fail("The join request ran before session directory preparation finished")

    monkeypatch.setattr(Client, "request", unexpected_request)
    monkeypatch.setattr(Path, "mkdir", fail_session_mkdir)
    _run_cli(monkeypatch, capsys, ["join", "builder", "--kind", "codex"], _SANDBOX)


def test_run_propagates_sandbox_denial_during_renewal(monkeypatch):
    calls = []

    def fail_connect(sock, path):
        calls.append(path)
        raise PermissionError(errno.EPERM, _SESSION["secret"], path)

    class RunningChild:
        def wait(self, *, timeout):
            raise subprocess.TimeoutExpired("child", timeout)

    paths = Paths()
    monkeypatch.setattr(socket.socket, "connect", fail_connect)
    monkeypatch.setattr(cli_run, "monotonic", count().__next__)
    monkeypatch.setattr("agent_board.client.monotonic", lambda: 0.0)
    with pytest.raises(BoardError) as failure:
        cli_run.wait_with_renewals(RunningChild(), cli._Session(Client(paths.socket), paths), "T1", "c-1", 3.0)
    assert failure.value.code == "sandbox_denied"
    assert str(failure.value) == "sandbox_denied"
    assert calls == [str(paths.socket)]
