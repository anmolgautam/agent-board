"""Per-task inbox reads and waits, including long poll registration."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_board.errors import InvalidInput
from agent_board.store_common import MAX_PAGE_SIZE
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import http_board
from test_cli import cli
from test_store_rooms import room
from test_wait import watch_inbox
from waits import MUST_HAPPEN


def test_task_filter_is_applied_before_page_limit_and_combines_with_type(board):
    first = board.create()
    store = board.store
    for _ in range(MAX_PAGE_SIZE + 1):
        store.post(COORDINATOR, first, f"@{REVIEWER} progress")
    selected = board.create()
    one = store.post(COORDINATOR, selected, f"@{REVIEWER} selected")
    two = store.post(COORDINATOR, selected, f"@{REVIEWER} also selected")
    assert one not in store.inbox(REVIEWER)
    args = {"task_id": selected, "event_types": ["post"]}
    assert store.inbox(REVIEWER, limit=1, **args) == [one]
    assert store.inbox(REVIEWER, **args) == [one, two]
    assert store.inbox(OBSERVER, **args) == []
    assert store.inbox(REVIEWER, task_id="T99999") == []


def test_numeric_task_filter_never_matches_a_room_subject(board):
    target = room(board.store)
    entry = board.store.post(BUILDER, target, f"@{OBSERVER} question")
    task = "T" + target[1:]
    assert board.store.inbox(OBSERVER, task_id=task) == []
    assert board.store.ack_all(OBSERVER, task_id=task) == 0
    assert entry in board.store.inbox(OBSERVER)


def test_invalid_task_input_raises_typed_error(board):
    with pytest.raises(InvalidInput):
        board.store.inbox(BUILDER, task_id="R1")


def test_cli_wait_selects_task_with_or_without_types_and_preserves_delivery(cli, http_board):
    other = http_board.create()
    chosen = http_board.create()
    args = ("wait", "--for-me", "--timeout", "0")
    selection = ("--task", chosen["task_id"])
    assert cli.data(BUILDER, *args, *selection) == {"entries": [chosen]}
    post = http_board.ok("POST", f"/tasks/{chosen['task_id']}/post", as_agent=COORDINATOR,
                         body={"text": f"@{BUILDER} progress"})
    assert cli.data(BUILDER, *args, *selection, "--type", "post,question.ask") == {"entries": [post]}
    assert cli.data(BUILDER, *args) == {"entries": [other, chosen, post]}
    assert cli.call(BUILDER, "wait", *selection).returncode == 2


@pytest.mark.parametrize("value", ["", "T0", "T01", "R1", "T9223372036854775808", "T1&task=T2"])
def test_http_wait_rejects_bad_task_filter(http_board, value):
    result = http_board.call("GET", f"/wait?timeout=0&task={value}", as_agent=BUILDER)
    # A malformed id says why; a repeated filter is refused without one.
    expected = {"error": "invalid_input"} if "&" in value else {"error": "invalid_input", "why": "bad_id"}
    assert (result.status, result.data) == (400, expected)


def test_invalid_task_filter_does_not_replace_existing_wait(http_board, monkeypatch):
    target = http_board.create()["task_id"]
    other = http_board.create()["task_id"]
    checks = watch_inbox(monkeypatch, OBSERVER)

    def post(task):
        return http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": f"@{OBSERVER} message"})

    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(http_board.ok, "GET", f"/wait?timeout=3&task={target}", as_agent=OBSERVER)
        assert checks.get(timeout=MUST_HAPPEN) == []
        assert http_board.call("GET", "/wait?timeout=0&task=bad", as_agent=OBSERVER).status == 400
        skip = post(other)
        selected = post(target)
        assert waiting.result(timeout=1) == {"entries": [selected]}
    assert http_board.ok("GET", "/wait?timeout=0", as_agent=OBSERVER) == {"entries": [skip, selected]}
