"""Scope, ordering, and query plans for the task and activity projections."""

from contextlib import closing
import json
from urllib.parse import urlencode

import pytest

from agent_board.errors import NotFound
from agent_board.store import Store
from agent_board.store_identity import ensure_channel
from agent_board.store_threads import AllBoards, Boards, handoff, thread
from agent_board.web_api import task_catalog, tasks
from helpers_server import CHANNEL, http_board  # noqa: F401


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
    activity, sql = _traced(db, lambda: tasks.read_activity(db, scope, limit=3, now=100))
    activity_sql, attachments_sql = sql
    assert any("INTEGER PRIMARY KEY" in step for step in _plan(db, [activity_sql]))
    assert f"json_each('{json.dumps([key for key, _ in activity])}')" in attachments_sql
    assert any("INDEX" in step and "event_id=?" in step for step in _plan(db, [attachments_sql]))
    assert [key for key, _ in activity] == [key for key, _ in rows]
    next_activity = tasks.read_activity(db, scope, before=activity[-1][0], limit=3, now=100)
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
        return tasks.read_activity(db, scope, limit=7, now=100)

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
    assert [newest[1].payload.model_dump(), prior[1].payload.model_dump()] == [{}, {"agent": None, "replacement_agent": None}]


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
    rows, sql = _traced(db, lambda: tasks.read_activity(db, scope, limit=3, now=100))
    activity_sql, attachments_sql = sql
    assert any("events_by_board" in step for step in _plan(db, [activity_sql]))
    assert f"json_each('{json.dumps([newest, recent])}')" in attachments_sql
    assert any("INDEX" in step and "event_id=?" in step for step in _plan(db, [attachments_sql]))
    assert [key for key, _ in rows] == [newest, middle, recent]
    assert rows[1][1].task_id is None
    assert rows[1][1].board == "#extra"
    rows = tasks.read_activity(db, scope, before=middle, limit=2, now=100)
    assert rows[0][0] == recent


_SLOT_KINDS = ("slot.take", "slot.release", "slot.expire")


@pytest.mark.parametrize("scope, channel", [
    (AllBoards(), None), (AllBoards(), "#ctx-fix"), (Boards(frozenset({"#ctx-fix"})), None),
    (Boards(frozenset({"#ctx-fix", "#extra"})), None),
], ids=["all", "one-board", "one-visible", "two-visible"])
def test_activity_leaves_out_test_slots_and_fills_its_page(scope_fixture, scope, channel):
    db, _, visible, _, _, _ = scope_fixture
    ensure_channel(db, "#extra")
    room = db.execute("SELECT id FROM threads WHERE channel='#ctx-fix' AND kind='room' ORDER BY id LIMIT 1").fetchone()[0]
    first = _insert_event(db, visible, "post", {"text": "First"})
    for kind in _SLOT_KINDS * 4:
        _insert_event(db, room, kind, {"slot": "suite", "ticket": 1, "holder": "someone"})
    future = _insert_event(db, room, "future.kind", {})
    last = _insert_event(db, visible, "post", {"text": "Last"})
    rows = tasks.read_activity(db, scope, board=channel, limit=3, now=100)
    assert [key for key, _ in rows] == [last, future, first]
    assert rows[1][1].type == "unknown"
    older = tasks.read_activity(db, scope, board=channel, before=future, limit=1, now=100)
    assert [key for key, _ in older] == [first]


def test_activity_passes_a_long_run_of_test_slots_quickly(scope_fixture):
    db, _, visible, _, _, _ = scope_fixture
    room = db.execute("SELECT id FROM threads WHERE channel='#ctx-fix' AND kind='room' ORDER BY id LIMIT 1").fetchone()[0]
    db.executemany(
        "INSERT INTO events(thread_id, type, created_at, data, state) VALUES (?, 'slot.take', 100, '{}', '')", [(room,)] * 10_000,
    )
    scope = Boards(frozenset({"#ctx-fix"}))
    rows, sql = _traced(db, lambda: tasks.read_activity(db, scope, limit=3, now=100))
    assert len(rows) == 3 and rows[0][1].task_id == f"T{visible}"
    assert not any(step.startswith("SCAN events") or (step.startswith("SCAN event_boards") and "USING" not in step) for step in _plan(db, sql))
    _, steps = _vm_steps(db, lambda: tasks.read_activity(db, scope, limit=3, now=100))
    assert steps < 250_000


@pytest.mark.parametrize(("stored", "public", "data", "payload"), [
    ("pickup.nudge", "pickup.nudge", {"target": "builder-a", "request": "e-1", "stage": 1}, {"target": "builder-a"}),
    ("pickup.nudge", "pickup.nudge", {"target": None, "stage": 2}, {"target": None}),
    ("claim.stale", "state.stale", {"agent": "builder-a", "worktree": "/private/wt", "claim_id": "c-1"},
     {"agent": "builder-a", "replacement_agent": None}),
    ("claim.lost", "claim.lost", {"claim_id": "c-1", "replacement_agent": "builder-b", "replacement_worktree": "/private/wt"},
     {"agent": None, "replacement_agent": "builder-b"}),
    ("task.move", "task.move", {"builder": "builder-b", "old_builder": "builder-a", "head": "abc"}, {"builder": "builder-b"}),
    ("doc.review.request", "doc.review.request", {"version": 1, "reviewer": "builder-b"}, {"reviewer": "builder-b"}),
])
def test_system_event_names_only_the_agent_it_is_about(scope_fixture, stored, public, data, payload):
    db, scope, task, *_ = scope_fixture
    _insert_event(db, task, stored, data)
    [(_, event)] = tasks.read_activity(db, scope, limit=1, now=100)
    assert event.type == public and event.payload.model_dump() == payload


def test_system_event_without_a_name_still_shows(scope_fixture):
    db, scope, task, *_ = scope_fixture
    _insert_event(db, task, "claim.stale", {})
    [(_, event)] = tasks.read_activity(db, scope, limit=1, now=100)
    assert event.type == "state.stale" and event.payload.agent is None


def test_unrecognized_event_uses_closed_unknown_variant(scope_fixture):
    db, scope, visible, _, _, _ = scope_fixture
    _insert_event(db, visible, "future.operation", {"text": "private extension data"})
    [(_, event)] = tasks.read_task_events(db, scope, f"T{visible}", limit=1)
    assert event.type == "unknown"
    assert event.payload.model_dump() == {}


def test_close_without_merge_projects_a_typed_done_event(scope_fixture):
    db, scope, task, *_ = scope_fixture
    event = _insert_event(db, task, "task.done", {"merged_commit": None, "reason": "Already resolved"})
    for rows in (tasks.read_task_events(db, scope, f"T{task}", limit=1), tasks.read_activity(db, scope, limit=1, now=100)):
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
    assert room_event.owner_next is None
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
    inside = {group.key: group for group in task_catalog.read_lane(db, scope, "#ctx-fix", 100, 100, 200).groups}
    outside = {group.key: group for group in task_catalog.read_lane(db, scope, "#ctx-fix", 100, 0, 100).groups}
    assert [item.id for item in inside["needs_you"].preview] == [f"T{visible}"]
    assert inside["discussions"].count == 0
    assert [item.merged_commit for item in inside["merged_today"].preview] == ["abcd123"]
    assert outside["merged_today"].count == 0


def test_catalog_search_groups_and_sorts_use_the_approved_fields(board):
    db = board.store._db
    channel = "catalog"
    with board.store._write():
        ensure_channel(db, channel)
        db.executemany(
            "INSERT INTO agents(name,kind,channels) VALUES (?,'codex','[]')",
            [("bead",), ("cafe",), ("deed",)],
        )

        def row(title, state, created, updated, *, group=None, reviewed=None, merged=None):
            task_id = _insert_task(db, channel, title)
            db.execute(
                "UPDATE tasks SET state=?, task_group=?, review_commit=?, merged_commit=? WHERE id=?",
                (state, group, reviewed, merged, task_id),
            )
            db.execute("UPDATE events SET created_at=? WHERE thread_id=?", (created, task_id))
            event = _insert_event(db, task_id, "post", {"text": "An update"})
            db.execute("UPDATE events SET created_at=? WHERE id=?", (updated, event))
            return task_id

        ready = row("# Café    queue", "ready", 9, 12)
        discussion = row("Design discussion", "ready", 7, 29, group="discussion")
        closed_discussion = row("Past discussion", "done", 5, 20, group="discussion", merged="123456789abcd")
        moving = row("Review work", "building", 3, 25, reviewed="0123456789abc")
        decision = row("Owner decision", "blocked_owner", 2, 14)
        stuck = row("Expired claim", "stale", 1, 10)
        cancelled = row("Cancelled task", "cancelled", 4, 15)
        agent_question = row("Agent question", "blocked_owner", 6, 17)
        db.execute("UPDATE tasks SET builder='cafe', reviewer='deed' WHERE id=?", (moving,))
        db.execute("UPDATE events SET author='bead' WHERE thread_id=? AND type='task.create'", (decision,))
        ask = _insert_event(
            db, decision, "decision.ask",
            {"decision_id": "D-1", "question": "Which?", "recommendation": "A", "options": ["A", "B"]},
        )
        db.execute(
            "INSERT INTO decisions(task_id,question,recommendation,options,ask_event_id) VALUES (?,'Which?','A','[]',?)",
            (decision, ask),
        )

    scope = Boards(frozenset({channel}))

    def page(q=None, group=None, sort=None):
        query = task_catalog.TaskQuery(board=channel, q=q, group=group, sort=sort)
        rows, counts = task_catalog._read_catalog(db, scope, query, now=100, normalized=task_catalog._normal_search(q or ""), before=None)
        return [item for _, item in rows], counts

    searches = [
        (f"T{ready}", [ready]), (f"T{ready}0", []), ("CAFÉ QUEUE", [ready]),
        ("bead", [decision]), ("cafe", [moving]), ("deed", [moving]),
        ("012345", []), ("0123456", [moving]), ("123456", []), ("1234567", [closed_discussion]),
    ]
    groups = [
        ("needs_you", [decision]), ("ready", [ready]), ("in_motion", [agent_question, moving]),
        ("stuck", [stuck]), ("discussions", [closed_discussion, discussion]),
        ("done", [closed_discussion]), ("cancelled", [cancelled]),
    ]
    orders = [
        ("created", [ready, discussion, agent_question, closed_discussion, cancelled, moving, decision, stuck]),
        ("updated", [decision, discussion, moving, closed_discussion, agent_question, cancelled, ready, stuck]),
        ("id", [agent_question, cancelled, stuck, decision, moving, closed_discussion, discussion, ready]),
    ]
    for query, expected in searches:
        rows, counts = page(q=query)
        assert [item.id for item in rows] == [f"T{key}" for key in expected], query
        assert counts["all"] == len(expected), query
    for group, expected in groups:
        rows, counts = page(group=group)
        assert [item.id for item in rows] == [f"T{key}" for key in expected], group
        assert counts[group] == len(expected) and counts["all"] == 8, group
    for sort, expected in orders:
        rows, _ = page(sort=sort)
        assert [item.id for item in rows] == [f"T{key}" for key in expected], sort
    rows, _ = page(sort="id")
    assert {item.id for item in rows if item.owner_next} == {f"T{decision}"}
    assert not tasks.read_task_detail(db, scope, f"T{agent_question}", now=100).owner_next
    assert tasks.read_task_detail(db, scope, f"T{decision}", now=100).owner_next
    events = tasks.read_activity(db, scope, board=channel, limit=50, now=100)
    assert {item.task_id for _, item in events if item.owner_next} == {f"T{decision}"}


def test_lane_caps_titles_and_requires_activity_clock(scope_fixture):
    db, scope, visible, _, _, _ = scope_fixture
    with db:
        db.execute(
            "UPDATE events SET data=? WHERE thread_id=? AND type='task.create'",
            (json.dumps({"text": "x" * 2_000}), visible),
        )
    lane = task_catalog.read_lane(db, scope, "#ctx-fix", 100, 0, 200)
    ready = next(group for group in lane.groups if group.key == "ready")
    assert ready.preview[0].title == "x" * 240
    with pytest.raises(TypeError, match="now"):
        tasks.read_activity(db, scope, limit=2)


@pytest.fixture
def task_scopes(http_board):
    rows = [
        ("build", "building", None, "Pilot in progress"),
        ("open_a", "ready", "discussion", "Pilot design discussion"),
        ("open_b", "stale", "discussion", "Pilot follow-up discussion"),
        ("parked", "backlog", "discussion", "Pilot parked discussion"),
        ("done", "done", "discussion", "Pilot closed discussion"),
        ("cancelled", "cancelled", None, "Pilot cancelled"),
        ("other", "ready", None, "Unrelated draft"),
    ]
    with closing(Store(http_board.database, clock=http_board.clock)) as store, store._write():
        ids = {}
        for key, state, group, title in rows:
            task_id = _insert_task(store._db, CHANNEL, title)
            store._db.execute("UPDATE tasks SET state=?, task_group=? WHERE id=?", (state, group, task_id))
            ids[key] = f"T{task_id}"
    return http_board, http_board.owner_headers(), ids


def _scope_page(case, **params):
    http_board, headers, _ = case
    query = urlencode({"board": CHANNEL, **params})
    return http_board.ok("GET", f"/api/v1/tasks?{query}", headers=headers)


@pytest.mark.parametrize(("group", "expected"), [
    ("open", ("open_b", "open_a", "build")),
    ("closed", ("cancelled", "done")),
    ("open_discussions", ("open_b", "open_a")),
])
def test_task_scopes_filter_search_before_using_a_cursor(task_scopes, group, expected):
    _, _, ids = task_scopes
    first = _scope_page(task_scopes, group=group, q="pilot", sort="id", limit=1)
    assert [row["id"] for row in first["items"]] == [ids[expected[0]]]
    assert first["next_cursor"] is not None
    counts = first["group_counts"]
    assert {name: counts[name] for name in ("all", "open", "backlog", "closed", "open_discussions")} == {
        "all": 6, "open": 3, "backlog": 1, "closed": 2, "open_discussions": 2,
    }
    second = _scope_page(task_scopes, group=group, q="pilot", sort="id", limit=5, before=first["next_cursor"])
    assert [row["id"] for row in second["items"]] == [ids[key] for key in expected[1:]]
    assert second["next_cursor"] is None


def test_new_scope_groups_preserve_existing_reads(task_scopes):
    _, _, ids = task_scopes
    cases = [
        ({}, ("other", "cancelled", "done", "parked", "open_b", "open_a", "build")),
        ({"state": "done"}, ("done",)),
        ({"group": "discussions", "sort": "id"}, ("done", "open_b", "open_a")),
    ]
    for query, expected in cases:
        page = _scope_page(task_scopes, **query)
        assert [row["id"] for row in page["items"]] == [ids[key] for key in expected]
