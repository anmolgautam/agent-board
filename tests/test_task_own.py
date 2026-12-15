from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from agent_board.errors import CauseReused, ClaimLost, FilesOverlap, InvalidInput, InvalidTransition, TooLarge
from agent_board.store import LEASE_SECONDS, Event, Store
from conftest import BUILDER, COORDINATOR, OWNER, REPLACEMENT, REVIEWER
from helpers_server import CHANNEL, http_board
from test_cli import cli


def _own(store, task, claim, path, cause, *, actor=BUILDER):
    from agent_board.store_grants import own

    return own(store, actor, task, claim, path, cause=cause)


def _cause(board, task):
    return board.store.read_thread(OWNER, task)[0].id


def test_own_appends_the_path_event_and_inbox_entry_once(board):
    task, claim = board.start()
    cause = _cause(board, task)
    before = board.store.handoff(OWNER, task).owned_files
    event = _own(board.store, task, claim.id, "src/New file.py", cause)

    assert (event.type, event.cause, event.task_id) == ("task.own", cause, task)
    assert event.data == {"path": "src/New file.py"}
    assert board.store.handoff(OWNER, task).owned_files == (*before, "src/New file.py")
    assert _own(board.store, task, claim.id, "src/New file.py", cause) == event
    assert [item for item in board.store.read_thread(OWNER, task) if item.type == "task.own"] == [event]
    assert event.id in {item.id for item in board.store.inbox(REVIEWER)}
    with pytest.raises(CauseReused):
        _own(board.store, task, claim.id, "src/other.py", cause)


def test_own_requires_the_current_editing_claim(board):
    task, claim = board.start()
    cause = _cause(board, task)
    with pytest.raises(ClaimLost):
        _own(board.store, task, claim.id, "src/new.py", cause, actor=REPLACEMENT)
    with pytest.raises(ClaimLost):
        _own(board.store, task, "c-999", "src/new.py", cause)

    board.store.review_request(BUILDER, task, claim.id, "abcdef0" + "0" * 33)
    with pytest.raises(InvalidTransition):
        _own(board.store, task, claim.id, "src/new.py", cause)
    assert "src/new.py" not in board.store.handoff(OWNER, task).owned_files


def test_own_rejects_an_expired_claim_and_a_cause_from_another_task(board):
    task, claim = board.start()
    other = board.create()
    with pytest.raises(InvalidInput):
        _own(board.store, task, claim.id, "src/new.py", _cause(board, other))
    board.clock.advance(LEASE_SECONDS + 1)
    with pytest.raises(ClaimLost):
        _own(board.store, task, claim.id, "src/new.py", _cause(board, task))
    handoff = board.store.handoff(OWNER, task)
    assert (handoff.state, "src/new.py" in handoff.owned_files) == ("stale", False)


def test_own_excludes_its_task_and_reports_another_open_task_by_id(board):
    task, claim = board.start()
    other = board.store.create_task(COORDINATOR, CHANNEL, "Own the docs", owned_files=["Docs/Café"])
    cause = _cause(board, task)
    with pytest.raises(FilesOverlap) as error:
        _own(board.store, task, claim.id, "docs/Cafe\u0301/readme.md", cause)
    assert error.value.details["task_id"] == other.task_id
    assert other.task_id in str(error.value)

    event = _own(board.store, task, claim.id, "context", cause)
    assert event.data["path"] == "context"


@pytest.mark.parametrize("path", ["", "/", ".", "a/../b", "a//b", "a/.GiT/b", "a/.ENV.sample", "src/*.py", "src/[ab]", "a\\b", "a\0b"])
def test_own_rejects_unsafe_or_nonliteral_paths(board, path):
    task, claim = board.start()
    with pytest.raises(InvalidInput):
        _own(board.store, task, claim.id, path, _cause(board, task))


@pytest.mark.parametrize("path", ["src/a\nb.py", "src/\u202eexample.py", " src/example.py", "src/example.py "])
def test_own_rejects_nonprinting_characters_and_edge_whitespace(board, path):
    task, claim = board.start()
    before = board.store.handoff(OWNER, task).owned_files
    with pytest.raises(InvalidInput):
        _own(board.store, task, claim.id, path, _cause(board, task))
    assert board.store.handoff(OWNER, task).owned_files == before


@pytest.mark.parametrize(("path", "limit"), [("é" * 513, 1024), ("a/" * 64 + "b", 64)])
def test_own_rejects_paths_over_the_size_or_component_limit(board, path, limit):
    task, claim = board.start()
    with pytest.raises(TooLarge) as error:
        _own(board.store, task, claim.id, path, _cause(board, task))
    assert error.value.details["limit"] == limit


def test_own_refuses_a_fifty_first_path_without_invalidating_a_replay(board):
    created = board.store.create_task(COORDINATOR, CHANNEL, "Many files", owned_files=[f"src/{i}.py" for i in range(49)])
    claim = board.store.claim(BUILDER, created.task_id, worktree=board.worktree)
    event = _own(board.store, created.task_id, claim.id, "src/next.py", created.id)
    cause = board.store.post(OWNER, created.task_id, "Another file")
    with pytest.raises(TooLarge) as error:
        _own(board.store, created.task_id, claim.id, "src/overflow.py", cause.id)
    assert error.value.details["limit"] == 50
    assert _own(board.store, created.task_id, claim.id, "src/next.py", created.id) == event
    assert len(board.store.handoff(OWNER, created.task_id).owned_files) == 50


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
        first_result, second_result = pool.submit(run, first), pool.submit(run, second)
        return first_result.result(timeout=10), second_result.result(timeout=10)


@pytest.mark.parametrize("competing", ["grant", "create"])
def test_racing_owners_cannot_reserve_the_same_path_on_separate_connections(board, competing):
    task, claim = board.start()
    cause = _cause(board, task)
    path = "src/race.py"

    if competing == "grant":
        other, other_claim = board.start()
        other_cause = _cause(board, other)

        def compete(store):
            return _own(store, other, other_claim.id, path, other_cause)
    else:
        def compete(store):
            return store.create_task(COORDINATOR, CHANNEL, "Competing ownership", owned_files=[path])

    outcomes = _race(board, lambda store: _own(store, task, claim.id, path, cause), compete)
    winner, = (item for item in outcomes if isinstance(item, Event))
    refusal, = (item for item in outcomes if isinstance(item, FilesOverlap))
    assert refusal.details["task_id"] == winner.task_id
    assert path in board.store.handoff(OWNER, winner.task_id).owned_files


def test_own_rolls_back_the_path_thread_and_inbox_on_failed_event(board):
    task, claim = board.start()
    cause = _cause(board, task)
    files = board.store.handoff(OWNER, task).owned_files
    thread = board.store.read_thread(OWNER, task)
    inbox = board.store.inbox(REVIEWER)

    def fail(_event_id):
        raise RuntimeError("injected event failure")

    with closing(Store(board.path, clock=board.clock)) as store:
        store._event_fault = fail
        with pytest.raises(RuntimeError, match="injected event failure"):
            _own(store, task, claim.id, "src/new.py", cause)
    assert board.store.handoff(OWNER, task).owned_files == files
    assert board.store.read_thread(OWNER, task) == thread
    assert board.store.inbox(REVIEWER) == inbox
    assert _own(board.store, task, claim.id, "src/new.py", cause).type == "task.own"


def test_task_own_api_accepts_one_path_and_returns_only_the_conflict_id(http_board):
    made = http_board.create()
    task, cause = made["task_id"], made["id"]
    claim = http_board.ok("POST", "/claim", as_agent=BUILDER, body=http_board.claim_body(task))
    url = f"/tasks/{task}/own"
    fields = {"path": "src/new.py", "claim_id": claim["id"], "cause": cause}
    event = http_board.ok("POST", url, as_agent=BUILDER, body=fields)
    assert event["type"] == "task.own"
    received = http_board.ok("GET", "/wait?timeout=0", as_agent=REVIEWER)
    assert event["id"] in {item["id"] for item in received["entries"]}

    invalid = http_board.call("POST", url, as_agent=BUILDER, body={**fields, "path": ["src/one", "src/two"]})
    assert (invalid.status, invalid.data) == (400, {"error": "invalid_input"})
    other = http_board.create()
    blocked = {**fields, "path": other["data"]["owned_files"][0], "cause": event["id"]}
    denied = http_board.call("POST", url, as_agent=BUILDER, body=blocked)
    assert (denied.status, denied.data) == (409, {"error": "files_overlap", "task_id": other["task_id"]})


def test_task_own_cli_uses_saved_claim_and_shows_event_and_conflict(cli, http_board):
    made = http_board.create()
    task, cause = made["task_id"], made["id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    event = cli.data(BUILDER, "task", "own", task, "src/new.py", "--cause", cause)
    assert (event["type"], event["cause"], event["data"]["path"]) == ("task.own", cause, "src/new.py")
    assert cli.data(BUILDER, "task", "own", task, "src/new.py", "--cause", cause) == event
    assert "src/new.py" in cli.data(BUILDER, "handoff", task)["owned_files"]
    assert f"{event['id']} {BUILDER} task.own src/new.py" in cli.ok(BUILDER, "read", task)

    other = http_board.create()
    blocked_path = other["data"]["owned_files"][0]
    new_cause = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "Need another file"})
    rejected = cli.call(BUILDER, "task", "own", task, blocked_path, "--cause", new_cause["id"])
    assert rejected.returncode == 3 and "files_overlap" in rejected.stderr and other["task_id"] in rejected.stderr
    assert blocked_path not in rejected.stderr
