"""Scope, ordering, and query plans for the task and activity projections."""

import json

import pytest

from agent_board.errors import NotFound
from agent_board.store_identity import ensure_channel
from agent_board.store_threads import AllBoards, Boards, handoff, thread
from agent_board.web_api import tasks


def _insert_task(db, board, brief):
    task_id = db.execute(
        "INSERT INTO threads(channel, kind) VALUES (?, 'task') RETURNING id", (board,),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO tasks(id, channel, owned_files, state) VALUES (?, ?, '[]', 'ready')",
        (task_id, board),
    )
    _insert_event(db, task_id, "task.create", {"text": brief})
    return task_id


def _insert_event(db, task_id, kind, data, cause=None):
    return db.execute(
        """INSERT INTO events(thread_id, type, created_at, data, state, cause)
           VALUES (?, ?, 100, ?, 'ready', ?) RETURNING id""",
        (task_id, kind, json.dumps(data), cause),
    ).fetchone()[0]


@pytest.fixture
def scope_fixture(board):
    with board.store._write():
        db = board.store._db
        ensure_channel(db, "#private")
        hidden = _insert_task(db, "#private", "Different board")
        oldest = _insert_task(db, "#ctx-fix", "Old task")
        visible = _insert_task(db, "#ctx-fix", "Public title\nPublic brief")
        for number in range(120):
            tid = hidden if number % 2 else visible
            _insert_event(db, tid, "post", {"text": str(number)})
        # Legacy or independently authored rows may refer to an event outside
        # the task thread. A narrow scope must still hide the foreign cursor.
        foreign_cause = db.execute("SELECT max(id) FROM events WHERE thread_id=?", (hidden,)).fetchone()[0]
        recent = _insert_event(db, visible, "post", {"text": "Recent"}, cause=foreign_cause)
    return db, Boards(frozenset({"#ctx-fix"})), visible, hidden, oldest, recent


def _traced(db, action):
    statements = []
    db.set_trace_callback(statements.append)
    try:
        result = action()
    finally:
        db.set_trace_callback(None)
    return result, [sql for sql in statements if sql.lstrip().upper().startswith(("SELECT", "WITH"))]


def _plan(db, statements):
    return [
        row[3]
        for statement in statements
        for row in db.execute("EXPLAIN QUERY PLAN " + statement)
    ]


def test_tasks_use_scoped_keysets_and_cover_task_indexes(scope_fixture):
    db, scope, visible, hidden, oldest, recent = scope_fixture
    first, sql = _traced(db, lambda: tasks.read_tasks(
        db, scope, board="#ctx-fix", limit=1, now=100,
    ))
    assert len(sql) == 1
    assert any("tasks_by_channel" in step for step in _plan(db, sql))
    assert any("events_by_thread" in step for step in _plan(db, sql))
    assert [(key, item.title, item.latest_event_id) for key, item in first] == [
        (visible, "Public title", f"e-{recent}"),
    ]
    second = tasks.read_tasks(db, scope, before=visible, limit=2, now=100)
    assert [key for key, _ in second] == [oldest]
    assert hidden not in {key for key, _ in first + second}


def test_detail_is_hidden_like_absent_and_matches_public_handoff(scope_fixture):
    db, scope, visible, hidden, _, recent = scope_fixture
    detail, sql = _traced(db, lambda: tasks.read_task_detail(db, scope, f"T{visible}", now=100))
    assert len(sql) <= 6
    assert any("INTEGER PRIMARY KEY" in step for step in _plan(db, sql))
    legacy = handoff(db, AllBoards(), f"T{visible}", now=100)
    assert detail.state == legacy.state
    assert detail.coordinator == legacy.coordinator
    assert detail.brief == "Public title\nPublic brief"
    assert detail.latest_event_id == f"e-{recent}"
    for inaccessible in (hidden, 999_999):
        with pytest.raises(NotFound):
            tasks.read_task_detail(db, scope, f"T{inaccessible}", now=100)


def test_thread_page_and_activity_have_exclusive_descending_keys(scope_fixture):
    db, scope, visible, hidden, _, recent = scope_fixture
    rows, sql = _traced(db, lambda: tasks.read_task_events(db, scope, f"T{visible}", limit=3))
    assert len(sql) <= 3
    assert any("events_by_thread" in step for step in _plan(db, sql))
    legacy = thread(db, AllBoards(), f"T{visible}", limit=3)
    assert [item.id for _, item in reversed(rows)] == [item.id for item in legacy]
    assert rows[0][0] == recent
    assert rows[0][1].cause_id is None
    activity, sql = _traced(db, lambda: tasks.read_activity(db, scope, limit=3))
    activity_sql, attachments_sql = sql
    assert any("INTEGER PRIMARY KEY" in step for step in _plan(db, [activity_sql]))
    assert f"json_each('{json.dumps([key for key, _ in activity])}')" in attachments_sql
    assert any("INDEX" in step and "event_id=?" in step for step in _plan(db, [attachments_sql]))
    assert [key for key, _ in activity] == [key for key, _ in rows]
    next_activity = tasks.read_activity(db, scope, before=activity[-1][0], limit=3)
    assert all(key < activity[-1][0] for key, _ in next_activity)
    assert all(item.task_id != f"T{hidden}" for _, item in next_activity)
    for inaccessible in (hidden, 999_999):
        with pytest.raises(NotFound):
            tasks.read_task_events(db, scope, f"T{inaccessible}", limit=3)


def test_visible_state_read_does_not_expire_claim(board):
    task_id, _ = board.start()
    db = board.store._db
    before = db.execute("SELECT max(id) FROM events").fetchone()[0]
    rows = tasks.read_tasks(db, AllBoards(), state="stale", limit=5, now=100_000)
    assert [item.id for _, item in rows] == [task_id]
    assert tasks.read_tasks(db, AllBoards(), state="building", limit=5, now=100_000) == []
    detail = tasks.read_task_detail(db, AllBoards(), task_id, now=100_000)
    assert detail.state == "stale"
    assert detail.next_to_act is None
    assert db.execute("SELECT max(id) FROM events").fetchone()[0] == before
    assert db.execute("SELECT state FROM tasks").fetchone()[0] == "building"


def _vm_steps(db, action):
    callbacks = 0

    def count():
        nonlocal callbacks
        callbacks += 1
        return 0

    db.set_progress_handler(count, 1)
    try:
        result = action()
    finally:
        db.set_progress_handler(None, 0)
    return result, callbacks


def test_scoped_activity_query_work_does_not_follow_foreign_history(scope_fixture):
    db, scope, visible, hidden, _, recent = scope_fixture

    def page():
        return tasks.read_activity(db, scope, limit=7)

    expected, before = _vm_steps(db, page)
    db.executemany(
        """INSERT INTO events(thread_id, type, created_at, data, state)
           VALUES (?, 'post', 100, '{"text":"More foreign history"}', 'ready')""",
        [(hidden,)] * 10_000,
    )
    actual, after = _vm_steps(db, page)
    assert actual == expected
    assert actual[0][0] == recent
    assert all(item.task_id == f"T{visible}" for _, item in actual)
    assert after <= before + 100


def test_event_fallback_preserves_legacy_public_type_with_empty_payload(scope_fixture):
    db, scope, visible, _, _, _ = scope_fixture
    _insert_event(db, visible, "claim.stale", {})
    _insert_event(db, visible, "claim.taken_over", {})
    newest, prior = tasks.read_task_events(db, scope, f"T{visible}", limit=2)
    assert [newest[1].type, prior[1].type] == ["takeover", "state.stale"]
    assert [newest[1].payload.model_dump(), prior[1].payload.model_dump()] == [{}, {}]


def test_activity_interleaves_visible_board_ranges(scope_fixture):
    db, _, visible, hidden, _, recent = scope_fixture
    ensure_channel(db, "#extra")
    room = db.execute(
        "SELECT id FROM threads WHERE channel=? AND kind='room' ORDER BY id LIMIT 1",
        ("#extra",),
    ).fetchone()[0]
    middle = _insert_event(db, room, "post", {"text": "Visible room"})
    newest = _insert_event(db, visible, "post", {"text": "Visible task"})
    _insert_event(db, hidden, "post", {"text": "Outside scope"})
    scope = Boards(frozenset({"#ctx-fix", "#extra"}))
    rows, sql = _traced(db, lambda: tasks.read_activity(db, scope, limit=3))
    activity_sql, attachments_sql = sql
    assert any("events_by_board" in step for step in _plan(db, [activity_sql]))
    assert f"json_each('{json.dumps([newest, recent])}')" in attachments_sql
    assert any("INDEX" in step and "event_id=?" in step for step in _plan(db, [attachments_sql]))
    assert [key for key, _ in rows] == [newest, middle, recent]
    assert rows[1][1].task_id is None
    assert rows[1][1].board == "#extra"
    rows = tasks.read_activity(db, scope, before=middle, limit=2)
    assert rows[0][0] == recent


def test_unrecognized_event_uses_closed_unknown_variant(scope_fixture):
    db, scope, visible, _, _, _ = scope_fixture
    _insert_event(db, visible, "future.operation", {"text": "private extension data"})
    [(_, event)] = tasks.read_task_events(db, scope, f"T{visible}", limit=1)
    assert event.type == "unknown"
    assert event.payload.model_dump() == {}


def test_close_without_merge_projects_a_typed_done_event(scope_fixture):
    db, scope, task, *_ = scope_fixture
    event = _insert_event(db, task, "task.done", {"merged_commit": None, "reason": "Already resolved"})
    for rows in (tasks.read_task_events(db, scope, f"T{task}", limit=1), tasks.read_activity(db, scope, limit=1)):
        [(key, item)] = rows
        assert key == event and item.type == "task.done"
        assert item.payload.model_dump() == {"merged_commit": None}


def test_explicit_task_group_is_served_on_scoped_list_and_detail(scope_fixture):
    db, scope, visible, hidden, oldest, _ = scope_fixture
    with db:
        db.execute("UPDATE tasks SET task_group='discussion' WHERE id IN (?, ?)", (visible, hidden))
    rows = tasks.read_tasks(db, scope, board="#ctx-fix", limit=5, now=100)
    assert [(key, item.task_group) for key, item in rows] == [(visible, "discussion"), (oldest, None)]
    detail = tasks.read_task_detail(db, scope, f"T{visible}", now=100)
    assert detail.task_group == "discussion"


def test_activity_enriches_task_rows_without_turning_rooms_into_tasks(scope_fixture):
    db, scope, visible, _, _, _ = scope_fixture
    with db:
        db.execute("UPDATE tasks SET task_group='discussion' WHERE id=?", (visible,))
        room = db.execute(
            "INSERT INTO threads(channel, kind, name) VALUES ('#ctx-fix', 'room', 'general') RETURNING id",
        ).fetchone()[0]
        _insert_event(db, room, "post", {"text": "Board-level conversation"})
    rows = tasks.read_activity(db, scope, board="#ctx-fix", limit=2, now=100)
    room_event, task_event = (event for _, event in rows)
    assert (room_event.task_id, room_event.task_title, room_event.task_state, room_event.task_group) == (None, None, None, None)
    assert (task_event.task_id, task_event.task_title, task_event.task_state, task_event.task_group) == (
        f"T{visible}", "Public title", "ready", "discussion",
    )


def test_lane_prioritizes_owner_decisions_and_uses_recorded_day_boundaries(scope_fixture):
    db, scope, visible, _, oldest, _ = scope_fixture
    with db:
        db.execute("UPDATE tasks SET state='blocked_owner', task_group='discussion' WHERE id=?", (visible,))
        ask = _insert_event(
            db, visible, "decision.ask",
            {"decision_id": "D-1", "question": "Which option?", "recommendation": "A", "options": ["A", "B"]},
        )
        db.execute(
            "INSERT INTO decisions(task_id,question,recommendation,options,ask_event_id) VALUES (?, ?, ?, ?, ?)",
            (visible, "Which option?", "A", '["A","B"]', ask),
        )
        db.execute("UPDATE tasks SET state='done', merged_commit='abcd123' WHERE id=?", (oldest,))
        _insert_event(db, oldest, "task.done", {"merged_commit": "abcd123"})
        closed = _insert_task(db, "#ctx-fix", "Closed without merge")
        db.execute("UPDATE tasks SET state='done' WHERE id=?", (closed,))
        _insert_event(db, closed, "task.done", {"merged_commit": None})
    inside = {group.key: group for group in tasks.read_lane(db, scope, "#ctx-fix", 100, 100, 200).groups}
    outside = {group.key: group for group in tasks.read_lane(db, scope, "#ctx-fix", 100, 0, 100).groups}
    assert [item.id for item in inside["needs_you"].preview] == [f"T{visible}"]
    assert inside["discussions"].count == 0
    assert [item.merged_commit for item in inside["merged_today"].preview] == ["abcd123"]
    assert outside["merged_today"].count == 0
