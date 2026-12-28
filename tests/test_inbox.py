"""GET /inbox: a pure read of unacked deliveries that never registers a wait and never acks."""

from time import sleep

import pytest

from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import BoardHTTP, http_board
from waits import MUST_HAPPEN


def _backlog(http: BoardHTTP, task: str, count: int) -> list[str]:
    return [http.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": f"note {n}"})["id"] for n in range(count)]


def test_inbox_lists_unacked_deliveries_oldest_first_like_raw_wait(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    _backlog(http_board, task, 2)
    page = http_board.ok("GET", "/inbox", as_agent=BUILDER)
    assert page.keys() == {"entries", "next_after"} and page["next_after"] is None
    raw = http_board.ok("GET", "/wait?timeout=0", as_agent=BUILDER)
    assert page["entries"] == raw["entries"]
    ids = [int(entry["id"].removeprefix("e-")) for entry in page["entries"]]
    assert ids == sorted(ids)
    assert http_board.ok("GET", "/inbox", as_agent=BUILDER) == page  # nothing was acked


def test_inbox_pages_with_an_after_cursor(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    http_board.drain(BUILDER)
    posted = _backlog(http_board, task, 5)
    first = http_board.ok("GET", "/inbox?limit=2", as_agent=BUILDER)
    assert [entry["id"] for entry in first["entries"]] == posted[:2]
    assert first["next_after"] == posted[1]
    second = http_board.ok("GET", f"/inbox?limit=2&after={first['next_after']}", as_agent=BUILDER)
    assert [entry["id"] for entry in second["entries"]] == posted[2:4]
    last = http_board.ok("GET", f"/inbox?limit=2&after={second['next_after']}", as_agent=BUILDER)
    assert ([entry["id"] for entry in last["entries"]], last["next_after"]) == (posted[4:], None)


def test_inbox_defaults_to_twenty_and_caps_at_fifty(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    http_board.drain(BUILDER)
    _backlog(http_board, task, 55)
    assert len(http_board.ok("GET", "/inbox", as_agent=BUILDER)["entries"]) == 20
    page = http_board.ok("GET", "/inbox?limit=500", as_agent=BUILDER)
    assert len(page["entries"]) == 50 and page["next_after"] == page["entries"][-1]["id"]


def test_inbox_skips_acked_entries_and_other_agents(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    http_board.drain(BUILDER)
    posted = _backlog(http_board, task, 2)
    http_board.ack(BUILDER, posted[0])
    assert [entry["id"] for entry in http_board.ok("GET", "/inbox", as_agent=BUILDER)["entries"]] == posted[1:]
    own = http_board.ok("GET", "/inbox", as_agent=COORDINATOR)["entries"]
    assert not {entry["id"] for entry in own} & set(posted)


@pytest.mark.parametrize("query", ["after=7", "after=e-0", "limit=0", "limit=x", "after=e-1&after=e-2", "type=post"])
def test_inbox_refuses_bad_arguments(http_board: BoardHTTP, query: str) -> None:
    reply = http_board.call("GET", f"/inbox?{query}", as_agent=BUILDER)
    assert (reply.status, reply.data["error"]) == (400, "invalid_input")


def test_inbox_needs_a_session(http_board: BoardHTTP) -> None:
    assert http_board.call("GET", "/inbox", unix=True).status == 401


def test_inbox_beside_a_live_listen_neither_replaces_nor_acks(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    http_board.drain(REVIEWER)
    listening = http_board.background_wait(REVIEWER, timeout=5)
    sleep(0.3)  # let the listen park
    for _ in range(3):
        assert http_board.ok("GET", "/inbox", as_agent=REVIEWER) == {"entries": [], "next_after": None}
    posted = _backlog(http_board, task, 1)
    delivered = listening.get(timeout=MUST_HAPPEN)
    assert not isinstance(delivered, Exception), delivered
    assert "replaced" not in delivered
    assert [entry["id"] for entry in delivered["entries"]] == posted
    assert [entry["id"] for entry in http_board.ok("GET", "/inbox", as_agent=REVIEWER)["entries"]] == posted


def test_raw_wait_by_contrast_displaces_a_live_listen(http_board: BoardHTTP) -> None:
    http_board.start()
    http_board.drain(REVIEWER)
    listening = http_board.background_wait(REVIEWER, timeout=5)
    sleep(0.3)
    http_board.ok("GET", "/wait?timeout=0", as_agent=REVIEWER)
    assert listening.get(timeout=MUST_HAPPEN) == {"replaced": True}
