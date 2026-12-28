"""The store's transactions keep their statements, their order and their results."""

from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
import sqlite3
from threading import Thread

import pytest

from agent_board import store_wake_dispatch
from agent_board.clock import FakeClock
from agent_board.errors import AlreadyExists, Busy, InvalidInput
from agent_board.store import Claim, Store
from agent_board.store_tx import LOCAL_SCOPE, Scope, SqliteTx, Tx
from conftest import BUILDER, COORDINATOR, Board
import store_trace


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with closing(Store(tmp_path / "board.sqlite", clock=FakeClock(100), busy_timeout=0.05)) as opened:
        yield opened


@pytest.fixture
def ran(store: Store) -> list[str]:
    """Every statement the store runs from here on."""
    statements: list[str] = []
    store._db.set_trace_callback(statements.append)
    return statements


def _free(store: Store) -> bool:
    """Report whether another thread could take the store lock."""
    taken: list[bool] = []

    def probe() -> None:
        taken.append(store._lock.acquire(blocking=False))
        if taken[0]:
            store._lock.release()

    thread = Thread(target=probe)
    thread.start()
    thread.join(5)
    return taken == [True]


@pytest.mark.parametrize("scenario", store_trace.SCENARIOS)
def test_the_store_runs_the_recorded_statements_in_order(scenario: str) -> None:
    statements, rows = store_trace.recorded(scenario)
    found = store_trace.run(scenario)
    assert found.statements.splitlines() == statements.splitlines()
    assert found.rows.splitlines() == rows.splitlines()


@pytest.mark.parametrize("write", [True, False])
def test_a_transaction_without_a_scope_runs_no_sql(store: Store, ran: list[str], write: bool) -> None:
    with pytest.raises(TypeError), store.transaction(write=write):  # type: ignore[call-arg]
        pass
    with pytest.raises(InvalidInput), store.transaction(None, write=write):  # type: ignore[arg-type]
        pass
    assert ran == []
    assert _free(store)


@pytest.mark.parametrize("workspace", ["", " ", None])
def test_an_empty_workspace_is_refused_and_runs_no_sql(store: Store, ran: list[str], workspace: str) -> None:
    with pytest.raises(InvalidInput), store.transaction(Scope(workspace), write=True):
        pass
    assert ran == []


@pytest.mark.parametrize("write", [True, False])
def test_the_local_board_refuses_another_workspace(store: Store, ran: list[str], write: bool) -> None:
    with pytest.raises(InvalidInput), store.transaction(Scope("w-other"), write=write):
        pass
    assert ran == []
    assert _free(store)


def test_a_transaction_must_say_whether_it_writes(store: Store, ran: list[str]) -> None:
    with pytest.raises(TypeError), store.transaction(LOCAL_SCOPE):  # type: ignore[call-arg]
        pass
    assert ran == []


def test_a_transaction_carries_its_scope_time_and_kind(store: Store) -> None:
    with store.transaction(LOCAL_SCOPE, write=True) as tx:
        assert (tx.scope.workspace_id, tx.now, tx.writable) == ("w-local", 100, True)
    with store.transaction(LOCAL_SCOPE, write=False) as tx:
        assert (tx.scope, tx.now, tx.writable) == (LOCAL_SCOPE, 100, False)


def test_a_write_commits_and_a_refused_write_leaves_nothing(store: Store, ran: list[str]) -> None:
    with store.transaction(LOCAL_SCOPE, write=True) as tx:
        tx.execute("INSERT INTO channels(channel) VALUES (?)", ("kept",))
    with pytest.raises(AlreadyExists), store.transaction(LOCAL_SCOPE, write=True) as tx:
        tx.execute("INSERT INTO channels(channel) VALUES (?)", ("dropped",))
        raise AlreadyExists()
    assert [sql for sql in ran if sql.startswith(("BEGIN", "COMMIT", "ROLLBACK"))] == [
        "BEGIN IMMEDIATE", "COMMIT", "BEGIN IMMEDIATE", "ROLLBACK",
    ]
    with store.transaction(LOCAL_SCOPE, write=False) as tx:
        rows = tx.execute("SELECT channel FROM channels WHERE channel IN ('kept','dropped')").fetchall()
    assert [row["channel"] for row in rows] == ["kept"]
    assert _free(store)


def test_insert_id_returns_the_new_row(store: Store) -> None:
    with store.transaction(LOCAL_SCOPE, write=True) as tx:
        tx.execute("INSERT INTO channels(channel) VALUES ('general')")
        number = tx.insert_id("INSERT INTO threads(channel,kind,name) VALUES (?,'room','ideas')", ("general",))
        assert tx.execute("SELECT name FROM threads WHERE id=?", (number,)).fetchone()["name"] == "ideas"


def _thread(tx: Tx, channel: str) -> None:
    tx.execute("INSERT INTO channels(channel) VALUES (?)", (channel,))


def test_a_savepoint_undoes_only_its_own_work(board: Board) -> None:
    store = board.store
    task = int(board.create()[1:])
    with store.transaction(LOCAL_SCOPE, write=True) as tx:
        _thread(tx, "outer")
        store._write_event(task, "post", None, "ready", tx.now, {"text": "kept"}, {BUILDER})
        with pytest.raises(AlreadyExists), tx.savepoint():
            _thread(tx, "inner")
            store._write_event(task, "post", None, "ready", tx.now, {"text": "dropped"}, {BUILDER})
            with tx.savepoint():
                _thread(tx, "nested")
            raise AlreadyExists()
        assert len(store._written) == 1
        with tx.savepoint():
            _thread(tx, "last")
    with store.transaction(LOCAL_SCOPE, write=False) as tx:
        found = {row[0] for row in tx.execute("SELECT channel FROM channels")}
        texts = tx.execute("SELECT count(*) FROM events WHERE json_extract(data,'$.text') IN ('kept','dropped')").fetchone()[0]
    assert found & {"outer", "inner", "nested", "last"} == {"outer", "last"}
    assert texts == 1


def test_a_finished_transaction_runs_nothing_more(store: Store, ran: list[str]) -> None:
    with store.transaction(LOCAL_SCOPE, write=True) as tx:
        pass
    ran.clear()
    with pytest.raises(RuntimeError):
        tx.execute("SELECT 1")
    with pytest.raises(RuntimeError), tx.savepoint():
        pass
    assert ran == []


def test_a_failed_write_drops_its_claim_ends_and_calls_nothing(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    store, called = board.store, []
    task, claim = board.start()
    monkeypatch.setattr(store, "_on_claim_end", lambda ended: called.append(ended.id))
    monkeypatch.setattr(store_wake_dispatch, "project_events", lambda *_: True)
    store.configure_wake_dispatch(lambda *_, **__: [], lambda: called.append("signal"))

    def end_the_claim() -> None:
        store._ended_claims.append(claim)
        store._write_event(int(task[1:]), "post", None, "building", 100, {"text": "x"}, {COORDINATOR})

    with pytest.raises(AlreadyExists), store._write():
        end_the_claim()
        raise AlreadyExists()
    assert (called, store._ended_claims, store._written) == ([], [], [])
    with store._write():
        end_the_claim()
    assert called == ["signal", claim.id]
    assert (store._ended_claims, store._written) == ([], [])


def test_hooks_run_after_the_commit_with_the_lock_free(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    store, seen = board.store, []
    board.start()

    def ended(_: Claim) -> None:
        seen.append((store._db.in_transaction, _free(store)))

    monkeypatch.setattr(store, "_on_claim_end", ended)
    board.clock.advance(601)
    assert store.expire_due() == 1
    assert seen == [(False, True)]


@pytest.mark.parametrize("write", [True, False])
def test_an_interrupted_transaction_rolls_back_and_frees_the_lock(store: Store, ran: list[str], write: bool) -> None:
    with pytest.raises(KeyboardInterrupt), store.transaction(LOCAL_SCOPE, write=write):
        raise KeyboardInterrupt
    assert ran[-1] == "ROLLBACK"
    assert _free(store)


def test_a_write_refused_by_another_process_is_busy(store: Store, tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "board.sqlite", isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(Busy), store.transaction(LOCAL_SCOPE, write=True):
            pass
        other.execute("ROLLBACK")
    with store.transaction(LOCAL_SCOPE, write=True):
        pass


def test_a_transaction_inside_another_is_refused_as_before(store: Store) -> None:
    with pytest.raises(sqlite3.OperationalError, match="within a transaction"), store._write(), store._read():
        pass
    assert not store._db.in_transaction
    assert _free(store)


def test_each_transaction_collects_into_its_own_lists(board: Board) -> None:
    store = board.store
    task = int(board.create()[1:])
    collected = []
    for write in (True, True, False):
        with store.transaction(LOCAL_SCOPE, write=write) as tx:
            assert isinstance(tx, SqliteTx)
            collected += [tx.written, tx.ended_claims]
            if write:
                store._write_event(task, "post", None, "ready", tx.now, {"text": "x"}, {BUILDER})
                assert store._written is tx.written and store._ended_claims is tx.ended_claims
                assert len(tx.written) == 1
    assert len({id(found) for found in collected}) == len(collected)


def test_a_failed_write_leaves_nothing_for_the_next(board: Board) -> None:
    store = board.store
    task, claim = board.start()
    with pytest.raises(AlreadyExists), store.transaction(LOCAL_SCOPE, write=True) as failed:
        store._ended_claims.append(claim)
        store._write_event(int(task[1:]), "post", None, "building", failed.now, {"text": "x"}, {COORDINATOR})
        raise AlreadyExists()
    with store.transaction(LOCAL_SCOPE, write=True) as tx:
        assert isinstance(failed, SqliteTx) and isinstance(tx, SqliteTx)
        assert (tx.written, tx.ended_claims) == ([], [])
        assert tx.written is not failed.written and tx.ended_claims is not failed.ended_claims


def test_outside_a_write_the_lists_are_empty_and_keep_nothing(board: Board) -> None:
    store = board.store
    _, claim = board.start()
    store._written.append((1, 1))
    store._ended_claims.append(claim)
    assert (store._written, store._ended_claims) == ([], [])
    with store.transaction(LOCAL_SCOPE, write=False):
        assert (store._written, store._ended_claims) == ([], [])
    with store.transaction(LOCAL_SCOPE, write=True):
        assert (store._written, store._ended_claims) == ([], [])


@pytest.mark.parametrize("write", [True, False])
def test_a_refused_inner_transaction_leaves_the_outer_lists_alone(board: Board, write: bool) -> None:
    store = board.store
    task, claim = board.start()
    with pytest.raises(AlreadyExists), store.transaction(LOCAL_SCOPE, write=True) as tx:
        store._ended_claims.append(claim)
        store._write_event(int(task[1:]), "post", None, "building", tx.now, {"text": "x"}, {COORDINATOR})
        assert isinstance(tx, SqliteTx)
        written = list(tx.written)
        entered = False
        with pytest.raises(sqlite3.OperationalError, match="within a transaction"), store.transaction(LOCAL_SCOPE, write=write):
            entered = True
        assert not entered
        assert (store._written, store._ended_claims) == (written, [claim])
        assert store._written is tx.written
        raise AlreadyExists()
    assert (store._written, store._ended_claims) == ([], [])
