"""Acting commands stay explicit until a window is eligible and fully bound."""

import json
import socket
import sys
import threading

import pytest

from agent_board import cli
from agent_board.paths import Paths, Session
from agent_board import window
from agent_board import window_files as files
from agent_board.window import detect_window
from waits import MUST_HAPPEN

_ID = "synthetic-window-c1"
_PARENT = "parent-window-1@h1"
_HELPER = "helper-window-2@h2"
_FOREIGN = "foreign-window-3@h3"
_SECRET = "ab" * 32


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
    for name in (
        "BOARD_AS", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID",
        "CODEX_SANDBOX", "CURSOR_AGENT",
    ):
        monkeypatch.delenv(name, raising=False)
    return Paths()


def _claude(monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", _ID)
    return detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID}).key


def _run(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["board", *argv])
    status = cli.main()
    captured = capsys.readouterr()
    assert _ID not in captured.out
    assert _ID not in captured.err
    return status, captured.out, captured.err


def _texts(paths: Paths) -> str:
    root = paths.state
    if not root.exists():
        return ""
    chunks = []
    for path in root.rglob("*"):
        if path.is_file():
            chunks.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(chunks)


def test_no_marker_requires_an_explicit_selector(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)

    status, _out, err = _run(monkeypatch, capsys, "whoami")

    assert status == 3
    assert err.startswith("no_window:")
    assert "board join" in err
    assert "--as NAME@HANDLE" in err
    assert "board start" not in err and "board resume" not in err and "board take" not in err
    assert _ID not in _texts(paths)


def test_ineligible_marker_stays_explicit(monkeypatch, capsys, tmp_path):
    _isolate(monkeypatch, tmp_path)
    _claude(monkeypatch)

    status, _out, err = _run(monkeypatch, capsys, "whoami")

    assert status == 3
    assert err.startswith("explicit_identity:")
    assert "--as NAME@HANDLE" in err


@pytest.mark.parametrize("env", [
    {"CODEX_THREAD_ID": _ID},
    {"CURSOR_AGENT": "1"},
    {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID, "CODEX_THREAD_ID": _ID},
])
def test_shipped_hosts_do_not_act_implicitly(monkeypatch, capsys, tmp_path, env):
    _isolate(monkeypatch, tmp_path)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    status, _out, err = _run(monkeypatch, capsys, "whoami")

    assert status == 3
    assert err.startswith("explicit_identity:")


def test_empty_allow_list_ignores_a_complete_binding(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)
    key = _claude(monkeypatch)
    files.bind_primary(paths, key, "board", _PARENT)

    status, _out, err = _run(monkeypatch, capsys, "whoami")

    assert status == 3
    assert err.startswith("explicit_identity:")
    assert frozenset() == window._ELIGIBLE
    assert _ID not in _texts(paths)


def test_several_boards_ask_for_a_choice(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)
    key = _claude(monkeypatch)
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"claude"}))
    files.bind_primary(paths, key, "alpha", _PARENT)
    files.bind_primary(paths, key, "beta", _HELPER)

    status, _out, err = _run(monkeypatch, capsys, "whoami")

    assert status == 3
    assert err.startswith("pick_board:")
    assert "--as NAME@HANDLE" in err
    assert "--board" not in err
    assert _ID not in _texts(paths)


def test_channel_selects_one_bound_board(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)
    key = _claude(monkeypatch)
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"claude"}))
    files.bind_primary(paths, key, "alpha", _PARENT)
    files.bind_primary(paths, key, "beta", _HELPER)
    seen: list[str] = []

    def read_session(self, selector):
        seen.append(selector)
        raise AssertionError(selector)

    monkeypatch.setattr(Paths, "read_session", read_session)
    with pytest.raises(AssertionError):
        _run(monkeypatch, capsys, "who", "--channel", "alpha")

    assert seen == [_PARENT]


def test_a_missing_canonical_channel_is_no_window(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)
    key = _claude(monkeypatch)
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"claude"}))
    files.bind_primary(paths, key, "alpha", _PARENT)
    seen: list[str] = []

    def read_session(self, selector):
        seen.append(selector)
        raise AssertionError(selector)

    monkeypatch.setattr(Paths, "read_session", read_session)
    status, _out, err = _run(monkeypatch, capsys, "who", "--channel", "beta")

    assert status == 3
    assert err.startswith("no_window:")
    assert seen == []


def test_a_noncanonical_channel_is_invalid_input(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)
    key = _claude(monkeypatch)
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"claude"}))
    files.bind_primary(paths, key, "alpha", _PARENT)
    seen: list[str] = []

    def read_session(self, selector):
        seen.append(selector)
        raise AssertionError(selector)

    monkeypatch.setattr(Paths, "read_session", read_session)
    status, _out, err = _run(monkeypatch, capsys, "who", "--channel", "Bad")

    assert status == 3
    assert err.startswith("invalid_input")
    assert seen == []


def test_a_named_board_outside_the_two_entry_scan_still_resolves(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)
    key = _claude(monkeypatch)
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"claude"}))
    third = "gamma-window-4@h4"
    files.bind_primary(paths, key, "alpha", _PARENT)
    files.bind_primary(paths, key, "beta", _HELPER)
    files.bind_primary(paths, key, "gamma", third)
    seen: list[str] = []

    def read_session(self, selector):
        seen.append(selector)
        raise AssertionError(selector)

    monkeypatch.setattr(Paths, "read_session", read_session)
    with pytest.raises(AssertionError):
        _run(monkeypatch, capsys, "who", "--channel", "gamma")

    assert seen == [third]


def test_who_names_channel_when_several_boards_are_bound(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)
    key = _claude(monkeypatch)
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"claude"}))
    files.bind_primary(paths, key, "alpha", _PARENT)
    files.bind_primary(paths, key, "beta", _HELPER)

    status, _out, err = _run(monkeypatch, capsys, "who")

    assert status == 3
    assert err.startswith("pick_board:")
    assert "--channel" in err
    assert "--board" not in err
    assert _ID not in _texts(paths)


def test_selector_bound_to_another_key_is_other_window(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)
    _claude(monkeypatch)
    files.bind_helper(paths, "b" * 32, _FOREIGN)
    seen: list[str] = []

    def read_session(self, selector):
        seen.append(selector)
        raise AssertionError("selector owned by another key was loaded")

    monkeypatch.setattr(Paths, "read_session", read_session)
    status, _out, err = _run(monkeypatch, capsys, "--as", _FOREIGN, "whoami")

    assert status == 2
    assert "identity_conflict" in err and "other_window" in err
    assert "own identity" in err
    assert seen == []


def test_inherited_selector_bound_to_another_key_is_other_window(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)
    _claude(monkeypatch)
    files.bind_helper(paths, "c" * 32, _FOREIGN)
    monkeypatch.setenv("BOARD_AS", _FOREIGN)

    status, _out, err = _run(monkeypatch, capsys, "whoami")

    assert status == 2
    assert "identity_conflict" in err and "other_window" in err


def test_explicit_selector_does_not_read_a_bad_window_directory(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)
    key = _claude(monkeypatch)
    files.bind_primary(paths, key, "board", _PARENT)
    bad = paths.state / "windows" / key / "Bad"
    bad.write_text("not-a-selector\n", encoding="utf-8")
    paths.save_session(Session("parent-window-1", "h1", _SECRET))
    seen: list[str] = []

    class _Reached:
        def __init__(self, *_args, **_kwargs) -> None:
            seen.append("client")

        def request(self, *_args, **_kwargs):
            raise RuntimeError("reached the listener")

    def read_session(self, selector):
        seen.append(selector)
        return Session("parent-window-1", "h1", _SECRET)

    monkeypatch.setattr(Paths, "read_session", read_session)
    monkeypatch.setattr(cli, "Client", _Reached)
    with pytest.raises(RuntimeError, match="reached the listener"):
        _run(monkeypatch, capsys, "--as", _PARENT, "whoami")

    assert seen == [_PARENT, "client"]


def test_explicit_flag_and_environment_must_agree(monkeypatch, capsys, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("BOARD_AS", _PARENT)

    status, _out, err = _run(monkeypatch, capsys, "--as", _HELPER, "whoami")

    assert status == 2
    assert err.startswith("identity_conflict")


def test_shared_key_helper_is_not_replaced_by_the_parent(monkeypatch, capsys, tmp_path):
    paths = _isolate(monkeypatch, tmp_path)
    key = _claude(monkeypatch)
    files.bind_primary(paths, key, "board", _PARENT)
    files.bind_helper(paths, key, _HELPER)
    seen: list[str] = []

    def read_session(self, selector):
        seen.append(selector)
        raise AssertionError(selector)

    monkeypatch.setattr(Paths, "read_session", read_session)
    with pytest.raises(AssertionError):
        _run(monkeypatch, capsys, "--as", _HELPER, "whoami")

    assert seen == [_HELPER]


def _serve_whoami(path, stop: threading.Event, ready: threading.Event, accepted: list[bool]) -> None:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    body = json.dumps({
        "name": "parent-window-1",
        "handle": "h1",
        "kind": "claude",
        "channels": ["alpha"],
        "joined_by": None,
    }).encode()
    preface = (
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
        + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n"
    )
    pending_body = b'{"entries": []}'
    pending_preface = preface.replace(str(len(body)).encode(), str(len(pending_body)).encode(), 1)
    refused = b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    try:
        sock.bind(str(path))
        sock.listen(1)
        sock.settimeout(0.2)
        ready.set()
        while not stop.is_set():
            try:
                conn, _addr = sock.accept()
            except TimeoutError:
                continue
            conn.settimeout(2)
            received = b""
            while b"\r\n\r\n" not in received:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                received += chunk
            head = received.split(b"\r\n\r\n", 1)[0]
            pending = b"GET /pending " in head
            ok = (pending or b"GET /whoami " in head) and f"Bearer {_PARENT}.{_SECRET}".encode() in head
            accepted.append(ok)
            reply = (pending_preface + pending_body) if pending else (preface + body)
            conn.sendall(reply if ok else refused)
            conn.close()
    finally:
        sock.close()


def test_eligible_selection_reaches_a_unix_listener(monkeypatch, capsys, caplog):
    for name in (
        "BOARD_AS", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID",
        "CODEX_SANDBOX", "CURSOR_AGENT",
    ):
        monkeypatch.delenv(name, raising=False)
    paths = Paths()
    key = _claude(monkeypatch)
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"claude"}))
    files.bind_primary(paths, key, "alpha", _PARENT)
    paths.save_session(Session("parent-window-1", "h1", _SECRET))
    stop, ready = threading.Event(), threading.Event()
    accepted: list[bool] = []
    thread = threading.Thread(
        target=_serve_whoami, args=(paths.socket, stop, ready, accepted), daemon=True,
    )
    thread.start()
    assert ready.wait(MUST_HAPPEN)
    try:
        status, out, err = _run(monkeypatch, capsys, "--json", "whoami")
        leaked = _SECRET in out or _SECRET in err or _SECRET in caplog.text
        leaked = leaked or _ID in out or _ID in err or _ID in caplog.text
        for path in paths.state.rglob("*"):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            leaked = leaked or _ID in text or (path.name != _PARENT and _SECRET in text)
        assert status == 0
        assert accepted == [True, True]
        assert json.loads(out)["name"] == "parent-window-1"
        assert not leaked
    finally:
        stop.set()
        thread.join(timeout=2)


def test_owner_startup_is_unchanged_without_a_marker(monkeypatch, capsys, tmp_path):
    from agent_board import cli_lifecycle, cli_owner

    _isolate(monkeypatch, tmp_path)
    actions: list[str] = []
    monkeypatch.setattr(cli_lifecycle, "_ensure_listener", lambda *_: actions.append("start"))
    monkeypatch.setattr(cli_owner, "open_board", lambda *args, **kwargs: actions.append("open"))
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)

    status, out, err = _run(monkeypatch, capsys, "up")

    assert status == 0
    assert actions == ["start", "open"]
    assert out == "Opened the board.\n"
    assert "no_window" not in err and "explicit_identity" not in err
