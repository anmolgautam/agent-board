"""One Needs you list, built once for the sidebar, the Dashboard and the phone tab."""

import json
from uuid import uuid4

import pytest

from agent_board.store_identity import ensure_channel
from agent_board.store_threads import AllBoards, Boards
from agent_board.web_api import needs_you, task_catalog
from agent_board.web_api.boards import read_presence
from agent_board.web_api.context import WakeRuntime
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER
from helpers_server import http_board  # noqa: F401

BOARD = "#ctx-fix"
CONNECTED = (True, lambda agent, handle, binding: True)


def _task(board, state, *, decision=None, at=100, channel=BOARD, title="A task"):
    db = board.store._db
    with board.store._write():
        ensure_channel(db, channel)
        task = db.execute("INSERT INTO threads(channel, kind) VALUES (?, 'task') RETURNING id", (channel,)).fetchone()[0]
        db.execute("INSERT INTO tasks(id, channel, owned_files, state) VALUES (?, ?, '[]', ?)", (task, channel, state))
        event = "INSERT INTO events(thread_id, type, created_at, data, state) VALUES (?, ?, ?, ?, ?) RETURNING id"
        db.execute(event, (task, "task.create", at, json.dumps({"text": title}), state))
        if decision is not None:
            ask = db.execute(event, (task, "decision.ask", at, json.dumps({"question": decision}), state)).fetchone()[0]
            db.execute(
                "INSERT INTO decisions(task_id,question,recommendation,options,ask_event_id) VALUES (?,?,'A','[]',?)",
                (task, decision, ask),
            )
    return f"T{task}"


def _wake(board, agent, method, state="pending", *, at=50, window=None):
    with board.store._write():
        handle = window or board.store._db.execute(
            "SELECT handle FROM sessions WHERE name=? AND ended_at IS NULL", (agent,)).fetchone()[0]
        board.store._db.execute(
            "INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at) VALUES (?,?,?,?,?,?)",
            (agent, method, str(uuid4()), state, handle, at),
        )


def _lane(board, *, scope=None, channel=BOARD, wake=CONNECTED):
    return task_catalog.read_lane(board.store._db, scope or AllBoards(), channel, 100, 0, 200, wake=WakeRuntime(*wake))


def _group(lane, key):
    return next(group for group in lane.groups if group.key == key)


def test_one_list_holds_decisions_merges_and_wake_requests(board):
    asked = _task(board, "blocked_owner", decision="Which **one**?", at=90)
    ready = _task(board, "passed_review", at=95)
    building = _task(board, "building")
    question = _task(board, "in_review")
    _wake(board, BUILDER, "codex_queue", at=50)
    lane = _lane(board)
    needs = lane.needs_you
    assert [(item.task.id, item.question) for item in needs.decisions.items] == [(asked, "Which **one**?")]
    assert needs.decisions.items[0].decision_id.startswith("D-")
    assert needs.decisions.items[0].asked_at.timestamp() == 90
    assert [item.id for item in needs.merges.items] == [ready]
    assert [item.model_dump(mode="json") for item in needs.wake_requests.items] == [
        {"agent": BUILDER, "command": f"board wake approve {BUILDER}", "asked_at": "1970-01-01T00:00:50Z", "fix": {
            "say": "Approve its wake request. Run this in your own terminal:", "text": f"board wake approve {BUILDER}",
            "kind": "run", "then": None,
        }},
    ]
    assert (needs.decisions.count, needs.merges.count, needs.wake_requests.count) == (1, 1, 1)
    group = _group(lane, "needs_you")
    assert (group.count, needs.count, needs.capped) == (3, 3, False)
    assert [item.id for item in group.preview] == [asked, ready]
    assert {item.id for item in _group(lane, "in_motion").preview} == {building, question}
    assert _group(lane, "in_motion").count == 2


def test_a_task_with_a_decision_and_a_passed_review_counts_once_as_a_decision(board):
    task = _task(board, "passed_review", decision="Which one?")
    needs = _lane(board).needs_you
    assert needs.count == 1
    assert [item.task.id for item in needs.decisions.items] == [task]
    assert needs.merges.items == []


def test_all_tasks_files_a_task_ready_to_merge_under_needs_you(board):
    ready = _task(board, "passed_review")
    asked = _task(board, "blocked_owner", decision="Which one?")
    rows, counts = task_catalog._read_catalog(
        board.store._db, AllBoards(), task_catalog.TaskQuery(group="needs_you"), now=100, normalized="", before=None,
    )
    assert {item.id for _, item in rows} == {ready, asked}
    assert (counts["needs_you"], counts["in_motion"]) == (2, 0)


@pytest.mark.parametrize("state", ["approved", "verified", "off", "stale", "failed"])
def test_only_a_pending_wake_is_a_request(board, state):
    _wake(board, BUILDER, "codex_queue", state)
    assert _lane(board).needs_you.count == 0


def test_a_request_that_approval_cannot_finish_is_left_out(board):
    _wake(board, REVIEWER, "claude_channel")
    _wake(board, BUILDER, "codex_queue")
    _wake(board, REPLACEMENT, "codex_queue", window="replacedwindow")
    _wake(board, COORDINATOR, "codex_queue")  # The method does not match the tool.
    assert [item.agent for item in _lane(board).needs_you.wake_requests.items] == [REVIEWER, BUILDER]
    offline = (True, lambda agent, handle, binding: False)
    assert [item.agent for item in _lane(board, wake=offline).needs_you.wake_requests.items] == [BUILDER]
    no_runner = (False, lambda agent, handle, binding: True)
    assert [item.agent for item in _lane(board, wake=no_runner).needs_you.wake_requests.items] == [REVIEWER]
    assert _lane(board, wake=(False, None)).needs_you.count == 0
    with board.store._write():
        board.store._db.execute("UPDATE sessions SET ended_at=99 WHERE name=?", (REVIEWER,))
    assert [item.agent for item in _lane(board).needs_you.wake_requests.items] == [BUILDER]


def test_the_agents_page_and_the_list_agree_on_who_needs_approval(board):
    for agent, method in ((REVIEWER, "claude_channel"), (BUILDER, "codex_queue"), (COORDINATOR, "codex_queue")):
        _wake(board, agent, method)
    _wake(board, REPLACEMENT, "codex_queue", window="replacedwindow")
    for wake in (CONNECTED, (False, None), (True, None)):
        rows = read_presence(
            board.store._db, AllBoards(), board=BOARD, before=None, limit=50, now=100,
            wake=WakeRuntime(*wake),
        )
        pending = {row.name for row in rows if row.wake is not None and row.wake.state == "pending"}
        assert pending == {item.agent for item in _lane(board, wake=wake).needs_you.wake_requests.items}


def _as_opencode(board, agent):
    with board.store._write():
        board.store._db.execute("UPDATE agents SET kind='opencode' WHERE name=?", (agent,))


def test_the_owner_is_asked_to_approve_an_opencode_chat(board):
    _as_opencode(board, BUILDER)
    _wake(board, BUILDER, "opencode_session")
    # The chat's service says nothing about Codex or about a terminal channel, so neither can hide the request.
    for wake in (CONNECTED, (False, None)):
        requests = _lane(board, wake=wake).needs_you.wake_requests
        assert [(item.agent, item.command) for item in requests.items] == [(BUILDER, f"board wake approve {BUILDER}")]


def test_an_opencode_request_that_approval_cannot_finish_is_left_out(board):
    _as_opencode(board, BUILDER)
    _as_opencode(board, REVIEWER)
    _wake(board, BUILDER, "opencode_session", window="replacedwindow")
    _wake(board, REVIEWER, "codex_queue")  # The method does not match the tool.
    assert _lane(board).needs_you.count == 0
    rows = read_presence(board.store._db, AllBoards(), board=BOARD, before=None, limit=50, now=100, wake=WakeRuntime(*CONNECTED))
    states = {row.name: row.wake.state for row in rows if row.name in (BUILDER, REVIEWER)}
    assert states == {BUILDER: "stale", REVIEWER: "stale"}


def test_the_list_stays_inside_the_board_and_the_callers_scope(board):
    _task(board, "passed_review", channel="#private")
    _wake(board, BUILDER, "codex_queue")
    assert _lane(board).needs_you.merges.count == 0
    private = _lane(board, scope=Boards(frozenset({"#private"})), channel="#private").needs_you
    assert private.wake_requests.count == 0 and private.merges.count == 1
    assert _lane(board, scope=Boards(frozenset()), channel=BOARD).needs_you.count == 0


def test_the_lists_are_bounded_while_the_counts_stay_exact(board):
    for number in range(12):
        _task(board, "blocked_owner", decision="Which one? " + "x" * 4_000, at=number)
        _task(board, "passed_review", at=number)
    lane = _lane(board)
    needs = lane.needs_you
    assert (needs.decisions.count, needs.merges.count, needs.count) == (12, 12, 24)
    assert len(needs.decisions.items) == len(needs.merges.items) == needs_you.ITEM_LIMIT
    assert all(len(item.question) == needs_you.QUESTION_LIMIT + 1 and item.question.endswith("…") for item in needs.decisions.items)
    assert len(_group(lane, "needs_you").preview) == 5
    assert len(lane.model_dump_json()) < 64 * 1024


def test_newer_requests_that_no_approval_can_finish_never_hide_an_older_one(board, monkeypatch):
    monkeypatch.setattr(needs_you, "WAKE_PAGE", 1)
    _wake(board, BUILDER, "codex_queue", at=50)
    _wake(board, REVIEWER, "claude_channel", at=60)  # Its channel is disconnected.
    _wake(board, COORDINATOR, "codex_queue", at=70)  # The method does not match the tool.
    _wake(board, REPLACEMENT, "codex_queue", window="replacedwindow", at=80)
    needs = _lane(board, wake=(True, lambda agent, handle, binding: False)).needs_you
    assert [item.agent for item in needs.wake_requests.items] == [BUILDER]
    assert (needs.count, needs.capped) == (1, False)


def _crowd(board, number, *, kind="claude", method="claude_channel", at=1000):
    """Newer pending bindings of `number` more members, each in its own live window."""
    with board.store._write():
        db = board.store._db
        team = db.execute("SELECT name FROM teams WHERE channel=? LIMIT 1", (BOARD,)).fetchone()[0]
        for i in range(number):
            name = f"crowd-{i:04}"
            db.execute("INSERT INTO agents(name, kind, channels) VALUES (?, ?, ?)", (name, kind, json.dumps([BOARD])))
            db.execute("INSERT INTO sessions(name, handle, secret_hash, last_seen) VALUES (?, ?, ?, 0)", (name, f"window{i:04}", f"hash{i}"))
            db.execute("INSERT INTO team_members(channel, agent, team) VALUES (?, ?, ?)", (BOARD, name, team))
            db.execute(
                "INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at) VALUES (?,?,?,'pending',?,?)",
                (name, method, str(uuid4()), f"window{i:04}", at + i),
            )


def test_a_hundred_newer_disconnected_windows_leave_the_older_request_in_reach(board):
    _crowd(board, 100)
    _wake(board, BUILDER, "codex_queue", at=50)
    needs = _lane(board, wake=(True, lambda agent, handle, binding: False)).needs_you
    assert [item.agent for item in needs.wake_requests.items] == [BUILDER]
    assert (needs.count, needs.capped) == (1, False)


def test_the_count_stays_exact_past_one_page_of_wake_requests(board):
    _crowd(board, 130)
    needs = _lane(board).needs_you
    assert (needs.wake_requests.count, needs.capped) == (130, False)
    assert len(needs.wake_requests.items) == needs_you.ITEM_LIMIT
    assert needs.wake_requests.items[0].agent == "crowd-0129"


def test_the_read_stops_at_its_limit_and_then_the_count_is_a_lower_bound(board, monkeypatch):
    monkeypatch.setattr(needs_you, "WAKE_PAGE", 1)
    monkeypatch.setattr(needs_you, "WAKE_PAGES", 1)
    _wake(board, BUILDER, "codex_queue", at=50)
    _wake(board, REPLACEMENT, "codex_queue", at=60)
    needs = _lane(board).needs_you
    assert (needs.wake_requests.count, needs.capped) == (1, True)
    assert [item.agent for item in needs.wake_requests.items] == [REPLACEMENT]
    _wake(board, REVIEWER, "claude_channel", at=70)
    needs = _lane(board, wake=(True, lambda agent, handle, binding: False)).needs_you
    assert (needs.count, needs.capped) == (0, True)


def test_nothing_waiting_is_an_empty_list_not_a_missing_one(board):
    lane = _lane(board)
    assert lane.needs_you.count == 0
    assert _group(lane, "needs_you").count == 0


def test_an_agent_question_is_not_a_decision_for_the_owner(http_board):
    task, claim = http_board.start()
    http_board.ok("POST", f"/tasks/{task}/ask", as_agent=BUILDER, body={"target": COORDINATOR, "text": "Which folder?"})
    headers = http_board.owner_headers()
    lane = http_board.ok("GET", "/api/v1/lane?board=%23ctx-fix", headers=headers)
    assert lane["needs_you"]["count"] == 0
    http_board.question(task, claim)
    lane = http_board.ok("GET", "/api/v1/lane?board=%23ctx-fix", headers=headers)
    assert [item["task"]["id"] for item in lane["needs_you"]["decisions"]["items"]] == [task]
    assert [item["question"] for item in lane["needs_you"]["decisions"]["items"]] == ["per tool or overall?"]


def test_presence_names_a_helpers_parent_and_the_wake_end(board):
    with board.store._write():
        board.store._db.execute("UPDATE agents SET joined_by=? WHERE name=?", (BUILDER, REPLACEMENT))
    _wake(board, BUILDER, "codex_queue", "approved")
    with board.store._write():
        board.store._db.execute(
            """UPDATE wake_targets SET state='verified', generation=1, generation_floor=1, expires_at=5000,
               channel=?, repo_id='0123456789abcdef0123456789abcdef' WHERE agent=?""", (BOARD, BUILDER))
    rows = {row.name: row for row in read_presence(
        board.store._db, AllBoards(), board=BOARD, before=None, limit=50, now=100, wake=WakeRuntime(*CONNECTED),
    )}
    assert rows[REPLACEMENT].helper_of == BUILDER
    assert rows[BUILDER].helper_of is None
    assert rows[BUILDER].wake.expires_at.timestamp() == 5000
    assert rows[OBSERVER].wake.expires_at is None
