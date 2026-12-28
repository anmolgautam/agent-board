"""Selector recovery by host window key: `join NAME --resume` without a handle.

Every refusal is fail closed: nothing is resumed, no session row changes and no window entry
moves. Tests use temporary state, synthetic window ids and synthetic agents only.
"""

from dataclasses import replace
import logging
import sqlite3

import pytest

from agent_board import cli_identity, window, window_files as files
from agent_board.clock import FakeClock
from agent_board.errors import BoardError, IdentityConflict, InvalidInput, NoSession, NotAllowed, SessionReplaced
from agent_board.paths import LocalFiles, Paths
from agent_board.store import Store
from agent_board.store_identity import RECOVER_QUIET_SECONDS, Session
from waits import MUST_HAPPEN

_RAW_ID = "synthetic-recover-window-id"
_OTHER_ID = "synthetic-other-window-id"
CLAUDE = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _RAW_ID}
CODEX = {"CODEX_THREAD_ID": _RAW_ID}
CURSOR = {"CURSOR_AGENT": "1"}


@pytest.fixture
def clock():
    return FakeClock(10_000.0)


@pytest.fixture
def store(tmp_path, clock):
    board = Store(tmp_path / "board.db", clock=clock)
    try:
        yield board
    finally:
        board.close()


@pytest.fixture
def paths(monkeypatch, tmp_path):
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
    return Paths()


def key_of(env):
    key = window.detect_window(env).key
    assert key is not None
    return key


def selector(session):
    return f"{session.name}@{session.handle}"


def sessions(db_path):
    with sqlite3.connect(db_path) as db:
        return db.execute("SELECT name,handle,ended_at,end_reason FROM sessions ORDER BY rowid").fetchall()


def no_secret_leaks(error, *secrets):
    text = f"{error!s} {error!r} {error.details!r}"
    for secret in (_RAW_ID, *secrets):
        assert secret not in text


def joined(store, paths, env, name="builder-claude", kind="claude", board="alpha"):
    """Join like the CLI does: issue a session, save it, and bind the window entry."""
    session = store.join(name, kind, channels=[board])
    paths.save_session(session)
    files.bind_primary(paths, key_of(env), board, selector(session))
    return session


# Store: the recover path on /join.

def test_recover_after_quiet_period_replaces_the_session(store, clock, tmp_path):
    old = store.join("builder-claude", "claude", channels=["alpha"])
    clock.advance(RECOVER_QUIET_SECONDS)
    new = store.recover(old, "claude")
    assert new.name == old.name and new.handle != old.handle and new.secret != old.secret
    assert store.authenticate(new).handle == new.handle
    with pytest.raises(SessionReplaced):
        store.authenticate(old)
    assert ("builder-claude", old.handle, clock.now(), "replaced") in sessions(tmp_path / "board.db")


def test_recover_quiet_period_covers_two_minutes_and_the_seen_flush_lag():
    assert RECOVER_QUIET_SECONDS == 150.0


@pytest.mark.parametrize("quiet", [0.0, 1.0, RECOVER_QUIET_SECONDS - 0.001])
def test_recover_refuses_an_identity_seen_recently(store, clock, tmp_path, quiet):
    old = store.join("builder-claude", "claude", channels=["alpha"])
    clock.advance(quiet)
    before = sessions(tmp_path / "board.db")
    with pytest.raises(IdentityConflict) as err:
        store.recover(old, "claude")
    assert err.value.details == {"reason": "active_elsewhere"}
    no_secret_leaks(err.value, old.secret)
    assert sessions(tmp_path / "board.db") == before
    assert store.authenticate(old).handle == old.handle


def test_recover_counts_the_latest_durable_seen_time(store, clock):
    old = store.join("builder-claude", "claude", channels=["alpha"])
    clock.advance(1000)
    assert store.touch_seen(old.name, old.handle, clock.now() - 10)
    with pytest.raises(IdentityConflict) as err:
        store.recover(old, "claude")
    assert err.value.details == {"reason": "active_elsewhere"}


def test_recover_counts_a_newer_observed_seen_time(store, clock):
    old = store.join("builder-claude", "claude", channels=["alpha"])
    clock.advance(1000)
    with pytest.raises(IdentityConflict) as err:
        store.recover(old, "claude", observed=clock.now() - 5)
    assert err.value.details == {"reason": "active_elsewhere"}
    with pytest.raises(IdentityConflict):
        store.recover(old, "claude", observed=float("nan"))
    assert store.recover(old, "claude", observed=clock.now() - 2000).name == old.name


def test_recover_refuses_an_unknown_or_future_seen_time(store, clock, tmp_path):
    old = store.join("builder-claude", "claude", channels=["alpha"])
    clock.advance(1000)
    for value in (None, clock.now() + 500):
        with sqlite3.connect(tmp_path / "board.db") as db:
            db.execute("UPDATE sessions SET last_seen=? WHERE handle=?", (value, old.handle))
        with pytest.raises(IdentityConflict) as err:
            store.recover(old, "claude")
        assert err.value.details == {"reason": "active_elsewhere"}
    assert store.authenticate(old).handle == old.handle


def test_recover_refuses_a_helper_identity(store, clock, tmp_path):
    parent = store.join("parent-claude", "claude", channels=["alpha"])
    child = store.join("helper-claude", "claude", parent=parent)
    clock.advance(10 * RECOVER_QUIET_SECONDS)
    before = sessions(tmp_path / "board.db")
    with pytest.raises(NotAllowed) as err:
        store.recover(child, "claude")
    assert err.value.details == {"reason": "helper"}
    no_secret_leaks(err.value, child.secret)
    assert sessions(tmp_path / "board.db") == before


def test_recover_needs_a_live_matching_proof(store, clock, tmp_path):
    old = store.join("builder-claude", "claude", channels=["alpha"])
    clock.advance(RECOVER_QUIET_SECONDS)
    with pytest.raises(NoSession):
        store.recover(replace(old, secret="00" * 32), "claude")
    with pytest.raises(InvalidInput):
        store.recover(old, "codex")
    before = sessions(tmp_path / "board.db")
    assert len(before) == 1 and before[0][2] is None
    store.recover(old, "claude")
    with pytest.raises(SessionReplaced):
        store.recover(old, "claude")


def test_explicit_handle_resume_still_works_while_active(store):
    old = store.join("builder-claude", "claude", channels=["alpha"])
    assert store.resume(old, "claude").name == old.name


# CLI side: find the selector from this window's own local binding.

@pytest.mark.parametrize("env,kind", [(CLAUDE, "claude"), (CODEX, "codex")])
def test_recover_selector_finds_the_one_binding_for_name(store, paths, env, kind):
    session = joined(store, paths, env, name=f"builder-{kind}", kind=kind)
    assert cli_identity.recover_selector(env, paths, f"builder-{kind}", kind) == selector(session)
    assert cli_identity.recover_selector(env, paths, f"Builder-{kind}", None) == selector(session)


@pytest.mark.parametrize("env", [
    {},
    CURSOR,
    {"CLAUDECODE": "1"},
    {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": ""},
    {**CLAUDE, "CODEX_THREAD_ID": _OTHER_ID},
    {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "\udcff"},
])
def test_recover_selector_without_a_host_key_is_no_window(store, paths, env):
    joined(store, paths, CLAUDE)
    with pytest.raises(cli_identity.NoWindow) as err:
        cli_identity.recover_selector(env, paths, "builder-claude", "claude" if env != CURSOR else "cursor")
    assert err.value.code == "no_window"
    no_secret_leaks(err.value)


def test_recover_selector_on_cursor_never_reads_local_state(paths, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("local window state read without a host key")

    monkeypatch.setattr(files, "selector_for_name", forbidden)
    with pytest.raises(cli_identity.NoWindow):
        cli_identity.recover_selector(CURSOR, paths, "builder-cursor", "cursor")
    assert not paths.state.exists()


def test_recover_selector_refuses_another_window_and_no_binding(store, paths):
    joined(store, paths, CLAUDE)
    other = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _OTHER_ID}
    for env, name in ((other, "builder-claude"), (CLAUDE, "someone-else")):
        with pytest.raises(cli_identity.NoWindow) as err:
            cli_identity.recover_selector(env, paths, name, "claude")
        assert err.value.details == {"reason": "no_binding"}


def test_recover_selector_refuses_a_kind_the_markers_contradict(store, paths):
    joined(store, paths, CLAUDE)
    with pytest.raises(window.KindMismatch):
        cli_identity.recover_selector(CLAUDE, paths, "builder-claude", "codex")


def test_recover_selector_refuses_two_bindings_and_helpers(store, paths):
    joined(store, paths, CLAUDE)
    files.bind_primary(paths, key_of(CLAUDE), "beta", "builder-claude@ffff")
    with pytest.raises(IdentityConflict) as err:
        cli_identity.recover_selector(CLAUDE, paths, "builder-claude", "claude")
    assert err.value.details == {"reason": "many_bindings"}
    files.mark_handoff(paths, "gamma", "helper-claude@abc")
    files.adopt_handoff(paths, key_of(CLAUDE), "gamma", "helper-claude@abc")
    with pytest.raises(NotAllowed) as err:
        cli_identity.recover_selector(CLAUDE, paths, "helper-claude", "claude")
    assert err.value.details == {"reason": "helper"}


# CLI side: rebinding the window entry after a resume or a reclaim.

def test_rebind_window_moves_the_entry_to_the_new_session(store, paths, clock):
    old = joined(store, paths, CLAUDE)
    clock.advance(RECOVER_QUIET_SECONDS)
    new = store.recover(old, "claude")
    assert cli_identity.rebind_window(CLAUDE, paths, selector(old), new) is None
    assert files.selected_for(paths, key_of(CLAUDE), "alpha") == selector(new)
    assert cli_identity.recover_selector(CLAUDE, paths, "builder-claude", "claude") == selector(new)


@pytest.mark.parametrize("env", [{}, CURSOR, {**CLAUDE, "CODEX_THREAD_ID": _OTHER_ID}])
def test_rebind_window_without_a_host_key_is_a_quiet_noop(paths, env):
    new = Session("builder-claude", "fed", "ab" * 32)
    assert cli_identity.rebind_window(env, paths, "builder-claude@abc", new) is None
    assert not paths.state.exists()


def test_rebind_window_with_nothing_bound_is_a_quiet_noop(paths):
    new = Session("builder-claude", "fed", "ab" * 32)
    assert cli_identity.rebind_window(CLAUDE, paths, "builder-claude@abc", new) is None
    assert files.owner_key(paths, "builder-claude@fed") is None


def test_rebind_window_reports_a_conflict_code_and_never_raises(store, paths, caplog):
    old = joined(store, paths, CLAUDE)
    other = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _OTHER_ID}
    new = Session(old.name, "fed", "cd" * 32)
    with caplog.at_level(logging.DEBUG):
        assert cli_identity.rebind_window(other, paths, selector(old), new) == "identity_conflict"
    assert files.selected_for(paths, key_of(CLAUDE), "alpha") == selector(old)
    for secret in (_RAW_ID, _OTHER_ID, old.secret, new.secret):
        assert secret not in caplog.text


def test_rebind_window_reports_local_file_failures(store, paths, monkeypatch):
    old = joined(store, paths, CLAUDE)
    new = Session(old.name, "fed", "cd" * 32)

    def broken(*args, **kwargs):
        raise OSError("synthetic failure")

    monkeypatch.setattr(files, "rebind", broken)
    assert cli_identity.rebind_window(CLAUDE, paths, selector(old), new) == LocalFiles.code


# The whole recovery on one window, as the CLI runs it in-process.

def recover_flow(store, paths, env, name, kind):
    found = cli_identity.recover_selector(env, paths, name, kind)
    proof = paths.read_session(found)
    new = store.recover(proof, kind)
    paths.save_session(new)
    assert cli_identity.rebind_window(env, paths, found, new) is None
    return found, new


def test_recovery_flow_one_binding_prints_a_new_selector(store, paths, clock):
    old = joined(store, paths, CLAUDE)
    clock.advance(RECOVER_QUIET_SECONDS)
    found, new = recover_flow(store, paths, CLAUDE, "builder-claude", "claude")
    assert found == selector(old)
    assert store.authenticate(new).name == "builder-claude"
    with pytest.raises(SessionReplaced):
        store.authenticate(old)
    clock.advance(RECOVER_QUIET_SECONDS)
    again, newer = recover_flow(store, paths, CLAUDE, "builder-claude", "claude")
    assert again == selector(new) and newer.handle not in {old.handle, new.handle}


def test_recovery_flow_active_elsewhere_resumes_nothing(store, paths, clock, tmp_path):
    old = joined(store, paths, CLAUDE)
    clock.advance(30)
    before = sessions(tmp_path / "board.db")
    with pytest.raises(IdentityConflict) as err:
        recover_flow(store, paths, CLAUDE, "builder-claude", "claude")
    assert err.value.details == {"reason": "active_elsewhere"}
    assert sessions(tmp_path / "board.db") == before
    assert files.selected_for(paths, key_of(CLAUDE), "alpha") == selector(old)


def test_recovery_flow_on_cursor_resumes_nothing(store, paths, clock, tmp_path):
    store.join("builder-cursor", "cursor", channels=["alpha"])
    clock.advance(RECOVER_QUIET_SECONDS)
    before = sessions(tmp_path / "board.db")
    with pytest.raises(cli_identity.NoWindow):
        recover_flow(store, paths, CURSOR, "builder-cursor", "cursor")
    assert sessions(tmp_path / "board.db") == before


def test_recovery_flow_for_a_helper_is_refused_by_the_store_too(store, paths, clock, tmp_path):
    parent = store.join("parent-claude", "claude", channels=["alpha"])
    child = store.join("helper-claude", "claude", parent=parent)
    paths.save_session(child)
    # A primary-shaped entry for a helper (for example a stale or hand-made one) is still refused.
    files.bind_primary(paths, key_of(CLAUDE), "alpha", selector(child))
    clock.advance(RECOVER_QUIET_SECONDS)
    before = sessions(tmp_path / "board.db")
    with pytest.raises(NotAllowed) as err:
        recover_flow(store, paths, CLAUDE, "helper-claude", "claude")
    assert err.value.details == {"reason": "helper"}
    assert sessions(tmp_path / "board.db") == before


def test_recovery_flow_never_puts_secrets_in_errors(store, paths, clock):
    old = joined(store, paths, CLAUDE)
    clock.advance(1)
    for attempt in (
        lambda: recover_flow(store, paths, CLAUDE, "builder-claude", "claude"),
        lambda: recover_flow(store, paths, CURSOR, "builder-claude", "claude"),
    ):
        with pytest.raises(BoardError) as err:
            attempt()
        no_secret_leaks(err.value, old.secret)


# Races: real processes on one board file and one window directory.

def _recover_worker(db_path, timestamp, old, barrier, results):
    from agent_board.clock import FakeClock
    from agent_board.errors import BoardError
    from agent_board.store import Store

    store = Store(db_path, clock=FakeClock(timestamp))
    try:
        barrier.wait(timeout=MUST_HAPPEN)
        try:
            new = store.recover(old, "claude")
        except BoardError as error:
            results.put(error.code)
        else:
            results.put(f"{new.name}@{new.handle}")
    finally:
        store.close()


def _rebind_worker(state, key, old, new, barrier, results):
    import os

    from agent_board import window_files
    from agent_board.errors import BoardError
    from agent_board.paths import Paths

    os.environ["BOARD_STATE"] = state
    os.environ["BOARD_HOME"] = state + "-home"
    barrier.wait(timeout=MUST_HAPPEN)
    try:
        moved = window_files.rebind(Paths(), key, old, new)
    except BoardError as error:
        results.put((new, error.code))
    else:
        results.put((new, "moved" if moved else "unbound"))


def _race(target, rows):
    import multiprocessing
    from time import monotonic

    context = multiprocessing.get_context("spawn")
    barrier, results = context.Barrier(len(rows)), context.Queue()
    workers = [context.Process(target=target, args=(*row, barrier, results)) for row in rows]
    try:
        for worker in workers:
            worker.start()
        deadline = monotonic() + 30
        outcomes = [results.get(timeout=max(0.0, deadline - monotonic())) for _ in workers]
        for worker in workers:
            worker.join(timeout=max(0.0, deadline - monotonic()))
            assert worker.exitcode == 0
        return outcomes
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=2)
        results.close()


def test_six_processes_racing_one_recovery_leave_one_live_session(store, clock, tmp_path):
    old = store.join("builder-claude", "claude", channels=["alpha"])
    now = clock.now() + RECOVER_QUIET_SECONDS
    outcomes = _race(_recover_worker, [(tmp_path / "board.db", now, old)] * 6)
    winners = [outcome for outcome in outcomes if "@" in outcome]
    assert len(winners) == 1
    assert sorted(set(outcomes) - set(winners)) == ["session_replaced"]
    rows = sessions(tmp_path / "board.db")
    assert [row[1] for row in rows if row[2] is None] == [winners[0].partition("@")[2]]
    assert len(rows) == 2


def test_processes_racing_rebinds_to_different_sessions_leave_one_entry(store, paths):
    old = joined(store, paths, CLAUDE)
    candidates = [f"builder-claude@{n}aa" for n in range(6)]
    rows = [(str(paths.state), key_of(CLAUDE), selector(old), new) for new in candidates]
    outcomes = dict(_race(_rebind_worker, rows))
    winner = files.selected_for(paths, key_of(CLAUDE), "alpha")
    assert winner in candidates and outcomes[winner] == "moved"
    # A loser either meets the moved entry under the lock or finds the old selector already unbound.
    assert {code for new, code in outcomes.items() if new != winner} <= {"identity_conflict", "unbound"}
    owned = [new for new in candidates if files.owner_key(paths, new) is not None]
    assert owned == [winner]
    assert files.owner_key(paths, selector(old)) is None
