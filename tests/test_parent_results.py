"""A parent ends its own copy of a helper's answer or verdict; the helper's open work stays."""

from pathlib import Path
import re
import sqlite3

import pytest

from _sqlite_procs import spawn_worker
from _wake_recovery import WAKE_RECOVERY_POLICY, RecoveryBoard
from agent_board import store_actions, store_review
from agent_board.clock import FakeClock
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import CHANNEL
from test_wake_parent_duties import _binding, _duties, _number, _parent_helper

_SHA = "c" * 40
_OPEN_STATES = ("ready", "building", "blocked_owner", "in_review", "fixing", "stale", "passed_review")


def _answer(board, helper, task=None):
    ask = board.store.ask(helper.name, task or board.create(), BUILDER, "Which one?")
    return board.store.answer(BUILDER, ask.data["question_id"], "The first.")


def _verdict(board, helper):
    store = board.store
    task = store.create_task(COORDINATOR, CHANNEL, "Helper build", builder=helper.name, reviewer=REVIEWER).task_id
    claim = store.claim(helper.name, task, worktree=board.worktree)
    request = store.review_request(helper.name, task, claim.id, _SHA)
    return store.verdict(REVIEWER, task, _SHA, "findings", "Fix this.", cause=request.id)


def _state(board, task, state):
    with board.store._write():
        board.store._db.execute("UPDATE tasks SET state=? WHERE id=?", (state, int(task[1:])))


def _row(board, agent, event):
    return board.store._db.execute(
        "SELECT handover,acked_at FROM inbox WHERE agent=? AND event_id=?", (agent, _number(event)),
    ).fetchone()


_RESULTS = pytest.mark.parametrize("result", [_answer, _verdict], ids=["answer", "verdict"])


@_RESULTS
@pytest.mark.parametrize("bound_first", [True, False], ids=["bound-before", "bound-after"])
@pytest.mark.parametrize("ended", [False, True], ids=["live-helper", "ended-helper"])
def test_parent_ack_ends_only_the_parents_copy(board, result, bound_first, ended):
    store = board.store
    parent = store.join("result-parent", "codex", channels=[CHANNEL], team="claude")
    helper = store.join("result-helper", "codex", parent=parent)
    if bound_first:
        _binding(board, parent)
    event = result(board, helper)
    if ended:
        with store._write():
            store._db.execute("UPDATE sessions SET ended_at=100,end_reason='replaced' WHERE name=?", (helper.name,))
    if not bound_first:
        _binding(board, parent)
    assert _duties(board, parent.name) == [_number(event)]
    helper_before = tuple(_row(board, helper.name, event))

    assert store.ack_counts(parent.name, [event.id]) == (1, 0)
    assert _duties(board, parent.name) == []
    assert tuple(_row(board, helper.name, event)) == helper_before and helper_before[1] is None
    assert _number(event) in _duties(board, helper.name)
    assert store.ack_counts(parent.name, [event.id]) == (0, 0)
    assert store.ack_counts(helper.name, [event.id]) == (1, 0)


def test_a_receipt_never_lists_the_parent_as_a_recipient(board):
    store = board.store
    parent = store.join("result-parent", "codex", channels=[CHANNEL], team="claude")
    helper = store.join("result-helper", "codex", parent=parent)
    event = _answer(board, helper)
    _binding(board, parent)
    store.ack(parent.name, [event.id])
    assert _row(board, parent.name, event)["handover"] == 1
    assert parent.name not in store.read_thread(BUILDER, event.task_id)[-1].recipients


@pytest.mark.parametrize("state", _OPEN_STATES)
def test_an_answer_stays_while_the_task_is_open(board, state):
    parent, helper = _parent_helper(board)
    event = _answer(board, helper)
    _state(board, event.task_id, state)
    assert _duties(board, parent.name) == [_number(event)]


@pytest.mark.parametrize("state", ["done", "cancelled"])
def test_an_answer_leaves_the_parent_when_the_task_closes(board, state):
    parent, helper = _parent_helper(board)
    event, kept = _answer(board, helper), _answer(board, helper)
    _state(board, event.task_id, state)
    assert _duties(board, parent.name) == [_number(kept)]
    assert store_actions.wake_duty_count(board.store._db, parent.name, CHANNEL, after=0, through=_number(kept)) == 1
    assert store_actions.wake_parent_duties(board.store._db, parent.name, CHANNEL, [_number(event)]) == {}
    assert _row(board, helper.name, event)["acked_at"] is None


def _question(board, helper, parent):
    return board.store.ask(BUILDER, board.create(), helper.name, "Can you check?")


def _assignment(board, helper, parent):
    reviewer = board.store.join("other-reviewer", "opencode", channels=[CHANNEL], team="claude", opencode_chat="ses_firstchat00000Aab12")
    return board.store.create_task(COORDINATOR, CHANNEL, "Helper build", builder=helper.name, reviewer=reviewer.name)


def _review(board, helper, parent):
    task, claim = board.start()
    store_review.set_pool(board.store, COORDINATOR, task, [helper.name])
    return board.store.review_request(BUILDER, task, claim.id, _SHA)


def _moved_review(board, helper, parent):
    task, claim = board.start()
    board.store.review_request(BUILDER, task, claim.id, _SHA)
    return store_review.set_pool(board.store, COORDINATOR, task, [helper.name])


def _decision(board, helper, parent):
    store = board.store
    task = _assignment(board, helper, parent)
    store.claim(helper.name, task.task_id, worktree=board.worktree)
    ask = store.decision_ask(COORDINATOR, task.task_id, "Which?", "A", ["A", "B"], cause=task.id)
    return store.decision_answer(COORDINATOR, ask.data["decision_id"], "A")


@pytest.mark.parametrize("request_for", [_question, _assignment, _review, _moved_review, _decision],
                         ids=["question", "assignment", "review", "moved-review", "owner-answer"])
def test_a_helpers_open_request_survives_every_parent_ack(board, request_for):
    store = board.store
    parent, helper = _parent_helper(board)
    event = request_for(board, helper, parent)
    assert _number(event) in _duties(board, parent.name)
    store.ack(parent.name, [event.id])
    store.ack_all(parent.name)
    assert _number(event) in _duties(board, parent.name)
    report = store.ack_report(parent.name, [event.id])
    assert report.helper_open == {event.id: [helper.name]}


def test_an_ack_before_the_binding_changes_nothing_and_after_it_works(board):
    store = board.store
    parent = store.join("result-parent", "codex", channels=[CHANNEL], team="claude")
    helper = store.join("result-helper", "codex", parent=parent)
    event = _answer(board, helper)
    assert store.ack_counts(parent.name, [event.id]) == (0, 1)
    assert _row(board, parent.name, event) is None
    _binding(board, parent)
    assert _duties(board, parent.name) == [_number(event)]
    assert store.ack_counts(parent.name, [event.id]) == (1, 0)
    assert _duties(board, parent.name) == []


def test_an_unverified_binding_gives_no_right_to_a_receipt(board):
    store = board.store
    parent, helper = _parent_helper(board, state="pending")
    event = _answer(board, helper)
    with store._write():
        store._db.execute("DELETE FROM parent_copies WHERE parent=?", (parent.name,))
        store._db.execute("DELETE FROM inbox WHERE agent=?", (parent.name,))
    assert store.ack_counts(parent.name, [event.id]) == (0, 1)
    assert _row(board, parent.name, event) is None


def test_a_new_parent_keeps_its_own_copy(board):
    store = board.store
    first, helper = _parent_helper(board)
    second = store.join("second-parent", "codex", channels=[CHANNEL], team="claude")
    event = _answer(board, helper)
    store.ack(first.name, [event.id])
    with store._write():
        store._db.execute("UPDATE agents SET joined_by=? WHERE name=?", (second.name, helper.name))
        store._db.execute("UPDATE wake_targets SET thread_uuid='first-thread' WHERE agent=?", (first.name,))
    _binding(board, second)
    assert _duties(board, second.name) == [_number(event)]
    assert store.ack_counts(second.name, [event.id]) == (1, 0)
    assert _duties(board, second.name) == [] == _duties(board, first.name)


def test_a_middle_parent_cannot_end_the_top_parents_copy(board):
    store = board.store
    parent = store.join("top-parent", "codex", channels=[CHANNEL])
    middle = store.join("middle-parent", "codex", parent=parent)
    leaf = store.join("leaf-helper", "codex", parent=middle)
    _binding(board, parent)
    event = _answer(board, leaf)
    assert store.ack_counts(middle.name, [event.id]) == (0, 1)
    assert _duties(board, parent.name) == [_number(event)]


def test_a_strangers_ack_writes_nothing(board):
    store = board.store
    parent, helper = _parent_helper(board)
    event = _answer(board, helper)
    stranger = store.join("stranger-lead", "codex", channels=[CHANNEL])
    assert store.ack_counts(stranger.name, [event.id]) == (0, 1)
    assert _row(board, stranger.name, event) is None
    assert _duties(board, parent.name) == [_number(event)]


def test_an_inherited_verdict_can_be_acknowledged_by_the_new_builder(board):
    """The successor's page lists a verdict it was never sent, with `board ack` as its step."""
    store = board.store
    helper = store.join("old-builder", "codex", channels=[CHANNEL], team="claude")
    successor = store.join("new-builder", "codex", channels=[CHANNEL], team="claude")
    verdict = _verdict(board, helper)
    with store._write():
        store._db.execute("UPDATE tasks SET builder=? WHERE id=?", (successor.name, int(verdict.task_id[1:])))
    assert _number(verdict) in _duties(board, successor.name)
    assert store.ack_counts(successor.name, [verdict.id]) == (1, 0)
    assert _number(verdict) not in _duties(board, successor.name)


def test_a_mixed_batch_reports_each_kind_once(board):
    store = board.store
    parent, helper = _parent_helper(board)
    with store._write():
        store._db.execute("UPDATE wake_targets SET state='off' WHERE agent=?", (parent.name,))
    late = _answer(board, helper)
    with store._write():
        store._db.execute("UPDATE wake_targets SET state='verified' WHERE agent=?", (parent.name,))
    copied, request = _answer(board, helper), _question(board, helper, parent)
    foreign = _answer(board, store.join("other-asker", "codex", channels=[CHANNEL]))
    ids = [late.id, copied.id, copied.id, request.id, foreign.id]
    report = store.ack_report(parent.name, ids)
    assert (report.acked, report.absent) == (3, 1)
    assert report.helper_open == {request.id: [helper.name]}
    assert _duties(board, parent.name) == [_number(request)]
    again = store.ack_report(parent.name, ids)
    assert (again.acked, again.absent, again.helper_open) == (0, 1, {request.id: [helper.name]})


@pytest.mark.parametrize(("filters", "left"), [
    ({}, []),
    ({"event_types": ["question.answer"]}, ["verdict"]),
    ({"event_types": ["verdict"]}, ["first", "second"]),
    ({"task_id": "first"}, ["second", "verdict"]),
    ({"event_types": []}, ["first", "second", "verdict"]),
])
def test_ack_all_ends_uncopied_results_within_its_filters(board, filters, left):
    store = board.store
    parent = store.join("result-parent", "codex", channels=[CHANNEL], team="claude")
    helper = store.join("result-helper", "codex", parent=parent)
    events = {"first": _answer(board, helper), "second": _answer(board, helper), "verdict": _verdict(board, helper)}
    _binding(board, parent)
    assert _duties(board, parent.name) == sorted(map(_number, events.values()))
    if "task_id" in filters:
        filters = {"task_id": events[filters["task_id"]].task_id}
    expected = [_number(events[name]) for name in left]
    assert store.ack_all(parent.name, **filters) == len(events) - len(left)
    assert _duties(board, parent.name) == sorted(expected)
    # A filtered-out result must not become new unread mail.
    assert all(_row(board, parent.name, events[name]) is None for name in left)


def _filtered_ack(board, name, unrelated, result, filters):
    """Return a filtered ack's count, its SQLite work in steps, and the plan of each receipt insert."""
    store = board.store
    parent = store.join(f"{name}-parent", "codex", channels=[CHANNEL], team="claude")
    helper = store.join(f"{name}-helper", "codex", parent=parent)
    busy = board.create()
    others = [_answer(board, helper, busy) for _ in range(unrelated)]
    others += [_question(board, helper, parent) for _ in range(5)]
    event = result(board, helper)
    with store._write():
        store._db.execute("UPDATE wake_targets SET thread_uuid=agent")
    _binding(board, parent)
    before = _duties(board, parent.name)
    steps, statements = [], []
    store._db.set_progress_handler(lambda: steps.append(1) and 0, 50)
    store._db.set_trace_callback(statements.append)
    try:
        count = store.ack_all(parent.name, task_id=event.task_id, **filters)
    finally:
        store._db.set_trace_callback(None)
        store._db.set_progress_handler(None, 0)
    assert _duties(board, parent.name) == [number for number in before if number != _number(event)]
    assert store._db.execute("SELECT count(*) FROM inbox WHERE agent=?", (parent.name,)).fetchone()[0] == 1
    plans = ["\n".join(row["detail"] for row in store._db.execute("EXPLAIN QUERY PLAN " + sql))
             for sql in statements if "INSERT INTO inbox" in sql]
    assert others
    with store._write():  # Free the shared test checkout for the next call.
        store._db.execute("UPDATE claims SET worktree=? WHERE agent=?", (f"/released/{name}", helper.name))
    return count, len(steps), plans


@pytest.mark.parametrize(("result", "kind", "seek"), [
    (_answer, "question.answer", "events_by_thread (thread_id=?"),
    (_verdict, "verdict", "tasks_by_channel_state (channel=? AND state=? AND id=?"),
], ids=["answer", "verdict"])
@pytest.mark.parametrize("typed", [False, True], ids=["task", "task-and-type"])
def test_a_filtered_ack_does_no_work_for_unrelated_open_duties(board, result, kind, seek, typed):
    filters = {"event_types": [kind]} if typed else {}
    few, few_steps, _ = _filtered_ack(board, "few", 5, result, filters)
    many, many_steps, plans = _filtered_ack(board, "many", 200, result, filters)
    assert few == many == 1
    assert many_steps <= few_steps * 1.5
    plan, = set(plans)  # The trace repeats the statement for each trigger it fires.
    assert seek in plan
    # Every table is sought by key. Read whole: the one-row channel list, the parent chain and "c", the matches found.
    scanned = {line.split()[1] for line in plan.splitlines() if line.startswith("SCAN ")}
    assert scanned <= {"json_each", "visible", "lineage", "child", "c"}


def _statements(board, call):
    ran = []
    board.store._db.set_trace_callback(ran.append)
    try:
        call()
    finally:
        board.store._db.set_trace_callback(None)
    end = next(n for n, sql in enumerate(ran) if sql.startswith("UPDATE inbox SET acked_at"))
    return [sql for sql in ran[:end] if re.search("wake_targets|inbox|verdicts|FROM events", sql)]


def test_an_ordinary_ack_costs_an_unbound_agent_one_extra_lookup(board):
    """The binding is looked up once. Nothing else is read for an agent with no helpers' work to end."""
    store = board.store
    events = [store.post(COORDINATOR, board.create(), f"@{BUILDER} item {n}") for n in range(3)]
    single = _statements(board, lambda: store.ack(BUILDER, [event.id for event in events[:2]]))
    assert [sql.split(" WHERE")[0] for sql in single] == ["SELECT channel FROM wake_targets", "SELECT count(*) FROM inbox"]
    everything = _statements(board, lambda: store.ack_all(BUILDER))
    assert [sql.split(" WHERE")[0] for sql in everything] == [
        "SELECT channel FROM wake_targets", "SELECT max(event_id) FROM inbox"]
    store.post(COORDINATOR, events[0].task_id, f"@{BUILDER} again")
    posts = _statements(board, lambda: store.ack_all(BUILDER, event_types=["post"]))
    assert [sql.split(" WHERE")[0] for sql in posts] == ["SELECT max(event_id) FROM inbox"]


def test_an_ack_of_other_types_adds_no_receipt(board):
    parent, helper = _parent_helper(board)
    event = _question(board, helper, parent)
    statements = []
    board.store._db.set_trace_callback(statements.append)
    assert board.store.ack_all(parent.name, event_types=["question.ask"]) in (0, 1)
    board.store._db.set_trace_callback(None)
    assert not [sql for sql in statements if "INSERT INTO inbox" in sql]
    assert _number(event) in _duties(board, parent.name)


def test_counts_drop_and_no_wake_follows_a_cleared_result(tmp_path):
    board = RecoveryBoard(tmp_path / "board.sqlite", "codex_queue")
    store, parent = board.store, board.window
    helper = store.join("wake-helper", "codex", parent=parent)
    task = store.create_task(board.sender, "general", "Fixture", team="codex").task_id
    first, second = (store.ask(helper.name, task, board.sender, f"Question {n}?") for n in range(2))
    answers = [store.answer(board.sender, ask.data["question_id"], "Yes.") for ask in (first, second)]
    through = _number(answers[-1])

    def count():
        return store_actions.wake_duty_count(store._db, parent.name, "general", after=0, through=through)

    assert count() == 2
    store.ack(parent.name, [answers[0].id])
    assert count() == 1
    assert store_actions.wake_duty_latest(store._db, parent.name, "general", after=0) == through
    store.ack(parent.name, [answers[1].id])
    assert count() == 0 and store_actions.wake_duty_latest(store._db, parent.name, "general", after=0) is None
    board.tick(60)
    for delay in WAKE_RECOVERY_POLICY.codex_retry_delays:
        board.tick(delay + 60)
    assert board.notices == []


@pytest.mark.parametrize("method", ["codex_queue", "claude_channel"])
@pytest.mark.parametrize("close", [False, True], ids=["ack", "task-closed"])
def test_a_reminder_for_a_cleared_result_is_never_sent(tmp_path, method, close):
    board = RecoveryBoard(tmp_path / "board.sqlite", method)
    store, parent = board.store, board.window
    helper = store.join("wake-helper", "codex", parent=parent)
    task = store.create_task(board.sender, "general", "Fixture", team="codex").task_id
    ask = store.ask(helper.name, task, board.sender, "Question?")
    answer = store.answer(board.sender, ask.data["question_id"], "Yes.")
    board.tick(60)
    assert [notice[2] for notice in board.notices] == [1]
    if close:
        store.task_cancel(board.sender, task, "Superseded.")
    else:
        store.ack(parent.name, [answer.id])
    for delay in (*WAKE_RECOVERY_POLICY.retry_delays, *WAKE_RECOVERY_POLICY.codex_retry_delays):
        board.tick(delay + 60)
    assert len(board.notices) == 1
    assert store._db.execute("SELECT count(*) FROM wake_reminders WHERE state IN ('queued','sent')").fetchone()[0] == 0


def _ack_worker(pipe, path, actor, ids):
    store = Store(Path(path), clock=FakeClock(100))
    try:
        pipe.send("ready")
        pipe.recv()
        pipe.send(store.ack_counts(actor, ids))
    finally:
        store.close()


def _read_worker(pipe, path, actor, through):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    store_actions.install(db)
    try:
        pipe.send("ready")
        pipe.recv()
        seen = [store_actions.wake_duty_count(db, actor, CHANNEL, after=0, through=through)]
        while seen[-1] and len(seen) < 5000:
            seen.append(store_actions.wake_duty_count(db, actor, CHANNEL, after=0, through=through))
        pipe.send(seen)
    finally:
        db.close()


def test_parallel_acks_have_one_winner_while_the_wake_page_is_read(board):
    store = board.store
    parent = store.join("result-parent", "codex", channels=[CHANNEL], team="claude")
    helper = store.join("result-helper", "codex", parent=parent)
    events = [_answer(board, helper) for _ in range(8)]
    _binding(board, parent)
    path = store._db.execute("PRAGMA database_list").fetchone()["file"]
    ids, through = [event.id for event in events], _number(events[-1])
    with (spawn_worker(_ack_worker, path, parent.name, ids) as one, spawn_worker(_ack_worker, path, parent.name, ids) as two,
          spawn_worker(_ack_worker, path, parent.name, ids[::-1]) as three,
          spawn_worker(_read_worker, path, parent.name, through) as reader):
        workers = (reader, one, two, three)
        assert [worker.receive() for worker in workers] == ["ready"] * 4
        for worker in workers:
            worker.connection.send("go")
        seen, *acks = [worker.receive() for worker in workers]
        for worker in workers:
            worker.wait()
    assert sorted(acks) == [(0, 0), (0, 0), (8, 0)]
    # One transaction: a reader sees all of the batch or none of it.
    assert seen[-1] == 0 and set(seen) <= {8, 0}
    rows = store._db.execute("SELECT count(*),count(acked_at) FROM inbox WHERE agent=?", (parent.name,)).fetchone()
    assert tuple(rows) == (8, 8)
