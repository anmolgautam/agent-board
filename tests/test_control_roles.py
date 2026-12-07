"""Role replacement through the socket API on a controlled board."""

from contextlib import closing

import pytest

from agent_board.store import Store
from conftest import BUILDER, COORDINATOR
from helpers_server import CHANNEL, http_board


@pytest.fixture
def controlled_board(http_board):
    with closing(Store(http_board.database)) as store, store._write():
        store._db.execute("INSERT INTO board_control(singleton,channel) VALUES (1,?)", (CHANNEL,))
    return http_board


@pytest.mark.parametrize("role", ["lead", "coordinator"])
def test_control_lead_replacement_requires_holder_session_to_end(controlled_board, role):
    board = controlled_board
    route = f"/{role}/take"
    options = {"channel": CHANNEL, "replace": True, "expect": f"{COORDINATOR}:1"}

    refused = board.call("POST", route, as_agent=BUILDER, body=options)
    assert (refused.status, refused.data.get("error")) == (403, "not_allowed")
    holder = board.ok("POST", route, as_agent=COORDINATOR, body={"channel": CHANNEL})
    assert (holder["holder"], holder["generation"], holder["already_held"]) == (COORDINATOR, 1, True)

    with closing(Store(board.database)) as store, store._write() as now:
        store._db.execute("UPDATE sessions SET ended_at=? WHERE name=?", (now, COORDINATOR))

    stale = board.call("POST", route, as_agent=BUILDER, body=options | {"expect": f"{COORDINATOR}:2"})
    assert (stale.status, stale.data["error"]) == (409, "role_changed")
    replacement = board.ok("POST", route, as_agent=BUILDER, body=options)
    assert (replacement["holder"], replacement["generation"]) == (BUILDER, 2)


@pytest.mark.parametrize("http_board", [("other",)], indirect=True)
def test_control_boundary_does_not_change_other_leads_or_team_replacement(controlled_board):
    board = controlled_board
    board.take_coordinator("other")
    other = board.ok("POST", "/lead/take", as_agent=BUILDER,
                     body={"channel": "other", "replace": True, "expect": f"{COORDINATOR}:1"})
    assert (other["holder"], other["generation"]) == (BUILDER, 2)

    coordinator = board.ok("POST", "/team/take", as_agent=BUILDER, body={
        "channel": CHANNEL, "team": "claude", "replace": True, "expect": f"{COORDINATOR}:1",
    })
    assert (coordinator["holder"], coordinator["generation"]) == (BUILDER, 2)
