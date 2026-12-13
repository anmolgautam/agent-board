"""Wake control storage: disable, show, and parent routing."""

from contextlib import closing

import pytest

from agent_board.clock import FakeClock
from agent_board.errors import InvalidInput, InvalidTransition, NotAllowed
from agent_board.store import Store
from agent_board.store_wake import enable
from agent_board.store_wake_controls import disable, parent_route, show

_NOW = 1_000_000.0
_UUID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
_OTHER = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"


@pytest.fixture
def board(tmp_path):
    with closing(Store(tmp_path / "board.db", clock=FakeClock(_NOW))) as store:
        rex = store.join("rex", "codex", channels=["board"])
        ada = store.join("ada", "claude", channels=["board"])
        gus = store.join("gus", "claude", channels=["board"])
        ivy = store.join("ivy", "claude", channels=["side"])
        helper = store.join("pip", "codex", channels=["board"], parent=ada)
        store.lead_take("ada", "board")
        store.lead_take("ivy", "side")
        with store._write():
            store._db.execute("INSERT INTO board_control(singleton, channel) VALUES (1, 'board')")
        yield store, rex, ada, gus, ivy, helper


def _binding(store, agent, *, method="codex_queue", state="approved", thread=_UUID,
             approved_by="ada", set_at=_NOW, session="rex-window"):
    with store._write():
        store._db.execute(
            """INSERT INTO wake_targets(
                   agent, method, thread_uuid, state, session_handle, approved_by, set_at
               ) VALUES (?,?,?,?,?,?,?)""",
            (agent, method, thread, state, session, approved_by, set_at),
        )


def _attempt(store, agent, at, state, stage="H"):
    with store._write():
        store._db.execute(
            "INSERT INTO wake_attempts(pickup_id, stage, agent, at, state) VALUES (NULL,?,?,?,?)",
            (stage, agent, at, state),
        )
        return int(store._db.execute("SELECT last_insert_rowid()").fetchone()[0])


def _reserve(store, agent):
    with store._write():
        thread_id = store._db.execute(
            "INSERT INTO threads(channel, kind) VALUES ('board', 'task')"
        ).lastrowid
        request_id = store._db.execute(
            """INSERT INTO events(thread_id, type, author, state, created_at, data)
               VALUES (?, 'review.request', 'ada', 'in_review', ?, '{}')""",
            (thread_id, _NOW),
        ).lastrowid
        pickup_id = store._db.execute(
            """INSERT INTO pickups(
                   request_id, thread_id, kind, slot, key, target, armed_at, stage, wake_due
               ) VALUES (?, ?, 'review', 0, 'abc1234', ?, ?, 0, ?)""",
            (request_id, thread_id, agent, _NOW, _NOW),
        ).lastrowid
        attempt_id = store._db.execute(
            """INSERT INTO wake_attempts(pickup_id, stage, agent, at, state)
               VALUES (?, 'W', ?, ?, 'reserved')""",
            (pickup_id, agent, _NOW),
        ).lastrowid
    return int(attempt_id)


def _attempt_states(store):
    with store._write():
        return [
            (row["agent"], row["stage"], row["state"])
            for row in store._db.execute("SELECT agent, stage, state FROM wake_attempts ORDER BY id")
        ]


def test_self_disable_keeps_approval_and_repeats(board):
    store, rex, ada, *_ = board
    _binding(store, "rex", state="verified")
    with store._write():
        first = disable(store._db, "rex", "rex", _NOW)
        second = disable(store._db, "rex", "rex", _NOW)
    assert first == {"agent": "rex", "state": "off", "approval": "kept"}
    assert second == first
    with store._write():
        assert enable(store._db, "rex", rex.handle, _UUID, _NOW) == "approved"


def test_lead_disable_revokes_after_self_and_stays_revoked(board):
    store, rex, ada, gus, *_ = board
    _binding(store, "rex", state="verified")
    with store._write():
        assert disable(store._db, "rex", "rex", _NOW)["approval"] == "kept"
        revoked = disable(store._db, "ada", "rex", _NOW)
        repeated = disable(store._db, "ada", "rex", _NOW)
        self_again = disable(store._db, "rex", "rex", _NOW)
    assert revoked == {"agent": "rex", "state": "off", "approval": "revoked"}
    assert repeated == revoked
    assert self_again == revoked
    with store._write():
        assert enable(store._db, "rex", rex.handle, _UUID, _NOW) == "pending"
    with store._write():
        with pytest.raises(NotAllowed):
            disable(store._db, "gus", "rex", _NOW)
        with pytest.raises(NotAllowed):
            disable(store._db, "ivy", "rex", _NOW)


def test_removed_lead_cannot_disable(board):
    store, rex, ada, *_ = board
    _binding(store, "rex")
    with store._write():
        store._db.execute("UPDATE channels SET lead=NULL WHERE channel='board'")
        with pytest.raises(NotAllowed):
            disable(store._db, "ada", "rex", _NOW)


def test_enable_accepts_explicit_parent_opt_out(board):
    store, rex, *_ = board
    _binding(store, "rex", method="none", state="off", thread=None, approved_by=None)
    with store._write():
        assert enable(store._db, "rex", rex.handle, _UUID, _NOW) == "pending"


def test_parent_route_on_and_off(board):
    store, rex, ada, gus, ivy, helper = board
    _binding(store, "pip", state="approved")
    with store._write():
        with pytest.raises(InvalidTransition):
            parent_route(store._db, "pip", "pip", "on", _NOW)
        with pytest.raises(InvalidTransition):
            parent_route(store._db, "ada", "rex", "on", _NOW)
        off = parent_route(store._db, "ada", "pip", "off", _NOW)
    assert off == {"agent": "pip", "parent_route": "off"}
    with store._write():
        store._db.execute("UPDATE wake_targets SET state='off' WHERE agent='pip'")
        turned = parent_route(store._db, "pip", "pip", "on", _NOW)
        again = parent_route(store._db, "ada", "pip", "on", _NOW)
        lead_off = parent_route(store._db, "ada", "pip", "off", _NOW)
    assert turned == {"agent": "pip", "parent_route": "on", "parent": "ada"}
    assert again == turned
    assert lead_off == {"agent": "pip", "parent_route": "off"}
    with store._write():
        row = store._db.execute(
            "SELECT method, thread_uuid, approved_by FROM wake_targets WHERE agent='pip'"
        ).fetchone()
    assert row["method"] == "none"
    assert row["thread_uuid"] is None
    assert row["approved_by"] is None
    with store._write():
        with pytest.raises(NotAllowed):
            parent_route(store._db, "gus", "pip", "on", _NOW)
        with pytest.raises(InvalidInput):
            parent_route(store._db, "pip", "pip", "sideways", _NOW)


def test_show_current_handshake_only(board):
    store, rex, ada, *_ = board
    _binding(store, "rex", set_at=_NOW)
    old = _attempt(store, "rex", _NOW - 1, "sent")
    same_old = _attempt(store, "rex", _NOW, "failed")
    same_new = _attempt(store, "rex", _NOW, "sent")
    with store._write():
        seen = show(store._db, "rex", "rex")
        lead = show(store._db, "ada", "rex")
        with pytest.raises(NotAllowed):
            show(store._db, "gus", "rex")
    assert same_new > same_old > old
    assert seen == {
        "agent": "rex",
        "wake": "approved",
        "thread": "…eeee",
        "handshake": "sent",
        "parent_route": None,
    }
    assert lead == seen
    _binding(store, "pip", thread=_OTHER, set_at=_NOW)
    _attempt(store, "pip", _NOW, "sent")
    with store._write():
        store._db.execute(
            """UPDATE wake_targets
               SET method='parent', thread_uuid=NULL, state='off', approved_by=NULL
               WHERE agent='pip'"""
        )
        routed = show(store._db, "pip", "pip")
    assert routed["wake"] is None
    assert routed["thread"] is None
    assert routed["handshake"] is None
    assert routed["parent_route"] == "on"


def test_pending_and_off_handshake_stay_unknown(board):
    store, *_ = board
    _binding(store, "rex", state="pending", approved_by=None)
    _attempt(store, "rex", _NOW, "sent")
    with store._write():
        pending = show(store._db, "rex", "rex")
        store._db.execute("UPDATE wake_targets SET state='off', approved_by='ada' WHERE agent='rex'")
        off = show(store._db, "rex", "rex")
    assert pending["wake"] == "pending"
    assert pending["handshake"] is None
    assert off["wake"] == "off"
    assert off["handshake"] is None


def test_claude_helper_defaults_on_until_opt_out(board):
    store, _, ada, *_ = board
    store.join("kit", "claude", channels=["board"], parent=ada)
    with store._write():
        assert show(store._db, "kit", "kit")["parent_route"] == "on"
        off = parent_route(store._db, "kit", "kit", "off", _NOW)
        saved = store._db.execute("SELECT method FROM wake_targets WHERE agent='kit'").fetchone()
        again = show(store._db, "kit", "kit")
    assert off == {"agent": "kit", "parent_route": "off"}
    assert saved["method"] == "none"
    assert again["parent_route"] == "off"
    store.join("nib", "claude", channels=["board"], parent=ada)
    with store._write():
        led = parent_route(store._db, "ada", "nib", "off", _NOW)
        led_row = store._db.execute("SELECT method FROM wake_targets WHERE agent='nib'").fetchone()
    assert led == {"agent": "nib", "parent_route": "off"}
    assert led_row["method"] == "none"


def test_lead_must_still_belong_to_the_channel(board):
    store, _, ada, *_ = board
    _binding(store, "rex")
    with store._write():
        store._db.execute("DELETE FROM team_members WHERE agent='ada'")
        with pytest.raises(NotAllowed):
            show(store._db, "ada", "rex")
        with pytest.raises(NotAllowed):
            disable(store._db, "ada", "rex", _NOW)


def test_unknown_parent_route_target_is_not_allowed(board):
    store, _, ada, *_ = board
    with store._write():
        with pytest.raises(NotAllowed):
            parent_route(store._db, "ada", "nobody", "off", _NOW)
        with pytest.raises(InvalidTransition):
            parent_route(store._db, "ada", "rex", "off", _NOW)


def test_outsider_learns_nothing_from_parent_route(board):
    store, _, ada, _, ivy, _helper = board
    with store._write():
        for name in ("nobody", "rex", "pip"):
            with pytest.raises(NotAllowed):
                parent_route(store._db, "ivy", name, "off", _NOW)
        assert show(store._db, "pip", "pip")["parent_route"] == "off"


def test_self_disable_with_no_row_is_revoked(board):
    store, *_ = board
    with store._write():
        assert disable(store._db, "rex", "rex", _NOW) == {
            "agent": "rex", "state": "off", "approval": "revoked",
        }


def test_self_disable_of_unconfirmed_revokes(board):
    store, rex, *_ = board
    _binding(store, "rex", state="approved")
    with store._write():
        assert disable(store._db, "rex", "rex", _NOW)["approval"] == "revoked"
        assert enable(store._db, "rex", rex.handle, _UUID, _NOW) == "pending"
    with store._write():
        store._db.execute(
            "UPDATE wake_targets SET state='pending', approved_by=NULL, thread_uuid=? WHERE agent='rex'",
            (_UUID,),
        )
        assert disable(store._db, "rex", "rex", _NOW)["approval"] == "revoked"


def test_disable_cancels_only_that_agents_reserved_attempts(board):
    store, *_ = board
    _binding(store, "rex", state="verified")
    _reserve(store, "rex")
    _attempt(store, "rex", _NOW, "sent")
    _reserve(store, "ada")
    with store._write():
        assert disable(store._db, "rex", "rex", _NOW)["approval"] == "kept"
    assert _attempt_states(store) == [
        ("rex", "W", "cancelled"),
        ("rex", "H", "sent"),
        ("ada", "W", "reserved"),
    ]
    _reserve(store, "rex")
    with store._write():
        assert disable(store._db, "ada", "rex", _NOW)["approval"] == "revoked"
    assert _attempt_states(store)[-1] == ("rex", "W", "cancelled")


def test_parent_route_replace_cancels_reserved_attempts(board):
    store, *_ = board
    _binding(store, "pip", method="none", state="off", thread=None, approved_by=None)
    _reserve(store, "pip")
    with store._write():
        assert parent_route(store._db, "pip", "pip", "on", _NOW)["parent_route"] == "on"
    assert _attempt_states(store) == [("pip", "W", "cancelled")]

    _reserve(store, "pip")
    with store._write():
        assert parent_route(store._db, "ada", "pip", "off", _NOW)["parent_route"] == "off"
    assert _attempt_states(store)[-1] == ("pip", "W", "cancelled")

    _reserve(store, "pip")
    with store._write():
        store._db.execute(
            """UPDATE wake_targets
               SET method='codex_queue', thread_uuid=?, state='approved', approved_by='ada'
               WHERE agent='pip'""",
            (_UUID,),
        )
        with pytest.raises(InvalidTransition):
            parent_route(store._db, "pip", "pip", "on", _NOW)
        assert parent_route(store._db, "pip", "pip", "off", _NOW)["parent_route"] == "off"
    assert _attempt_states(store)[-1] == ("pip", "W", "reserved")


def test_self_disable_of_failed_requires_a_new_approval(board):
    store, rex, *_ = board
    _binding(store, "rex", state="failed")
    with store._write():
        assert disable(store._db, "rex", "rex", _NOW) == {
            "agent": "rex", "state": "off", "approval": "revoked",
        }
        assert enable(store._db, "rex", rex.handle, _UUID, _NOW) == "pending"


def test_terminal_binding_keeps_parent_route_off_and_hides_binding(board):
    store, _, ada, *_ = board
    helper = store.join("terminal", "claude", channels=["board"], parent=ada)
    _binding(store, helper.name, method="claude_channel", state="verified", session=helper.handle)
    with store._write():
        db = store._db
        view = show(db, ada.name, helper.name)
        assert view["wake"] == "verified"
        assert view["method"] == "claude_channel"
        assert view["thread"] is None
        assert view["parent_route"] == "off"
        with pytest.raises(InvalidTransition):
            parent_route(db, ada.name, helper.name, "on", _NOW)
        parent_route(db, ada.name, helper.name, "off", _NOW)
        assert show(db, ada.name, helper.name)["wake"] == "verified"


def test_assignment_parent_copy_matches_route_with_a_terminal_binding(board):
    store, _, lead, parent, *_ = board
    child = store.join("terminal", "claude", channels=["board"], parent=parent)
    _binding(store, child.name, method="claude_channel", state="verified", session=child.handle)

    def receives_copy():
        event = store.create_task(lead.name, "board", "One assignment", builder=child.name, team="claude")
        row = store._db.execute("SELECT parent FROM parent_copies WHERE event_id=?", (int(event.id[2:]),)).fetchone()
        return row is not None and row["parent"] == parent.name

    assert show(store._db, child.name, child.name)["parent_route"] == "off"
    assert not receives_copy()
    with store._write():
        disable(store._db, child.name, child.name, _NOW)
        parent_route(store._db, child.name, child.name, "on", _NOW)
    assert show(store._db, child.name, child.name)["parent_route"] == "on"
    assert receives_copy()


@pytest.mark.parametrize("state", ["stale", "failed", "off"])
def test_inactive_terminal_allows_parent_routing_again(board, state):
    store, _, lead, parent, *_ = board
    child = store.join("terminal", "claude", channels=["board"], parent=parent)
    _binding(store, child.name, method="claude_channel", state=state, session=child.handle)
    assert show(store._db, child.name, child.name)["parent_route"] == "on"
    task = store.create_task(lead.name, "board", "Deliver by parent", builder=child.name, team="claude")
    assert store._db.execute("SELECT parent FROM parent_copies WHERE event_id=?", (int(task.id[2:]),)).fetchone()[0] == parent.name
    with store._write():
        assert parent_route(store._db, child.name, child.name, "off", _NOW)["parent_route"] == "off"
        assert show(store._db, child.name, child.name)["parent_route"] == "off"
        assert parent_route(store._db, child.name, child.name, "on", _NOW)["parent_route"] == "on"
