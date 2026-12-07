"""Owner-page rendering and activity for terminal cancelled tasks."""

from html import escape

from agent_board import web
from conftest import BUILDER, COORDINATOR, REVIEWER
from test_web_page import CHANNEL, Tags, element, overview


def _cancelled_fixture(board, reason, *, task=None):
    task = task or board.create("Superseded work")
    store = board.store
    number = int(task[1:])
    with store._write() as now:
        store._db.execute("UPDATE tasks SET state='cancelled' WHERE id=?", (number,))
        event = store._write_event(number, "task.cancel", COORDINATOR, "cancelled", now, {"reason": reason}, set())
    return task, event


def test_cancelled_group_is_folded_beside_done_and_shows_literal_reason(board):
    reason = 'Replaced <draft> & "notes"'
    task, event = _cancelled_fixture(board, reason)
    done = board.create("Finished work")
    with board.store._write():
        board.store._db.execute("UPDATE tasks SET state='done' WHERE id=?", (int(done[1:]),))

    rendered = element(overview(board.store), "tasks")
    closed = element(rendered, "grp-cancelled")
    attrs = next(attrs for attrs in Tags(closed).named("details") if attrs["id"] == "grp-cancelled")
    assert "open" not in attrs
    assert '<span class="grp-label">Cancelled</span>' in closed
    assert rendered.index('id="grp-done"') < rendered.index('id="grp-cancelled"')
    assert f'href="/tasks/{task}"' in closed
    assert escape(reason) in closed and reason not in closed
    thread = element(web.thread(board.store, task, web.TaskLists(board.store)), "thread")
    cancel = element(thread, event.id)
    assert "cancelled" in cancel and escape(reason) in cancel and reason not in cancel


def test_cancelled_detail_reason_survives_viewing_history_before_cancel(board, monkeypatch):
    reason = "Superseded by a narrower follow-up"
    task, event = _cancelled_fixture(board, reason)
    cache = web.TaskLists(board.store)
    monkeypatch.setattr(cache, "by_channel", lambda: {CHANNEL: ()})
    rendered = web.thread(board.store, task, cache, full=True, before=event.id)
    header = element(rendered, "handoff")
    assert reason in header
    assert "Nothing left to do" in header and "review needed" not in header
    assert f'id="{event.id}"' not in element(rendered, "thread")


def test_cancelled_tasks_do_not_contribute_to_open_activity(board):
    task, _ = _cancelled_fixture(board, "Superseded")
    active = board.create("Still open")
    cache = web.TaskLists(board.store)
    assert {entry.task_id for entry in cache.feed((CHANNEL,))} == {active}
    assert task not in {entry.task_id for entry in cache.feed((CHANNEL,))}


def test_cancelled_discussion_history_stays_out_of_active_overview_and_sidebar(board):
    store = board.store
    task, claim = board.start()
    question = store.ask(BUILDER, task, f"@{REVIEWER}", "Check these fictional notes?")
    decision = board.question(task, claim)
    _cancelled_fixture(board, "Superseded", task=task)

    assert all(row.id != task for row in store.task_overview(BUILDER, channel=CHANNEL, include_done=False))
    row, = (row for row in store.task_overview(BUILDER, channel=CHANNEL, include_done=True) if row.id == task)
    assert (row.open_questions, row.open_decisions) == (0, 0)
    assert not any(item.task_id == task for _, items in store.sidebar_pending((CHANNEL,)).values() for item in items)
    assert {question.id, decision.id} <= {event.id for event in store.read_thread(BUILDER, task, snapshot=True)}


def test_owner_reasons_are_batched_once_for_the_visible_cancelled_tasks(board):
    reasons = {_cancelled_fixture(board, f"Reason {number}")[0]: f"Reason {number}" for number in range(3)}
    store = board.store
    cache = web.TaskLists(store)
    listed = cache.by_channel()
    statements = []
    store._db.set_trace_callback(statements.append)
    try:
        projected = cache.cancel_reasons(listed)
    finally:
        store._db.set_trace_callback(None)
    assert projected == reasons
    assert sum(sql.lstrip().startswith(("SELECT", "WITH")) for sql in statements) == 1
