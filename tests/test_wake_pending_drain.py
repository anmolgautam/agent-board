"""A wake receipt is scoped to the page the bound session actually received."""

import pytest

from agent_board import server_wait
from agent_board.errors import InvalidInput
from conftest import BUILDER
from helpers_server import CHANNEL


def _setup(board):
    store = board.store
    session = store.join("drainer", "codex", channels=[CHANNEL])
    task = board.create()
    requests = [store.ask(BUILDER, task, session.name, f"Question {n}?") for n in range(3)]
    ids = [int(r.id[2:]) for r in requests]
    with store._write():
        store._db.execute("""INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,
                          generation,channel,repo_id,expires_at) VALUES (?,'codex_queue','fixture','verified',
                          ?,100,1,?,'fixture-repo',1000)""", (session.name, session.handle, CHANNEL))
        store._db.execute("""INSERT INTO wake_dispatch(agent,generation,newest_event_id,notified_event_id,state)
                             VALUES (?,1,?,?,'sent')""", (session.name, ids[-1], ids[-1]))
    return session, ids


def test_receipt_follows_successful_write_and_contiguous_page(board):
    store = board.store
    session, ids = _setup(board)
    query = {"mode": "wake", "limit": "1"}
    def mark():
        return store._db.execute("SELECT received_event_id FROM wake_dispatch").fetchone()[0]

    pages = []
    server_wait.drain_pending(store, session, query, lambda p: False)
    assert mark() is None
    def send(page):
        pages.append(page)
        return True
    with pytest.raises(InvalidInput):
        server_wait.drain_pending(store, session, {**query, "after": f"e-{ids[1]}"}, send)
    server_wait.drain_pending(store, session, query, send)
    assert [r["id"] for r in pages[-1]["entries"]] == [f"e-{ids[0]}"]
    assert mark() == ids[0]
    server_wait.drain_pending(store, session, {**query, "after": pages[-1]["next_after"]}, send)
    assert mark() == ids[1]


def test_revocation_during_write_does_not_receipt_new_generation(board):
    store = board.store
    session, _ = _setup(board)
    def revoke(_):
        with store._write():
            store._db.execute("UPDATE wake_targets SET state='off'")
        return True
    server_wait.drain_pending(store, session, {"mode": "wake"}, revoke)
    assert store._db.execute("SELECT received_event_id FROM wake_dispatch").fetchone()[0] is None


def test_omitted_cursor_resumes_from_last_receipted_page(board):
    store = board.store
    session, ids = _setup(board)
    seen = []
    def send(payload):
        seen.extend(r["id"] for r in payload["entries"])
        return True
    for _ in ids:
        server_wait.drain_pending(store, session, {"mode": "wake", "limit": "1"}, send)
    assert seen == [f"e-{n}" for n in ids]


def test_unavailable_binding_reads_without_receipt(board):
    store = board.store
    session, ids = _setup(board)
    with store._write():
        store._db.execute("UPDATE wake_targets SET expires_at=100")
    pages = []
    def send(payload):
        pages.append(payload)
        return True
    server_wait.drain_pending(store, session, {"mode": "wake", "limit": "999"}, send)
    assert pages[0]["receipt_status"] == "binding_unavailable"
    assert [r["id"] for r in pages[0]["entries"]] == [f"e-{n}" for n in ids]
    assert store._db.execute("SELECT received_event_id FROM wake_dispatch").fetchone()[0] is None
