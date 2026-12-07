"""Lead grants of one extra path, recorded for the ownership gate."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from agent_board.errors import CauseReused, FilesOverlap, InvalidInput, InvalidTransition, NotAllowed, TooLarge
from agent_board.store import LEASE_SECONDS, Event, Store
from agent_board.store_grants import agent_side, grant, host_grant_allowed
from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import CHANNEL, http_board
from test_cli import cli

# Five extra paths is a realistic approval. The cap is ten times that.
_TEN_TIMES_REALISTIC = 50


def _grant(store, task, path, cause, *, actor=COORDINATOR):
    return grant(store, actor, task, path, cause=cause)


def _cause(board, task):
    return board.store.read_thread(COORDINATOR, task)[0].id


def test_side_is_unset_until_a_later_field_exists(board):
    assert agent_side(board.store, COORDINATOR) is None
    assert host_grant_allowed(None) is True
    assert host_grant_allowed("host") is True
    assert host_grant_allowed("guest") is False


def test_ctx_lead_may_grant_and_codex_builder_1_is_refused(board):
    """Allowed actor: ctx-lead, the channel lead. Refused actor: codex-builder-1, the claim holder."""
    assert (COORDINATOR, BUILDER) == ("ctx-lead", "codex-builder-1")
    task, _claim = board.start()
    cause = _cause(board, task)
    before = board.store.handoff(COORDINATOR, task).owned_files

    event = _grant(board.store, task, "src/New file.py", cause)

    assert event.author == "ctx-lead"
    assert (event.type, event.cause, event.task_id) == ("task.grant", cause, task)
    assert event.data == {"path": "src/New file.py"}
    handoff = board.store.handoff(COORDINATOR, task)
    assert handoff.owned_files == (*before, "src/New file.py")
    assert handoff.grants == ("src/New file.py",)
    assert _grant(board.store, task, "src/New file.py", cause) == event
    assert [item for item in board.store.read_thread(COORDINATOR, task) if item.type == "task.grant"] == [event]
    assert event.id in {item.id for item in board.store.inbox(BUILDER)}
    with pytest.raises(CauseReused):
        _grant(board.store, task, "src/other.py", cause)
    fresh = board.store.post(COORDINATOR, task, "another file")
    with pytest.raises(NotAllowed) as refused:
        _grant(board.store, task, "src/other.py", fresh.id, actor=BUILDER)
    assert refused.value.details["reason"] == "not_lead"
    with pytest.raises(NotAllowed) as reviewer:
        _grant(board.store, task, "src/other.py", fresh.id, actor=REVIEWER)
    assert reviewer.value.details["reason"] == "not_lead"


def test_a_guest_lead_cannot_grant(board, monkeypatch):
    task = board.create()
    cause = _cause(board, task)
    monkeypatch.setattr("agent_board.store_grants.agent_side", lambda _store, _actor: "guest")
    with pytest.raises(NotAllowed) as refused:
        _grant(board.store, task, "src/guest.py", cause)
    assert refused.value.details["reason"] == "host_only"
    assert "src/guest.py" not in board.store.handoff(COORDINATOR, task).owned_files


def test_grant_does_not_need_a_live_claim(board):
    ready = board.create()
    event = _grant(board.store, ready, "src/before.py", _cause(board, ready))
    assert event.type == "task.grant"
    task, _claim = board.start()
    board.clock.advance(LEASE_SECONDS + 1)
    cause = board.store.post(COORDINATOR, task, "still needed").id
    granted = _grant(board.store, task, "src/after-expiry.py", cause)
    handoff = board.store.handoff(COORDINATOR, task)
    assert granted.data["path"] == "src/after-expiry.py"
    assert handoff.state == "stale"
    assert "src/after-expiry.py" in handoff.grants


def test_grant_refuses_a_closed_task_and_an_already_recorded_path(board):
    task = board.create()
    cause = _cause(board, task)
    existing = board.store.handoff(COORDINATOR, task).owned_files[0]
    with pytest.raises(InvalidInput):
        _grant(board.store, task, existing, cause)
    board.store.task_cancel(COORDINATOR, task, "stop")
    with pytest.raises(InvalidTransition) as error:
        _grant(board.store, task, "src/late.py", cause)
    assert error.value.details["action"] == "task.grant"
    assert "src/late.py" not in board.store.handoff(COORDINATOR, task).owned_files


def test_grant_rejects_a_cause_from_another_task(board):
    task = board.create()
    other = board.create()
    with pytest.raises(InvalidInput):
        _grant(board.store, task, "src/new.py", _cause(board, other))


def test_grant_reports_another_open_task_by_id(board):
    task = board.create()
    other = board.store.create_task(COORDINATOR, CHANNEL, "Own the docs", owned_files=["Docs/Café"])
    with pytest.raises(FilesOverlap) as error:
        _grant(board.store, task, "docs/Cafe\u0301/readme.md", _cause(board, task))
    assert error.value.details["task_id"] == other.task_id


@pytest.mark.parametrize("path", ["", "src/*.py", "a/../b", " src/example.py"])
def test_grant_rejects_unsafe_or_nonliteral_paths(board, path):
    task = board.create()
    with pytest.raises(InvalidInput):
        _grant(board.store, task, path, _cause(board, task))


def test_grant_accepts_ten_times_a_realistic_load_and_refuses_one_more(board):
    created = board.store.create_task(COORDINATOR, CHANNEL, "Many grants", owned_files=[])
    cause = created.id
    first = None
    for index in range(_TEN_TIMES_REALISTIC):
        event = _grant(board.store, created.task_id, f"src/{index}.py", cause)
        first = event if first is None else first
        cause = board.store.post(COORDINATOR, created.task_id, f"next {index}").id
    handoff = board.store.handoff(COORDINATOR, created.task_id)
    assert len(handoff.owned_files) == _TEN_TIMES_REALISTIC
    assert len(handoff.grants) == _TEN_TIMES_REALISTIC
    assert _grant(board.store, created.task_id, "src/0.py", created.id) == first
    with pytest.raises(TooLarge) as error:
        _grant(board.store, created.task_id, "src/overflow.py", cause)
    assert error.value.details["limit"] == _TEN_TIMES_REALISTIC
    assert len(board.store.handoff(COORDINATOR, created.task_id).owned_files) == _TEN_TIMES_REALISTIC


def _race(board, first: Callable[[Store], Event], second: Callable[[Store], Event]):
    start = Barrier(2, timeout=5)

    def run(operation):
        with closing(Store(board.path, clock=board.clock)) as store:
            start.wait()
            try:
                return operation(store)
            except FilesOverlap as error:
                return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        started = pool.submit(run, first), pool.submit(run, second)
        return started[0].result(timeout=10), started[1].result(timeout=10)


def test_racing_grants_cannot_reserve_the_same_path(board):
    first = board.create()
    second = board.create()
    path = "src/race.py"
    outcomes = _race(
        board,
        lambda store: _grant(store, first, path, _cause(board, first)),
        lambda store: _grant(store, second, path, _cause(board, second)),
    )
    winner, = (item for item in outcomes if isinstance(item, Event))
    refusal, = (item for item in outcomes if isinstance(item, FilesOverlap))
    assert refusal.details["task_id"] == winner.task_id
    assert path in board.store.handoff(COORDINATOR, winner.task_id).grants


def test_grant_rolls_back_the_path_and_event_together(board):
    task = board.create()
    cause = _cause(board, task)
    files = board.store.handoff(COORDINATOR, task).owned_files
    thread = board.store.read_thread(COORDINATOR, task)

    def fail(_event_id):
        raise RuntimeError("injected event failure")

    with closing(Store(board.path, clock=board.clock)) as store:
        store._event_fault = fail
        with pytest.raises(RuntimeError, match="injected event failure"):
            _grant(store, task, "src/new.py", cause)
    assert board.store.handoff(COORDINATOR, task).owned_files == files
    assert board.store.read_thread(COORDINATOR, task) == thread
    assert _grant(board.store, task, "src/new.py", cause).type == "task.grant"


def test_task_grant_api_allows_the_lead_and_refuses_the_builder(http_board):
    made = http_board.create()
    task, cause = made["task_id"], made["id"]
    url = f"/tasks/{task}/grant"
    event = http_board.ok("POST", url, as_agent=COORDINATOR, body={"path": "src/extra.py", "cause": cause})
    assert (event["type"], event["author"], event["data"]) == ("task.grant", COORDINATOR, {"path": "src/extra.py"})
    received = http_board.ok("GET", "/wait?timeout=0", as_agent=BUILDER)
    assert event["id"] in {item["id"] for item in received["entries"]}

    denied = http_board.call("POST", url, as_agent=BUILDER, body={"path": "src/other.py", "cause": event["id"]})
    assert (denied.status, denied.data) == (403, {"error": "not_allowed", "reason": "not_lead"})
    other = http_board.create()
    blocked = http_board.call(
        "POST", url, as_agent=COORDINATOR,
        body={"path": other["data"]["owned_files"][0], "cause": event["id"]},
    )
    assert (blocked.status, blocked.data) == (409, {"error": "files_overlap", "task_id": other["task_id"]})


def test_task_grant_cli_records_the_lead_and_shows_a_conflict(cli, http_board):
    made = http_board.create()
    task, cause = made["task_id"], made["id"]
    event = cli.data(COORDINATOR, "task", "grant", task, "src/extra.py", "--cause", cause)
    assert (event["type"], event["author"], event["cause"], event["data"]["path"]) == (
        "task.grant", COORDINATOR, cause, "src/extra.py",
    )
    assert cli.data(COORDINATOR, "task", "grant", task, "src/extra.py", "--cause", cause) == event
    handoff = cli.data(COORDINATOR, "handoff", task)
    assert "src/extra.py" in handoff["owned_files"]
    assert "src/extra.py" in handoff["grants"]
    assert f"{event['id']} {COORDINATOR} task.grant src/extra.py" in cli.ok(COORDINATOR, "read", task)

    refused = cli.call(BUILDER, "task", "grant", task, "src/other.py", "--cause", event["id"])
    assert refused.returncode == 3 and "not_allowed" in refused.stderr

    other = http_board.create()
    blocked_path = other["data"]["owned_files"][0]
    rejected = cli.call(COORDINATOR, "task", "grant", task, blocked_path, "--cause", event["id"])
    assert rejected.returncode == 3 and "files_overlap" in rejected.stderr and other["task_id"] in rejected.stderr
    assert blocked_path not in rejected.stderr


def test_task_grant_is_a_wait_and_ack_type_filter(http_board):
    made = http_board.create()
    task, cause = made["task_id"], made["id"]
    event = http_board.ok("POST", f"/tasks/{task}/grant", as_agent=COORDINATOR, body={"path": "src/extra.py", "cause": cause})
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": f"@{BUILDER} other news"})
    filtered = http_board.ok("GET", "/wait?timeout=0&type=task.grant", as_agent=BUILDER)
    assert [item["id"] for item in filtered["entries"]] == [event["id"]]
    assert http_board.ok("POST", "/ack", as_agent=BUILDER, body={"all": True, "type": "task.grant"}) == {"acked": 1}
    remaining = http_board.ok("GET", "/wait?timeout=0", as_agent=BUILDER)
    assert event["id"] not in {item["id"] for item in remaining["entries"]}


def test_parse_grants_keeps_event_order_and_drops_repeats():
    from agent_board.store_grants import parse_grants

    assert parse_grants('[[9, "b.py"], [3, "a.py"], [12, "a.py"], [15, null]]') == ("a.py", "b.py")
    assert parse_grants(None) == ()
