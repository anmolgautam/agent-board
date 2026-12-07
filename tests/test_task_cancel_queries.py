"""Projections and reservations must use the whole set of closed states."""
import json

import pytest

from agent_board import states
from agent_board.errors import ClaimLost
from agent_board.store_eligibility import _reservations
from agent_board.store_presence import _claims
from conftest import BUILDER, COORDINATOR


@pytest.mark.parametrize("projection", ["presence", "sidebar", "worktree", "files", "lead", "claim_status"])
def test_queries_follow_all_closed_states(board, monkeypatch, projection):
    store = board.store
    task, claim = board.start()
    # Simulate a third terminal state without teaching production code its spelling.
    monkeypatch.setattr(states, "CLOSED_STATES", (*states.CLOSED_STATES, "archived"))
    monkeypatch.setattr(states, "STATES", (*states.STATES, "archived"))
    with store._write():
        store._db.execute("UPDATE tasks SET state='archived' WHERE id=?", (int(task[1:]),))
    if projection == "presence":
        members = json.dumps([["#ctx-fix", BUILDER]])
        assert not _claims(store._db, members, board.clock.now())
    elif projection == "sidebar":
        assert task not in {item.id for item in store.task_overview(COORDINATOR)}
    elif projection == "lead":
        store.lead_take(BUILDER, "#ctx-fix", replace=True, expect=f"{COORDINATOR}:1")
    elif projection == "files":
        assert int(task[1:]) not in _reservations(store._db, "#ctx-fix", reservations_only=True).keys_by_task
    elif projection == "worktree":
        store._check_worktree_available(claim.worktree)
    else:
        with pytest.raises(ClaimLost):
            store.claim_status(BUILDER, task, None)
