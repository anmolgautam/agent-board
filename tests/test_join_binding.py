"""Ordinary joins publish one verified local board selection."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys

import pytest

from agent_board import cli, cli_identity, reachability, window, window_files as files
from agent_board.client import Unreachable
from agent_board.errors import Busy, IdentityConflict, InvalidInput
from agent_board.paths import Paths, Session
from helpers_server import http_board

_RAW_ID = "synthetic-join-window-id"
_OTHER_KEY = "b" * 32
_PRIOR = "earlier-window@abc"
_NEW = "new-window@def"
_SECRET = "1234abcd" * 8


@pytest.fixture(autouse=True)
def join_env(monkeypatch, git_root):
    monkeypatch.chdir(git_root)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", _RAW_ID)


@pytest.fixture
def local():
    key = window.detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _RAW_ID}).key
    assert key is not None
    return Paths(), key


@pytest.fixture
def reply(monkeypatch):
    calls = []
    membership = {"name": "new-window", "handle": "def", "kind": "claude", "channels": ["alpha"], "joined_by": None}

    def request(client, method, route, **fields):
        proof = client._session
        calls.append((method, route, proof, fields))
        if (method, route) == ("POST", "/join"):
            return {"name": "new-window", "handle": "def", "secret": _SECRET}
        if (method, route) == ("GET", "/whoami"):
            assert proof == Session("new-window", "def", _SECRET)
            return membership.copy()
        if (method, route) == ("GET", "/pending"):
            return {"entries": []}
        pytest.fail(f"Unexpected request {method} {route}")

    monkeypatch.setattr(cli.Client, "request", request)
    return calls, membership


def run(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["board", *args])
    try:
        status = cli.main()
    except SystemExit as error:
        status = error.code
    output = capsys.readouterr()
    for sentinel in (_RAW_ID, _SECRET):
        assert sentinel not in output.out + output.err
    err = output.err
    for kind in ("claude", "codex"):  # Every join ends with this; test_join_reachability.py checks it.
        err = err.replace(reachability.note(kind, ""), "")
    return status, output.out.strip(), err.strip()


def assert_binding_warning(stderr, caplog, code):
    assert "warning" in stderr.lower() and code in stderr
    assert caplog.messages.count(f"join_binding_skipped {code}") == 1
    assert _RAW_ID not in caplog.text and _SECRET not in caplog.text


def metadata(paths):
    candidates = list((paths.state / "windows").rglob("*"))
    candidates.extend(path for path in paths.sessions.glob("*") if path.suffix in {".window", ".intent", ".handoff"})
    contents = b"\n".join(path.read_bytes() for path in candidates if path.is_file())
    for sentinel in (_RAW_ID, _SECRET):
        assert sentinel.encode() not in contents


def make_eligible(monkeypatch):
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"claude"}))


def test_bare_join_ignores_existing_implicit_selector_and_authenticates_new_session(monkeypatch, capsys, local, reply):
    paths, key = local
    calls, _ = reply
    make_eligible(monkeypatch)
    files.bind_primary(paths, key, "beta", _PRIOR)

    assert run(monkeypatch, capsys, "join", "new-window") == (0, f"board --as {_NEW}", "")
    assert [(method, route) for method, route, _, _ in calls] == [("POST", "/join"), ("GET", "/whoami")]
    assert calls[0][2] is None
    assert calls[0][3]["kind"] == "claude"
    assert paths.read_session(_NEW) == Session("new-window", "def", _SECRET)
    assert files.selected_for(paths, key, "alpha") == _NEW
    assert files.selected_for(paths, key, "beta") == _PRIOR
    metadata(paths)


@pytest.mark.parametrize("flag", ["--board", "--channel"])
def test_explicit_board_flags_use_existing_wire_field_and_authenticated_canonical_name(monkeypatch, capsys, local, reply, flag):
    paths, key = local
    calls, _ = reply

    assert run(monkeypatch, capsys, "join", "new-window", "--kind", "claude", flag, "alpha") == (0, f"board --as {_NEW}", "")
    assert calls[0][3]["channels"] == ["alpha"]
    assert not {"board", "window", "proof_hash"} & calls[0][3].keys()
    assert files.boards_for(paths, key) == ("alpha",)
    assert files.selected_for(paths, key, "alpha") == _NEW
    metadata(paths)


def test_nested_markers_require_explicit_kind_and_never_bind(monkeypatch, capsys, local, reply):
    paths, key = local
    calls, _ = reply
    monkeypatch.setenv("CODEX_THREAD_ID", _RAW_ID)

    status, _, err = run(monkeypatch, capsys, "join", "new-window")
    assert status != 0 and err
    assert calls == []
    assert run(monkeypatch, capsys, "join", "new-window", "--kind", "claude") == (0, f"board --as {_NEW}", "")
    assert len(calls) == 1
    assert files.owner_key(paths, _NEW) is None
    assert files.boards_for(paths, key) == ()


def test_conflicting_kind_is_refused_before_request(monkeypatch, capsys, reply):
    calls, _ = reply

    status, _, err = run(monkeypatch, capsys, "join", "new-window", "--kind", "codex")

    assert status != 0 and err.startswith("kind_mismatch")
    assert calls == []


@pytest.mark.parametrize("eligible", [False, True])
def test_second_ordinary_join_preserves_first_forward_selection(monkeypatch, capsys, caplog, local, reply, eligible):
    paths, key = local
    calls, _ = reply
    files.bind_primary(paths, key, "alpha", _PRIOR)
    if eligible:
        make_eligible(monkeypatch)

    status, out, err = run(monkeypatch, capsys, "join", "new-window", "--kind", "claude", "--channel", "alpha")

    assert len(calls) == 2
    assert files.selected_for(paths, key, "alpha") == _PRIOR
    assert (status, out) == (0, f"board --as {_NEW}")
    if eligible:
        assert_binding_warning(err, caplog, "identity_conflict")
    else:
        assert err == ""
    assert files.owner_key(paths, _NEW) is None
    assert not (paths.sessions / f"{_NEW}.intent").exists()
    assert run(monkeypatch, capsys, "--as", _NEW, "whoami")[0] == 0
    metadata(paths)


def foreign_board_entry(paths, key, board):
    files.bind_primary(paths, _OTHER_KEY, board, _PRIOR)
    foreign = paths.state / "windows" / _OTHER_KEY / board
    local_entry = paths.state / "windows" / key / board
    local_entry.parent.mkdir(mode=0o700)
    os.link(foreign, local_entry)
    return local_entry


@pytest.mark.parametrize("flag", ["--board", "--channel"])
def test_explicit_board_with_foreign_owner_is_refused_before_request(monkeypatch, capsys, local, reply, flag):
    paths, key = local
    calls, _ = reply
    local_entry = foreign_board_entry(paths, key, "alpha")

    status, _, err = run(monkeypatch, capsys, "join", "new-window", "--kind", "claude", flag, "alpha")

    assert status != 0 and err.startswith("identity_conflict: other_window")
    assert calls == []
    assert local_entry.read_text() == _PRIOR + "\n"
    assert files.selected_for(paths, _OTHER_KEY, "alpha") == _PRIOR


@pytest.mark.parametrize("eligible", [False, True])
def test_foreign_owner_without_board_flag_is_checked_after_authentication(monkeypatch, capsys, caplog, local, reply, eligible):
    paths, key = local
    calls, _ = reply
    local_entry = foreign_board_entry(paths, key, "alpha")
    if eligible:
        make_eligible(monkeypatch)

    status, out, err = run(monkeypatch, capsys, "join", "new-window", "--kind", "claude")

    assert [(method, route) for method, route, _, _ in calls] == [("POST", "/join"), ("GET", "/whoami")]
    assert local_entry.read_text() == _PRIOR + "\n"
    assert files.owner_key(paths, _NEW) is None
    assert (status, out) == (0, f"board --as {_NEW}")
    assert_binding_warning(err, caplog, "identity_conflict")
    assert run(monkeypatch, capsys, "--as", _NEW, "whoami")[0] == 0


@pytest.mark.parametrize("with_board", [False, True], ids=["post-auth", "preflight"])
def test_malformed_board_entry_keeps_explicit_join_working(monkeypatch, capsys, caplog, local, reply, with_board):
    paths, key = local
    calls, _ = reply
    make_eligible(monkeypatch)
    files.bind_primary(paths, key, "alpha", _PRIOR)
    (paths.sessions / f"{_PRIOR}.window").unlink()
    flags = ("--channel", "alpha") if with_board else ()

    status, out, err = run(monkeypatch, capsys, "join", "new-window", "--kind", "claude", *flags)

    assert (status, out) == (0, f"board --as {_NEW}")
    assert_binding_warning(err, caplog, "identity_conflict")
    assert files.owner_key(paths, _NEW) is None
    routes = [route for _, route, _, _ in calls]
    assert routes == (["/join"] if with_board else ["/join", "/whoami"])
    assert run(monkeypatch, capsys, "--as", _NEW, "whoami")[0] == 0


def test_board_entry_owner_distinguishes_missing_and_malformed_entries(local):
    paths, key = local
    assert files.board_entry_owner(paths, key, "alpha") is None
    assert not (paths.state / "windows").exists()
    with pytest.raises(InvalidInput):
        files.board_entry_owner(paths, key, "#Legacy")

    files.bind_primary(paths, key, "alpha", _PRIOR)
    assert files.board_entry_owner(paths, key, "alpha") == key
    entry = paths.state / "windows" / key / "alpha"
    for malformed in (b"\xff\n", b"bad selector\n"):
        entry.write_bytes(malformed)
        with pytest.raises(IdentityConflict):
            files.board_entry_owner(paths, key, "alpha")
        assert entry.read_bytes() == malformed


@pytest.mark.parametrize("channel", ["#Legacy", "Upper", "a" * 33, "under_score"])
def test_legacy_board_is_explicit_only(monkeypatch, capsys, local, reply, channel):
    paths, key = local
    calls, identity = reply
    identity["channels"] = [channel]

    assert run(monkeypatch, capsys, "join", "new-window", "--kind", "claude", "--channel", channel) == (0, f"board --as {_NEW}", "")
    assert len(calls) == 2
    assert files.boards_for(paths, key) == ()
    assert files.owner_key(paths, _NEW) is None
    assert run(monkeypatch, capsys, "--as", _NEW, "whoami")[0] == 0


@pytest.mark.parametrize("channels", [[], ["alpha", "beta"], "alpha", [42], [""]])
def test_only_one_nonempty_string_membership_can_publish(monkeypatch, capsys, caplog, local, reply, channels):
    paths, key = local
    _, identity = reply
    identity["channels"] = channels
    make_eligible(monkeypatch)

    status, out, err = run(monkeypatch, capsys, "join", "new-window", "--kind", "claude")

    assert (status, out) == (0, f"board --as {_NEW}")
    assert_binding_warning(err, caplog, "invalid_response")
    assert files.boards_for(paths, key) == ()
    assert files.owner_key(paths, _NEW) is None
    assert paths.read_session(_NEW) == Session("new-window", "def", _SECRET)


@pytest.mark.parametrize("eligible", [False, True])
def test_whoami_failure_leaves_the_explicit_session_saved(monkeypatch, capsys, caplog, local, reply, eligible):
    paths, key = local
    request = cli.Client.request
    if eligible:
        make_eligible(monkeypatch)

    def no_membership(client, method, route, **fields):
        if route == "/whoami":
            raise Unreachable(socket_absent=True)
        return request(client, method, route, **fields)

    with monkeypatch.context() as phase:
        phase.setattr(cli.Client, "request", no_membership)
        status, raw, err = run(phase, capsys, "--json", "join", "new-window", "--kind", "claude")

    assert status == 0
    assert json.loads(raw) == {"name": "new-window", "handle": "def", "prefix": f"board --as {_NEW}"}
    assert json.loads(err)["code"] == "unreachable"
    assert_binding_warning(err, caplog, "unreachable")
    assert paths.read_session(_NEW) == Session("new-window", "def", _SECRET)
    assert files.boards_for(paths, key) == ()
    assert run(monkeypatch, capsys, "--as", _NEW, "whoami")[0] == 0


@pytest.mark.parametrize("eligible", [False, True])
def test_binding_lock_contention_preserves_join_receipt(monkeypatch, capsys, caplog, local, reply, eligible):
    paths, key = local
    if eligible:
        make_eligible(monkeypatch)

    def busy_lock(*args, **kwargs):
        raise Busy()

    monkeypatch.setattr(files, "_lock_file", busy_lock)
    status, out, err = run(monkeypatch, capsys, "join", "new-window", "--kind", "claude")

    assert (status, out) == (0, f"board --as {_NEW}")
    assert_binding_warning(err, caplog, "busy")
    assert paths.read_session(_NEW) == Session("new-window", "def", _SECRET)
    assert files.boards_for(paths, key) == ()


@pytest.mark.parametrize("lock_kind", ["wide-mode", "symlink"])
def test_invalid_binding_lock_preserves_join_receipt(monkeypatch, capsys, caplog, local, reply, lock_kind):
    paths, key = local
    directory = paths.state / "windows" / key
    directory.parent.mkdir(mode=0o700)
    directory.mkdir(mode=0o700)
    lock = directory / ".lock"
    if lock_kind == "wide-mode":
        lock.touch()
        lock.chmod(0o644)
    else:
        target = directory / ".unused"
        target.touch()
        lock.symlink_to(target)

    status, out, err = run(monkeypatch, capsys, "join", "new-window", "--kind", "claude")

    assert (status, out) == (0, f"board --as {_NEW}")
    assert_binding_warning(err, caplog, "local_files")
    assert paths.read_session(_NEW) == Session("new-window", "def", _SECRET)
    assert files.selected_for(paths, key, "alpha") is None


@pytest.mark.parametrize("eligible", [False, True])
def test_first_primary_published_during_join_is_preserved(monkeypatch, capsys, caplog, local, reply, eligible):
    paths, key = local
    bind = files.bind_primary
    if eligible:
        make_eligible(monkeypatch)

    def concurrent_bind(paths, key, board, selector):
        bind(paths, key, board, _PRIOR)
        bind(paths, key, board, selector)

    monkeypatch.setattr(cli.cli_identity, "bind_primary", concurrent_bind)
    status, out, err = run(monkeypatch, capsys, "join", "new-window", "--kind", "claude")

    assert files.selected_for(paths, key, "alpha") == _PRIOR
    assert paths.read_session(_NEW) == Session("new-window", "def", _SECRET)
    assert (status, out) == (0, f"board --as {_NEW}")
    assert_binding_warning(err, caplog, "identity_conflict")
    assert files.owner_key(paths, _NEW) is None


def test_interruption_between_reverse_and_forward_is_explicit_only(monkeypatch, capsys, caplog, local, reply):
    paths, key = local
    make_eligible(monkeypatch)
    original_link = os.link
    target = paths.state / "windows" / key / "alpha"

    def pause_forward(source, destination, **kwargs):
        if Path(destination) == target:
            assert files.owner_key(paths, _NEW) == key
            raise OSError("synthetic publication interruption")
        return original_link(source, destination, **kwargs)

    with monkeypatch.context() as phase:
        phase.setattr(os, "link", pause_forward)
        status, out, err = run(phase, capsys, "join", "new-window", "--kind", "claude")
    assert (status, out) == (0, f"board --as {_NEW}")
    assert_binding_warning(err, caplog, "local_files")
    assert files.selected_for(paths, key, "alpha") is None
    assert files.owner_key(paths, _NEW) == key
    assert run(monkeypatch, capsys, "whoami")[0] != 0
    assert run(monkeypatch, capsys, "--as", _NEW, "whoami")[0] == 0
    metadata(paths)


def test_helper_requires_explicit_parent_and_never_calls_bind_primary(monkeypatch, capsys, local, reply):
    paths, key = local
    calls, _ = reply
    make_eligible(monkeypatch)
    files.bind_primary(paths, key, "alpha", _PRIOR)
    paths.save_session(Session("earlier-window", "abc", _SECRET))

    def unexpected(*args):
        pytest.fail("A helper join attempted primary binding")

    monkeypatch.setattr(cli.cli_identity, "bind_primary", unexpected)
    assert run(monkeypatch, capsys, "join", "new-window", "--kind", "codex", "--helper")[0] != 0
    assert calls == []
    assert run(monkeypatch, capsys, "--as", _PRIOR, "join", "new-window", "--kind", "codex", "--helper") == (0, f"board --as {_NEW}", "")
    assert len(calls) == 1 and calls[0][2].name == "earlier-window" and calls[0][3]["helper"] is True
    assert files.selected_for(paths, key, "alpha") == _PRIOR
    assert files.owner_key(paths, _NEW) is None


def test_real_join_and_resume_keep_legacy_wire_and_receipts(monkeypatch, capsys, local, http_board):
    paths, key = local
    monkeypatch.chdir(http_board.repo)

    status, raw, err = run(monkeypatch, capsys, "--json", "join", "claude-builder", "--kind", "claude", "--board", "alpha")
    assert status == 0 and err == ""
    receipt = json.loads(raw)
    selector = f"claude-builder@{receipt['handle']}"
    assert receipt == {"name": "claude-builder", "handle": receipt["handle"], "prefix": f"board --as {selector}"}
    assert files.selected_for(paths, key, "alpha") == selector

    status, raw, err = run(monkeypatch, capsys, "join", "claude-builder", "--kind", "claude", "--resume", receipt["handle"])
    assert status == 0 and err == ""
    resumed = raw.removeprefix("board --as ")
    assert resumed != selector and resumed.startswith("claude-builder@")
    assert run(monkeypatch, capsys, "--as", resumed, "whoami")[0] == 0
    metadata(paths)


def test_bind_first_excludes_concurrent_marker(local, monkeypatch):
    paths, key = local
    original_link = os.link
    checked = False

    def mark_during_reverse(source, destination, **kwargs):
        nonlocal checked
        if Path(destination) == paths.sessions / f"{_NEW}.window":
            checked = True
            with pytest.raises(IdentityConflict):
                files.mark_handoff(paths, "alpha", _NEW)
        return original_link(source, destination, **kwargs)

    monkeypatch.setattr(os, "link", mark_during_reverse)
    files.bind_helper(paths, key, _NEW)

    assert checked
    assert files.owner_key(paths, _NEW) == key
    assert not (paths.sessions / f"{_NEW}.handoff").exists()


def test_marker_rechecks_owner_after_waiting_for_intent_lock(local, monkeypatch):
    paths, key = local
    files.mark_handoff(paths, "alpha", _NEW)
    original_lock = files._lock_file

    @contextmanager
    def adopt_before_marker_lock(path, **kwargs):
        if path == paths.sessions / f"{_NEW}.intent":
            files.adopt_handoff(paths, key, "alpha", _NEW)
        with original_lock(path, **kwargs):
            yield

    monkeypatch.setattr(files, "_lock_file", adopt_before_marker_lock)

    with pytest.raises(IdentityConflict):
        files.mark_handoff(paths, "alpha", _NEW)
    assert files.owner_key(paths, _NEW) == key
    assert files.selected_for(paths, key, "alpha") == _NEW
    assert not (paths.sessions / f"{_NEW}.handoff").exists()


def test_ordinary_join_binding_is_what_selector_recovery_reads(monkeypatch, capsys, local, reply):
    paths, key = local
    env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _RAW_ID}

    assert run(monkeypatch, capsys, "join", "new-window", "--kind", "claude") == (0, f"board --as {_NEW}", "")

    assert not window.detect_window(env).eligible
    assert cli_identity.recover_selector(env, paths, "new-window", "claude") == _NEW
    with pytest.raises(cli_identity.NoWindow):
        cli_identity.recover_selector({"CURSOR_AGENT": "1"}, paths, "new-window", "cursor")
    metadata(paths)
