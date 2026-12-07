"""Exercise owner credential publication across interruptions on a disposable board."""

from contextlib import closing
from email.message import Message
import subprocess
import sys

import pytest

from agent_board.auth import RequestAuth, Unauthorized
from agent_board.clock import FakeClock
from agent_board.errors import BoardError
from agent_board.paths import Paths
from agent_board.store import Store


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARD_HOME", str(tmp_path))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    return Paths()


def _headers(auth, token):
    value = auth.exchange(auth.open(token), port=7400)
    headers = Message()
    headers["Cookie"] = value.split(";", 1)[0]
    return headers


def _interrupt(*args):
    raise OSError("simulated interruption")


@pytest.mark.parametrize("after_commit", [False, True])
def test_restart_finishes_committed_rotation_only(paths, monkeypatch, after_commit):
    clock = FakeClock(20)
    with closing(Store(paths.db, clock=clock)) as store:
        auth = RequestAuth(store, None, paths=paths)
        original = paths.owner_token()
        headers = _headers(auth, original)
        with monkeypatch.context() as patch:
            if after_commit:
                patch.setattr(paths, "publish_pending_owner", _interrupt)
            else:
                patch.setattr(store, "rotate_owner", _interrupt)
            with pytest.raises(BoardError) as failure:
                auth.open(original, rotate=True)
            assert failure.value.code == ("rotation_pending" if after_commit else "rotation_failed")
        if after_commit:
            with pytest.raises(Unauthorized):
                auth.browser_owner(headers, 7400)
    with closing(Store(paths.db, clock=clock)) as store:
        auth = RequestAuth(store, None, paths=paths)
        token = paths.owner_token()
        changed = token != original
        assert changed == after_commit
        pending = paths.pending_owner() is not None
        assert not pending
        if after_commit:
            with pytest.raises(Unauthorized):
                auth.browser_owner(headers, 7400)
            with pytest.raises(Unauthorized):
                auth.open(original)
        else:
            assert auth.browser_owner(headers, 7400).name == "owner"
        assert auth.browser_owner(_headers(auth, token), 7400).name == "owner"


def test_cookie_publication_failure_keeps_prior_browser(paths, monkeypatch):
    with closing(Store(paths.db)) as store:
        auth = RequestAuth(store, None, paths=paths)
        token = paths.owner_token()
        headers = _headers(auth, token)
        code = auth.open(token)
        with monkeypatch.context() as patch:
            patch.setattr(paths, "save_owner_cookies", _interrupt)
            with pytest.raises(OSError):
                auth.exchange(code, port=7400)
        assert auth.browser_owner(headers, 7400).name == "owner"
        assert auth.browser_owner(_headers(auth, token), 7400).name == "owner"


@pytest.mark.parametrize(("step", "committed"), [
    ("before_stage", False), ("stage_owner", False), ("rotate_owner", True),
    ("save_owner_cookies", True), ("publish_pending_owner", True),
])
def test_process_exit_at_publication_boundary(paths, step, committed):
    with closing(Store(paths.db)) as store:
        auth = RequestAuth(store, None, paths=paths)
        token = paths.owner_token()
        browser = _headers(auth, token)

    child = """
import os, sys
from agent_board.auth import RequestAuth
from agent_board.paths import Paths
from agent_board.store import Store

paths = Paths()
store = Store(paths.db)
auth = RequestAuth(store, None, paths=paths)
step = sys.argv[1]
obj = store if step == 'rotate_owner' else paths
method = 'stage_owner' if step == 'before_stage' else step
original = getattr(obj, method)

def interrupted(*args):
    if step != 'before_stage':
        original(*args)
    os._exit(73)

setattr(obj, method, interrupted)
auth.open(paths.owner_token(), rotate=True)
"""
    result = subprocess.run([sys.executable, "-c", child, step], capture_output=True, timeout=15)
    assert result.returncode == 73
    if paths.pending_owner() is not None:
        assert (paths.home / "tokens" / "owner-pending").stat().st_mode & 0o777 == 0o600
    with closing(Store(paths.db)) as store:
        auth = RequestAuth(store, None, paths=paths)
        recovered = paths.owner_token()
        changed = recovered != token
        assert changed == committed
        staged = paths.pending_owner() is not None
        assert not staged
        if committed:
            with pytest.raises(Unauthorized):
                auth.browser_owner(browser, 7400)
        else:
            assert auth.browser_owner(browser, 7400).name == "owner"
        assert auth.browser_owner(_headers(auth, recovered), 7400).name == "owner"


@pytest.mark.parametrize("operation", ["open", "owner_for_proof"])
def test_next_terminal_operation_publishes_committed_generation(paths, monkeypatch, operation):
    with closing(Store(paths.db)) as store:
        auth = RequestAuth(store, None, paths=paths)
        original = paths.owner_token()
        browser = _headers(auth, original)
        with monkeypatch.context() as patch:
            patch.setattr(paths, "publish_pending_owner", _interrupt)
            with pytest.raises(BoardError):
                auth.open(original, rotate=True)
        with pytest.raises(Unauthorized):
            getattr(auth, operation)(original)
        pending = paths.pending_owner() is not None
        assert not pending
        with pytest.raises(Unauthorized):
            auth.browser_owner(browser, 7400)
        current = paths.owner_token()
        assert auth.browser_owner(_headers(auth, current), 7400).name == "owner"


def test_uncommitted_rotation_preserves_browser_without_restart(paths, monkeypatch):
    with closing(Store(paths.db)) as store:
        auth = RequestAuth(store, None, paths=paths)
        original = paths.owner_token()
        browser = _headers(auth, original)
        monkeypatch.setattr(store, "rotate_owner", _interrupt)
        with pytest.raises(BoardError):
            auth.open(original, rotate=True)
        assert auth.browser_owner(browser, 7400).name == "owner"
        auth.open(original)
        unchanged = paths.owner_token() == original
        assert unchanged
        assert auth.browser_owner(browser, 7400).name == "owner"
        pending = paths.pending_owner() is not None
        assert not pending


@pytest.mark.parametrize("mode", [0o640, 0o604])
@pytest.mark.parametrize("filename,reader", [("owner", "owner_token"), ("owner-pending", "pending_owner")])
def test_owner_files_require_private_permissions(paths, mode, filename, reader):
    paths.save_owner_token("synthetic")
    paths.stage_owner("synthetic")
    (paths.home / "tokens" / filename).chmod(mode)
    with pytest.raises(BoardError) as failure:
        getattr(paths, reader)()
    assert failure.value.code == "owner_file_permissions"


def test_startup_publication_failure_reports_local_files(paths, monkeypatch):
    with closing(Store(paths.db)) as store:
        auth = RequestAuth(store, None, paths=paths)
        monkeypatch.setattr(paths, "publish_pending_owner", _interrupt)
        with pytest.raises(BoardError):
            auth.open(paths.owner_token(), rotate=True)
        with pytest.raises(BoardError) as failed:
            RequestAuth(store, None, paths=paths)
        assert failed.value.code == "local_files"
