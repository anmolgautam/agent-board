"""Agent presence service through an isolated server and temporary board."""

from contextlib import closing
from dataclasses import asdict
import json

import pytest

from agent_board.presence import WaitTicket
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, legacy_channels
from helpers_server import CHANNEL, http_board
from test_server_presence import _request, presence_board


def test_who_uses_real_agent_route_and_memory_only_observation(http_board):
    http_board.clock.advance(601)
    page = http_board.ok("GET", "/who", as_agent=BUILDER)
    assert page["channel"] == CHANNEL
    assert page["now"] == 701 and page["server_started_at"] == 100
    assert page["quiet_after_seconds"] == 600
    members = {agent["name"]: agent for agent in page["agents"]}
    assert members[BUILDER]["status"] == "active"
    assert members[BUILDER]["last_seen_at"] == 701
    assert members[COORDINATOR]["status"] == page["lead"]["status"] == "quiet"
    assert members[BUILDER]["pickup"] == {
        "source": "w2", "open": 0, "oldest_request": None, "oldest_waited_s": None, "capped": False,
    }
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        assert store._db.execute("SELECT last_seen FROM sessions WHERE name=?", (BUILDER,)).fetchone()[0] == 100


def test_who_requires_channel_when_ambiguous_and_rejects_foreign_channel(http_board):
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        legacy_channels(store, BUILDER, [CHANNEL, "other"], team="claude")
    assert http_board.call("GET", "/who", as_agent=BUILDER).data["error"] == "invalid_input"
    assert http_board.call("GET", "/who?channel=private", as_agent=BUILDER).data["error"] == "not_allowed"
    assert http_board.ok("GET", "/who?channel=other", as_agent=BUILDER)["channel"] == "other"


def test_owner_delegate_is_bounded_and_read_only(board):
    changes = board.store._db.total_changes
    pages = board.store.who_owner([CHANNEL], per_channel=1)
    assert len(pages[CHANNEL].agents) == 1
    assert board.store._db.total_changes == changes
    assert set(asdict(pages[CHANNEL])) >= {"channel", "agents", "lead"}


@pytest.mark.parametrize("query", ["channel=", "before=", "bogus=x", "channel=a&channel=b"])
def test_who_rejects_unapproved_or_ambiguous_queries(http_board, query):
    assert http_board.call("GET", f"/who?{query}", as_agent=BUILDER).data["error"] == "invalid_input"


def test_route_and_owner_reader_overlay_current_wait_and_ignore_old_handle(presence_board):
    server, store, clock, agent = presence_board
    lead = store.join("channel-lead", "claude")
    store.coordinator_take(lead.name, "general")
    clock.advance(601)
    old_seen = server.capture_seen(lead.name, lead.handle)
    server.record_seen(old_seen)
    server._waits[lead.name] = WaitTicket(lead.handle, 690)

    code, page = _request(server, "GET", "/who?before=channel-lead", agent)
    assert code == 200 and page["agents"] == []
    assert page["lead"]["status"] == "waiting"
    owner_pages = server.read_owner_presence(["general"])
    lead_agent = next(member for member in owner_pages["general"].agents if member.name == lead.name)
    assert (lead_agent.status, lead_agent.waiting_since, lead_agent.last_seen_at) == ("waiting", 690, 701)

    clock.advance(1)
    resumed = store.resume(lead, "claude")
    before = store._db.total_changes
    code, page = _request(server, "GET", "/who", agent)
    assert code == 200
    member = next(row for row in page["agents"] if row["name"] == lead.name)
    assert (page["lead"]["status"], member["status"], member["waiting_since"]) == ("active", "active", None)
    assert member["last_seen_at"] == 702
    assert store._db.total_changes == before
    serialized = json.dumps(page)
    for value in (lead.handle, lead.secret, resumed.handle, resumed.secret, agent.handle, agent.secret):
        assert value not in serialized
    assert all("status" not in slot for slot in page["coordinators"])


def test_owner_socket_does_not_expose_agent_presence(presence_board):
    server, _store, _clock, agent = presence_board
    assert _request(server, "GET", "/who", agent, owner=True)[0] == 403
