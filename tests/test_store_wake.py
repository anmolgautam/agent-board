"""Wake binding, reservation, dispatch fencing and startup recovery."""

from contextlib import closing
import sqlite3
from threading import Thread

import pytest

from agent_board.clock import FakeClock
from agent_board.errors import InvalidInput, InvalidTransition, NotAllowed
from agent_board.store import Store
from agent_board.store_wake_delivery import prepare_handshake
from agent_board.store_wake import (
    Reservation,
    approve,
    begin_dispatch,
    confirm,
    disable,
    enable,
    invalidate_session,
    queue_handshake,
    recover_startup,
    reserve,
)

_NOW = 1_000_000.0
_UUID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
_OTHER_UUID = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"
_NONCE = "window-nonce"


@pytest.fixture
def board(tmp_path):
    with closing(Store(tmp_path / "board.db", clock=FakeClock(_NOW))) as store:
        rex = store.join("rex", "codex", channels=["board"])
        ada = store.join("ada", "claude", channels=["board"])
        gus = store.join("gus", "claude", channels=["board"])
        ivy = store.join("ivy", "claude", channels=["side"])
        moe = store.join("moe", "codex", channels=["board"])
        store.lead_take("ada", "board")
        store.lead_take("ivy", "side")
        with store._write():
            store._db.execute("INSERT INTO board_control(singleton, channel) VALUES (1, 'board')")
            store._db.execute("DELETE FROM team_members WHERE agent='moe'")
        yield store, rex, ada, gus, ivy, moe


def _write(store, sql, params=()):
    with store._write():
        store._db.execute(sql, params)
        return int(store._db.execute("SELECT last_insert_rowid()").fetchone()[0])


def _pickup(store, *, target="rex", slot=0, kind="review", wake_due=_NOW, closed_reason=None,
            armed_at=_NOW, thread_id=None, paused_at=None, pickup_event_id=None):
    if thread_id is None:
        thread_id = _write(store, "INSERT INTO threads(channel, kind) VALUES ('board', 'task')")
    request_id = _write(
        store,
        """INSERT INTO events(thread_id, type, author, state, created_at, data)
           VALUES (?, 'review.request', 'ada', 'in_review', ?, '{}')""",
        (thread_id, _NOW),
    )
    closed_at = _NOW if closed_reason is not None else None
    pickup_id = _write(
        store,
        """INSERT INTO pickups(
               request_id, thread_id, kind, slot, key, target, armed_at, stage, next_due, wake_due,
               paused_at, pickup_event_id, closed_at, closed_reason
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            request_id, thread_id, kind, slot, "abc1234", target, armed_at, 0,
            None if wake_due is None else wake_due + 600, wake_due, paused_at, pickup_event_id,
            closed_at, closed_reason,
        ),
    )
    return thread_id, pickup_id


def _attempt(store, pickup_id, stage, agent, at, state="sent"):
    return _write(
        store,
        """INSERT INTO wake_attempts(pickup_id, stage, agent, at, state) VALUES (?,?,?,?,?)""",
        (pickup_id, stage, agent, at, state),
    )


def _verify(store, session, *, uuid=_UUID, nonce=_NONCE, now=_NOW):
    with store._write():
        assert enable(store._db, session.name, session.handle, uuid, now) == "pending"
        approve(store._db, "ada", session.name, now)
        queue_handshake(store._db, session.name, nonce, now)
        assert confirm(store._db, session.name, session.handle, nonce, now) == "verified"


def _outcome(result):
    return (result.state, result.changed)


def _states(store):
    with store._write():
        return [
            (row["pickup_id"], row["stage"], row["state"])
            for row in store._db.execute("SELECT pickup_id, stage, state FROM wake_attempts ORDER BY id")
        ]


def test_enable_refuses_non_codex_and_non_member(board):
    store, _rex, _ada, gus, _ivy, moe = board
    with store._write(), pytest.raises(NotAllowed):
        enable(store._db, gus.name, gus.handle, _UUID, _NOW)
    with store._write(), pytest.raises(NotAllowed):
        enable(store._db, moe.name, moe.handle, _UUID, _NOW)
    assert _states(store) == []


def test_enable_preserves_an_existing_parent_route(board):
    store, rex, *_rest = board
    _write(
        store, "INSERT INTO wake_targets(agent, method, state, set_at) VALUES (?, 'parent', 'off', ?)",
        (rex.name, _NOW),
    )
    with store._write(), pytest.raises(InvalidTransition):
        enable(store._db, rex.name, rex.handle, _UUID, _NOW + 1)
    row = store._db.execute(
        "SELECT method, state, set_at, thread_uuid FROM wake_targets WHERE agent=?", (rex.name,)
    ).fetchone()
    assert tuple(row) == ("parent", "off", _NOW, None)


def test_enable_refuses_a_window_that_is_not_live(board):
    store, rex, *_rest = board
    with store._write(), pytest.raises(NotAllowed):
        enable(store._db, rex.name, "deadbeef", _UUID, _NOW)


def test_approve_refuses_a_lead_outside_the_control_channel(board):
    store, rex, *_rest = board
    with store._write():
        enable(store._db, rex.name, rex.handle, _UUID, _NOW)
    with store._write(), pytest.raises(NotAllowed):
        approve(store._db, "ivy", rex.name, _NOW)
    with store._write(), pytest.raises(NotAllowed):
        approve(store._db, rex.name, rex.name, _NOW)


def test_confirm_accepts_only_the_registering_window_before_expiry(board):
    store, rex, *_rest = board
    with store._write():
        enable(store._db, rex.name, rex.handle, _UUID, _NOW)
        approve(store._db, "ada", rex.name, _NOW)
        queue_handshake(store._db, rex.name, _NONCE, _NOW)
        assert confirm(store._db, rex.name, rex.handle, _NONCE, _NOW + 599) == "verified"
    with store._write():
        row = store._db.execute("SELECT state, nonce_hash, thread_uuid FROM wake_targets WHERE agent='rex'").fetchone()
    assert row["state"] == "verified"
    assert row["nonce_hash"] is None
    assert row["thread_uuid"] not in repr(row["state"])


def test_handshake_expires_without_verification(board):
    store, rex, *_rest = board
    with store._write():
        enable(store._db, rex.name, rex.handle, _UUID, _NOW)
        approve(store._db, "ada", rex.name, _NOW)
        queue_handshake(store._db, rex.name, _NONCE, _NOW)
        assert confirm(store._db, rex.name, rex.handle, _NONCE, _NOW + 600) == "expired"
        row = store._db.execute("SELECT state, nonce_hash FROM wake_targets WHERE agent='rex'").fetchone()
    assert (row["state"], row["nonce_hash"]) == ("approved", None)


def test_wrong_identity_fails_the_binding_and_burns_the_nonce(board):
    store, rex, _ada, gus, *_rest = board
    with store._write():
        enable(store._db, rex.name, rex.handle, _UUID, _NOW)
        approve(store._db, "ada", rex.name, _NOW)
        queue_handshake(store._db, rex.name, _NONCE, _NOW)
        assert confirm(store._db, gus.name, gus.handle, _NONCE, _NOW) == "failed"
        row = store._db.execute("SELECT state, nonce_hash FROM wake_targets WHERE agent='rex'").fetchone()
    assert (row["state"], row["nonce_hash"]) == ("failed", None)
    with store._write(), pytest.raises(NotAllowed):
        confirm(store._db, rex.name, rex.handle, _NONCE, _NOW)


def test_disable_and_session_change_invalidate_authorization(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, pickup = _pickup(store)
    with store._write():
        disable(store._db, rex.name, rex.handle, _NOW)
        assert reserve(store._db, pickup, "W", rex.name, _NOW) is None
        assert enable(store._db, rex.name, rex.handle, _UUID, _NOW) == "approved"
    _verify_again = _NOW + 1
    with store._write():
        approve_state = store._db.execute("SELECT state FROM wake_targets WHERE agent='rex'").fetchone()["state"]
        queue_handshake(store._db, rex.name, "second-nonce", _verify_again)
        assert confirm(store._db, rex.name, rex.handle, "second-nonce", _verify_again) == "verified"
        invalidate_session(store._db, rex.name, _verify_again)
        assert reserve(store._db, pickup, "W", rex.name, _verify_again) is None
        row = store._db.execute("SELECT state, thread_uuid, nonce_hash FROM wake_targets WHERE agent='rex'").fetchone()
    assert approve_state == "approved"
    assert (row["state"], row["thread_uuid"], row["nonce_hash"]) == ("stale", _UUID, None)


@pytest.mark.parametrize("stale", [False, True])
def test_disabling_an_unverified_binding_requires_a_new_approval(board, stale):
    store, rex, ada, *_rest = board
    with store._write():
        assert enable(store._db, rex.name, rex.handle, _UUID, _NOW) == "pending"
        approve(store._db, ada.name, rex.name, _NOW)
        if stale:
            invalidate_session(store._db, rex.name, _NOW)
        disable(store._db, rex.name, rex.handle, _NOW)
        assert enable(store._db, rex.name, rex.handle, _UUID, _NOW + 1) == "pending"


def test_disabled_pending_binding_still_requires_approval(board):
    store, rex, *_rest = board
    with store._write():
        assert enable(store._db, rex.name, rex.handle, _UUID, _NOW) == "pending"
        disable(store._db, rex.name, rex.handle, _NOW)
        row = store._db.execute(
            "SELECT state, approved_by FROM wake_targets WHERE agent='rex'"
        ).fetchone()
        assert (row["state"], row["approved_by"]) == ("off", None)
        assert enable(store._db, rex.name, rex.handle, _UUID, _NOW) == "pending"


def test_pending_binding_stays_pending_after_session_replacement(board):
    store, rex, *_rest = board
    with store._write():
        assert enable(store._db, rex.name, rex.handle, _UUID, _NOW) == "pending"
        invalidate_session(store._db, rex.name, _NOW)
        row = store._db.execute(
            "SELECT state, approved_by FROM wake_targets WHERE agent='rex'"
        ).fetchone()
        assert (row["state"], row["approved_by"]) == ("pending", None)
        assert enable(store._db, rex.name, rex.handle, _UUID, _NOW) == "pending"


def test_approved_binding_keeps_approval_only_for_the_same_recorded_binding(board):
    store, rex, *_rest = board
    _verify(store, rex)
    with store._write():
        disable(store._db, rex.name, rex.handle, _NOW)
        assert enable(store._db, rex.name, rex.handle, _UUID, _NOW + 1) == "approved"
        kept = store._db.execute(
            "SELECT state, approved_by, thread_uuid FROM wake_targets WHERE agent='rex'"
        ).fetchone()
        assert (kept["state"], kept["approved_by"], kept["thread_uuid"]) == ("approved", "ada", _UUID)
        assert enable(store._db, rex.name, rex.handle, _OTHER_UUID, _NOW + 2) == "pending"
        replaced = store._db.execute(
            "SELECT state, approved_by, thread_uuid FROM wake_targets WHERE agent='rex'"
        ).fetchone()
    assert (replaced["state"], replaced["approved_by"], replaced["thread_uuid"]) == ("pending", None, _OTHER_UUID)


def test_reenable_with_a_new_uuid_does_not_keep_approval(board):
    store, rex, *_rest = board
    _verify(store, rex)
    with store._write():
        assert enable(store._db, rex.name, rex.handle, _OTHER_UUID, _NOW) == "pending"


def test_duplicate_reserve_keeps_one_attempt(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, pickup = _pickup(store)
    with store._write():
        first = reserve(store._db, pickup, "W", rex.name, _NOW)
        second = reserve(store._db, pickup, "W", rex.name, _NOW)
    assert isinstance(first, Reservation)
    assert first.pickup_id == pickup and first.stage == "W" and first.attempt_id > 0
    assert second is None
    assert _states(store) == [(pickup, "W", "reserved")]


def test_concurrent_reserves_admit_one_attempt(board, tmp_path):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, pickup = _pickup(store)
    path = tmp_path / "board.db"
    found = []

    def worker():
        connection = sqlite3.connect(path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE")
        found.append(reserve(connection, pickup, "W", "rex", _NOW))
        connection.commit()
        connection.close()

    first = Thread(target=worker)
    second = Thread(target=worker)
    first.start()
    second.start()
    first.join()
    second.join()
    assert sum(item is not None for item in found) == 1
    assert _states(store) == [(pickup, "W", "reserved")]


def test_row_budget_allows_each_stage_once(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, pickup = _pickup(store, wake_due=_NOW)
    _attempt(store, pickup, "W", rex.name, _NOW - 301)
    with store._write():
        denied = reserve(store._db, pickup, "W", rex.name, _NOW)
        admitted = reserve(store._db, pickup, "1", rex.name, _NOW)
        again = reserve(store._db, pickup, "1", rex.name, _NOW + 301)
    assert denied is None
    assert admitted is not None and admitted.stage == "1"
    assert again is None


def test_agent_budget_boundary(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, blocked = _pickup(store)
    _other, allowed = _pickup(store)
    _attempt(store, blocked, "W", rex.name, _NOW - 10)
    with store._write():
        assert reserve(store._db, allowed, "W", rex.name, _NOW) is None
    assert _states(store)[-1] == (allowed, "W", "rate_limited")
    _fresh_thread, fresh = _pickup(store)
    with store._write():
        admitted = reserve(store._db, fresh, "W", rex.name, _NOW + 2)
    assert admitted is None


def test_agent_budget_opens_after_five_minutes(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, previous = _pickup(store)
    _fresh_thread, fresh = _pickup(store)
    _attempt(store, previous, "W", rex.name, _NOW - 300)
    with store._write():
        admitted = reserve(store._db, fresh, "W", rex.name, _NOW)
    assert admitted is not None and admitted.pickup_id == fresh


def test_twenty_questions_from_one_member_wake_the_target_once_per_five_minutes(board):
    store, rex, *_rest = board
    _verify(store, rex)
    thread, first = _pickup(store, kind="question")
    pickups = [first]
    for _index in range(19):
        _same, pickup = _pickup(store, kind="question", thread_id=thread)
        pickups.append(pickup)
    with store._write():
        first_wave = [reserve(store._db, pickup, "W", rex.name, _NOW) for pickup in pickups]
    assert sum(item is not None for item in first_wave) == 1
    states = _states(store)
    assert sum(1 for row in states if row[2] == "reserved") == 1
    assert sum(1 for row in states if row[2] == "rate_limited") == 19
    with store._write():
        second_wave = [reserve(store._db, pickup, "W", rex.name, _NOW + 301) for pickup in pickups]
    assert sum(item is not None for item in second_wave) == 1
    assert sum(1 for _pickup_id, _stage, state in _states(store) if state == "reserved") == 2


def test_board_budget_boundary(board):
    store, rex, *_rest = board
    _verify(store, rex)
    for index in range(20):
        name = f"codex-{index}"
        store.join(name, "codex", channels=["board"])
        _thread, pickup = _pickup(store, target=name)
        _attempt(store, pickup, "W", name, _NOW - 10)
    _thread, extra = _pickup(store)
    with store._write():
        assert reserve(store._db, extra, "W", rex.name, _NOW) is None
    assert _states(store)[-1] == (extra, "W", "rate_limited")


def test_handshake_cap_leaves_the_reminder_budget_available(board):
    store, reminder, lead, *_ = board
    _verify(store, reminder)
    handshakes = [store.join(f"handshake-{index}", "codex", channels=["board"]) for index in range(11)]
    with store._write():
        for index, agent in enumerate(handshakes):
            thread_uuid = f"aaaaaaaa-bbbb-4ccc-8ddd-{index:012x}"
            enable(store._db, agent.name, agent.handle, thread_uuid, _NOW)
            approve(store._db, lead.name, agent.name, _NOW)
        assert all(prepare_handshake(store._db, agent.name, _NOW) is not None for agent in handshakes[:10])
        assert prepare_handshake(store._db, handshakes[-1].name, _NOW) is None
    for _ in range(19):
        _thread, pickup = _pickup(store, target=reminder.name)
        _attempt(store, pickup, "W", reminder.name, _NOW - 300)
    _thread, last = _pickup(store)
    with store._write():
        assert reserve(store._db, last, "W", reminder.name, _NOW) is not None
        assert prepare_handshake(store._db, handshakes[-1].name, _NOW + 3600) is not None


def test_reenable_keeps_only_the_latest_handshake_refusal_for_the_agent(board):
    store, rex, lead, *_ = board
    other = store.join("other-codex", "codex", channels=["board"])
    _thread, reminder = _pickup(store)
    sent = _attempt(store, None, "H", rex.name, _NOW - 1)
    failed = _attempt(store, None, "H", rex.name, _NOW - 400, state="failed")
    other_refusal = _attempt(store, None, "H", other.name, _NOW, state="rate_limited")
    reminder_refusal = _attempt(store, reminder, "W", rex.name, _NOW, state="rate_limited")
    with store._write():
        enable(store._db, rex.name, rex.handle, _UUID, _NOW)
        approve(store._db, lead.name, rex.name, _NOW)
    for elapsed in range(1, 26):
        store._clock.advance(1)
        with store._write() as now:
            assert now == _NOW + elapsed
            assert enable(store._db, rex.name, rex.handle, _UUID, now) == "approved"
            assert prepare_handshake(store._db, rex.name, now) is None

    rows = store._db.execute("SELECT id, agent, stage, state, at FROM wake_attempts ORDER BY id").fetchall()
    assert [(row["id"], row["state"]) for row in rows[:-1]] == [
        (sent, "sent"), (failed, "failed"), (other_refusal, "rate_limited"), (reminder_refusal, "rate_limited"),
    ]
    assert tuple(rows[-1])[1:] == (rex.name, "H", "rate_limited", _NOW + 25)


def test_handshakes_and_reminders_share_the_per_agent_budget(board):
    store, rex, *_ = board
    _verify(store, rex)
    _thread, pickup = _pickup(store)
    _attempt(store, None, "H", rex.name, _NOW - 1)
    with store._write():
        assert reserve(store._db, pickup, "W", rex.name, _NOW) is None
        assert reserve(store._db, pickup, "W", rex.name, _NOW + 299) is not None


def test_board_budget_ignores_attempts_older_than_one_hour(board):
    store, rex, *_rest = board
    _verify(store, rex)
    for index in range(20):
        name = f"codex-{index}"
        store.join(name, "codex", channels=["board"])
        _thread, pickup = _pickup(store, target=name)
        _attempt(store, pickup, "W", name, _NOW - 3600)
    _thread, extra = _pickup(store)
    with store._write():
        admitted = reserve(store._db, extra, "W", rex.name, _NOW)
    assert admitted is not None


def test_dispatch_rechecks_target_session_and_closed_state(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _target_thread, target_pickup = _pickup(store)
    _session_thread, session_pickup = _pickup(store)
    _closed_thread, closed_pickup = _pickup(store)
    _open_thread, open_pickup = _pickup(store)
    with store._write():
        target = reserve(store._db, target_pickup, "W", rex.name, _NOW)
        session = reserve(store._db, session_pickup, "W", rex.name, _NOW + 301)
        closed = reserve(store._db, closed_pickup, "W", rex.name, _NOW + 602)
        opened = reserve(store._db, open_pickup, "W", rex.name, _NOW + 903)
        store._db.execute("UPDATE pickups SET target='ada' WHERE id=?", (target_pickup,))
        assert _outcome(begin_dispatch(store._db, target.attempt_id, _NOW)) == ("cancelled", True)
        store._db.execute(
            """UPDATE pickups SET closed_at=?, closed_reason='picked', pickup_event_id=request_id
               WHERE id=?""",
            (_NOW, closed_pickup),
        )
        assert _outcome(begin_dispatch(store._db, closed.attempt_id, _NOW)) == ("cancelled", True)
        assert _outcome(begin_dispatch(store._db, opened.attempt_id, _NOW)) == ("dispatching", True)
        store._db.execute("UPDATE sessions SET ended_at=? WHERE name='rex' AND ended_at IS NULL", (_NOW,))
        store._db.execute(
            "INSERT INTO sessions(name, handle, secret_hash, last_seen) VALUES ('rex', 'newwin', 'abc', ?)",
            (_NOW,),
        )
        assert _outcome(begin_dispatch(store._db, session.attempt_id, _NOW)) == ("cancelled", True)
        assert _outcome(begin_dispatch(store._db, opened.attempt_id, _NOW)) == ("dispatching", False)


def test_reverified_binding_does_not_win_an_old_reservation(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, pickup = _pickup(store)
    with store._write():
        reserved = reserve(store._db, pickup, "W", rex.name, _NOW)
        store._db.execute("UPDATE sessions SET ended_at=? WHERE name='rex' AND ended_at IS NULL", (_NOW,))
        store._db.execute(
            "INSERT INTO sessions(name, handle, secret_hash, last_seen) VALUES ('rex', 'newwin', 'abc', ?)",
            (_NOW + 1,),
        )
        invalidate_session(store._db, rex.name, _NOW + 1)
        assert enable(store._db, rex.name, "newwin", _UUID, _NOW + 1) == "approved"
        queue_handshake(store._db, rex.name, "next-nonce", _NOW + 1)
        assert confirm(store._db, rex.name, "newwin", "next-nonce", _NOW + 1) == "verified"
        outcome = begin_dispatch(store._db, reserved.attempt_id, _NOW + 1)
    assert getattr(outcome, "state", outcome) == "cancelled"
    assert getattr(outcome, "changed", None) is False


def test_same_clock_binding_replacement_cancels_before_dispatch(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, pickup = _pickup(store)
    with store._write():
        reserved = reserve(store._db, pickup, "W", rex.name, _NOW)
        assert enable(store._db, rex.name, rex.handle, _OTHER_UUID, _NOW) == "pending"
        state = store._db.execute(
            "SELECT state FROM wake_attempts WHERE id=?", (reserved.attempt_id,)
        ).fetchone()["state"]
        outcome = begin_dispatch(store._db, reserved.attempt_id, _NOW)
    assert state == "cancelled"
    assert (outcome.state, outcome.changed) == ("cancelled", False)


def test_repeat_dispatch_is_not_a_new_transition(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, pickup = _pickup(store)
    with store._write():
        reserved = reserve(store._db, pickup, "W", rex.name, _NOW)
        first = begin_dispatch(store._db, reserved.attempt_id, _NOW)
        second = begin_dispatch(store._db, reserved.attempt_id, _NOW)
    assert getattr(first, "state", first) == "dispatching"
    assert getattr(first, "changed", None) is True
    assert getattr(second, "state", second) == "dispatching"
    assert getattr(second, "changed", None) is False


def test_restart_recovery_does_not_replay(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _abandoned_thread, abandoned = _pickup(store)
    _inflight_thread, inflight = _pickup(store)
    with store._write():
        waiting = reserve(store._db, abandoned, "W", rex.name, _NOW)
        flying = reserve(store._db, inflight, "W", rex.name, _NOW + 301)
        assert _outcome(begin_dispatch(store._db, flying.attempt_id, _NOW)) == ("dispatching", True)
        recover_startup(store._db)
        assert _outcome(begin_dispatch(store._db, waiting.attempt_id, _NOW)) == ("cancelled", False)
        assert _outcome(begin_dispatch(store._db, flying.attempt_id, _NOW)) == ("ambiguous", False)
        assert reserve(store._db, abandoned, "W", rex.name, _NOW + 900) is None
        assert reserve(store._db, inflight, "W", rex.name, _NOW + 900) is None
    assert _states(store) == [(abandoned, "W", "cancelled"), (inflight, "W", "ambiguous")]


def test_supersede_mid_budget_continues_the_count(board):
    store, rex, *_rest = board
    _verify(store, rex)
    thread, first = _pickup(store, closed_reason="superseded", wake_due=_NOW)
    _second_thread, second = _pickup(store, thread_id=thread, closed_reason="superseded", wake_due=_NOW)
    _open_thread, current = _pickup(store, thread_id=thread, wake_due=_NOW)
    _attempt(store, first, "W", rex.name, _NOW - 900)
    _attempt(store, second, "1", rex.name, _NOW - 600)
    with store._write():
        assert reserve(store._db, current, "W", rex.name, _NOW) is None
        assert reserve(store._db, current, "1", rex.name, _NOW) is None
    assert [row for row in _states(store) if row[0] == current] == []


def test_supersede_keeps_the_unused_stage(board):
    store, rex, *_rest = board
    _verify(store, rex)
    thread, previous = _pickup(store, closed_reason="superseded")
    _same, current = _pickup(store, thread_id=thread)
    _attempt(store, previous, "W", rex.name, _NOW - 301)
    with store._write():
        denied = reserve(store._db, current, "W", rex.name, _NOW)
        admitted = reserve(store._db, current, "1", rex.name, _NOW)
    assert denied is None
    assert admitted is not None and admitted.pickup_id == current and admitted.stage == "1"
    assert (previous, "W", "sent") in _states(store)
    assert (current, "W", "reserved") not in _states(store)


def test_picked_slot_starts_fresh_even_when_armed_at_matches(board):
    store, rex, *_rest = board
    _verify(store, rex)
    thread, older = _pickup(store, closed_reason="superseded", armed_at=50, wake_due=_NOW)
    _picked_thread, picked = _pickup(store, thread_id=thread, closed_reason="picked", armed_at=50, wake_due=_NOW)
    _open_thread, current = _pickup(store, thread_id=thread, armed_at=50, wake_due=_NOW)
    _attempt(store, older, "W", rex.name, _NOW - 900)
    _attempt(store, picked, "W", rex.name, _NOW - 800)
    with store._write():
        admitted = reserve(store._db, current, "W", rex.name, _NOW)
    assert admitted is not None and admitted.pickup_id == current


def test_backfilled_row_stays_unwoken_after_supersede(board):
    store, rex, *_rest = board
    _verify(store, rex)
    thread, previous = _pickup(store, closed_reason="superseded", wake_due=None, armed_at=10)
    _same, current = _pickup(store, thread_id=thread, wake_due=None, armed_at=10)
    with store._write():
        assert reserve(store._db, previous, "W", rex.name, _NOW) is None
        assert reserve(store._db, current, "W", rex.name, _NOW) is None
        assert reserve(store._db, current, "1", rex.name, _NOW) is None
    assert _states(store) == []


def test_reserve_record_has_deadlines_and_no_proof(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, pickup = _pickup(store, wake_due=900_000)
    with store._write():
        record = reserve(store._db, pickup, "W", rex.name, _NOW)
    assert record.binding.agent == "rex"
    assert record.binding.state == "verified"
    assert record.deadlines.wake_due == 900_000
    assert record.deadlines.next_due == 900_600
    rendered = repr(record)
    assert _UUID not in rendered
    assert _NONCE not in rendered
    assert "codex_path" not in rendered
    with store._write(), pytest.raises(InvalidInput):
        reserve(store._db, pickup, "H", rex.name, _NOW)


def test_membership_loss_refuses_reserve(board):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, pickup = _pickup(store)
    with store._write():
        store._db.execute("DELETE FROM team_members WHERE agent='rex'")
        assert reserve(store._db, pickup, "W", rex.name, _NOW) is None


def test_reserve_does_not_commit(board, tmp_path):
    store, rex, *_rest = board
    _verify(store, rex)
    _thread, pickup = _pickup(store)
    connection = sqlite3.connect(tmp_path / "board.db", isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("BEGIN IMMEDIATE")
    record = reserve(connection, pickup, "W", "rex", _NOW)
    assert record is not None and connection.in_transaction
    connection.rollback()
    connection.close()
    assert _states(store) == []


def test_claude_terminal_binding_reuses_approval_handshake_and_one_reminder(board):
    from agent_board.store_wake_delivery import begin_handshake, begin_reminder

    store, rex, ada, gus, *_ = board
    db = store._db
    with store._write():
        with pytest.raises(NotAllowed):
            enable(db, rex.name, rex.handle, _UUID, _NOW, method="claude_channel")
        assert enable(db, gus.name, gus.handle, _UUID, _NOW, method="claude_channel") == "pending"
        assert prepare_handshake(db, gus.name, _NOW) is None
        approve(db, ada.name, gus.name, _NOW)
        handshake = prepare_handshake(db, gus.name, _NOW)
        assert handshake is not None
        assert begin_handshake(db, handshake, _NOW) == _UUID
        assert begin_handshake(db, handshake, _NOW) is None
        assert confirm(db, gus.name, gus.handle, handshake.nonce, _NOW) == "verified"
        with pytest.raises(NotAllowed):
            confirm(db, gus.name, gus.handle, handshake.nonce, _NOW)
    task = store.create_task(ada.name, "board", "Check handoff", builder=gus.name, team="claude")
    with store._write():
        pickup = db.execute("SELECT id FROM pickups WHERE request_id=?", (int(task.id[2:]),)).fetchone()[0]
        now = _NOW + 4000
        reminder = reserve(db, pickup, "W", gus.name, now)
        assert reminder is not None
        assert reserve(db, pickup, "W", gus.name, now) is None
        delivery = begin_reminder(db, reminder, now)
        assert delivery is not None
        assert (delivery.method, delivery.session_handle, delivery.thread_id) == ("claude_channel", gus.handle, _UUID)
        assert begin_reminder(db, reminder, now) is None


def test_disconnected_terminal_preserves_last_board_budget_slot_for_codex(board):
    from agent_board.paths import Paths
    from agent_board.pickup_runtime import PickupRuntime

    store, rex, _lead, terminal, *_ = board
    _verify(store, rex)
    with store._write():
        store._db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,approved_by,set_at)
               VALUES (?,'claude_channel',?,'verified',?,'ada',?)""",
            (terminal.name, _OTHER_UUID, terminal.handle, _NOW),
        )
    for index in range(19):
        _, prior = _pickup(store)
        _attempt(store, prior, "W", "ada", _NOW - 10 - index)
    _, away = _pickup(store, target=terminal.name)
    _, available = _pickup(store, target=rex.name)
    runtime = PickupRuntime(store, Paths(), lambda: None)
    runtime._wake_available = True
    reserver = runtime._enabled_reserver()
    with store._write():
        for stage in ("W", "1"):
            assert reserver(store._db, away, stage, terminal.name, _NOW) is None
        assert reserver(store._db, available, "W", rex.name, _NOW) is not None
        assert not store._db.execute("SELECT 1 FROM wake_attempts WHERE pickup_id=?", (away,)).fetchone()
