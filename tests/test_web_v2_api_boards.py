"""Snapshot projection, keyset, and query budget tests for board resources."""

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from agent_board.store import Store
from agent_board.store_presence import PresenceActivity
from agent_board.store_threads import AllBoards, Boards
from agent_board.web_api.boards import (
    _overview,
    list_boards,
    list_pending,
    list_presence,
    read_boards,
    read_counts,
    read_pending,
    read_presence,
    _watermarks,
)
from agent_board.web_api.context import ApiContext, BootstrapCache
from agent_board.web_api.errors import ApiError
from agent_board.web_api.pagination import BoardPageQuery, CursorCodec, PageQuery, visibility_fingerprint
from agent_board.web_api.reader import ReadPool
from agent_board.web_api.tasks import MILESTONE_REACH, read_milestones


@pytest.fixture(params=[460, 5_160], ids=["small", "large"])
def board_db(tmp_path, request):
    path = tmp_path / "boards.sqlite"
    Store(path).close()
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.executemany("INSERT INTO channels(channel) VALUES (?)", [("Alpha",), ("beta",), ("hidden",)])
        for board in ("Alpha", "beta", "hidden"):
            db.execute("INSERT INTO teams(channel, name) VALUES (?, 'team')", (board,))
        db.execute("INSERT INTO teams(channel, name) VALUES ('beta', 'other')")
        for name in ("alice", "zara", "outsider"):
            db.execute("INSERT INTO agents(name, kind, channels) VALUES (?, 'codex', '[]')", (name,))
        db.executemany(
            "INSERT INTO team_members(channel, agent, team) VALUES (?, ?, 'team')",
            [("Alpha", "alice"), ("Alpha", "zara"), ("beta", "zara"), ("hidden", "zara"), ("hidden", "outsider")],
        )
        db.execute("UPDATE team_members SET team='other' WHERE channel='beta' AND agent='zara'")
        db.execute("UPDATE channels SET lead='zara' WHERE channel='hidden'")
        for task in range(100, request.param):
            board = "Alpha" if task < 160 else "hidden"
            db.execute("INSERT INTO threads(id, channel, kind) VALUES (?, ?, 'task')", (task, board))
            db.execute(
                "INSERT INTO tasks(id, channel, owned_files, state) VALUES (?, ?, '[]', 'done')",
                (task, board),
            )
            db.execute(
                "INSERT INTO events(id, thread_id, type, state, created_at, data) "
                "VALUES (?, ?, 'question.ask', 'done', 12, ?)",
                (task, task, json.dumps({"question_id": f"Q-{task}", "question": "Question?", "target": "zara"})),
            )
            db.execute(
                "INSERT INTO questions(id, thread_id, asker, target, question, ask_event_id, route, route_name) "
                "VALUES (?, ?, 'alice', 'zara', 'Question?', ?, 'agent', 'zara')", (task, task, task),
            )
        db.executemany(
            "INSERT INTO events(id, thread_id, type, state, created_at, data) "
            "VALUES (?, ?, 'task.create', 'ready', 11, ?)",
            [(task - 99, task, json.dumps({"text": f"Task {task}\nDetails"})) for task in range(100, 160)],
        )
        db.execute("UPDATE tasks SET state='cancelled' WHERE id=159")
        db.execute("UPDATE tasks SET state='building' WHERE id=100")
        db.execute("INSERT INTO claims(task_id, agent, worktree, lease_until) VALUES (100, 'zara', '/private/sentinel', 100)")
        db.execute("INSERT INTO inbox(agent, event_id) SELECT 'zara', id FROM events WHERE id >= 100")
        db.execute("INSERT INTO pickups(request_id, thread_id, kind, key, armed_at) VALUES (158, 158, 'question', 'Q-158', 12)")
        db.execute("INSERT INTO pickups(request_id, thread_id, kind, key, armed_at) VALUES (160, 160, 'question', 'Q-160', 12)")
        db.commit()
        db.execute("PRAGMA query_only=ON")
        yield db


def test_boards_are_binary_ascending_and_scoped(board_db):
    rows = read_boards(board_db, AllBoards(), before=None, limit=10, now=100)
    assert [item.id for _, item in rows] == ["Alpha", "beta", "hidden"]
    scope = Boards(frozenset({"Alpha", "hidden"}))
    statements = []
    board_db.set_trace_callback(statements.append)
    assert [item.id for _, item in read_boards(board_db, scope, before=rows[0][0], limit=2, now=100)] == ["hidden"]
    # The page of boards, and at most five grouped reads for what waits there, however many boards the page has.
    assert len(statements) <= 6
    assert not any("beta" in statement for statement in statements)
    plan = list(board_db.execute("EXPLAIN QUERY PLAN " + statements[0]))
    assert any("sqlite_autoindex_channels_1" in row["detail"] for row in plan)


def test_counts_are_exact_and_scoped(board_db):
    scope = Boards(frozenset({"Alpha"}))
    assert read_counts(board_db, scope, board=None, now=100)["done"].model_dump() == {"count": 58, "capped": False}
    assert read_counts(board_db, scope, board=None, now=100)["stale"].count == 1
    assert read_counts(board_db, AllBoards(), board="Alpha", now=100)["cancelled"].count == 1
    for board in ("hidden", "miss"):
        with pytest.raises(ApiError) as failure:
            read_counts(board_db, scope, board=board, now=100)
        assert failure.value.code == "not_found"


def test_pending_keyset_applies_scope_before_limit(board_db):
    scope = Boards(frozenset({"Alpha"}))
    statements = []
    board_db.set_trace_callback(statements.append)
    first = read_pending(board_db, scope, board=None, before=None, limit=2)
    second = read_pending(board_db, scope, board=None, before=157, limit=2)
    assert [item.event_id for item in first] == ["e-158", "e-157"]
    assert [item.event_id for item in second] == ["e-156", "e-155"]
    assert len(statements) <= 6
    plan = list(board_db.execute("EXPLAIN QUERY PLAN " + statements[0]))
    assert any("questions_open" in row["detail"] for row in plan)
    assert any("decisions_open" in row["detail"] for row in plan)


def test_presence_pages_visible_agent_names_once(board_db):
    scope = Boards(frozenset({"Alpha", "beta"}))
    statements = []
    board_db.set_trace_callback(statements.append)
    first = read_presence(board_db, scope, board=None, before=None, limit=1, now=100)
    # Seven for the page of agents and five grouped reads for what waits in the visible projects.
    assert len(statements) <= 12
    assert [item.name for item in first] == ["zara"]
    assert first[0].team is None
    assert first[0].roles == []
    assert first[0].pickup.model_dump() == {"count": 1, "capped": False}
    assert first[0].unread.model_dump() == {"count": 50, "capped": True}
    assert [(item.task, item.state) for item in first[0].claims] == [("T100", "stale")]
    assert "/private/sentinel" not in first[0].model_dump_json()
    details = [row["detail"] for statement in statements for row in board_db.execute("EXPLAIN QUERY PLAN " + statement)]
    assert any("claims_by_agent" in detail for detail in details)
    assert any("inbox_unacked" in detail for detail in details)
    assert any("pickups_open_thread" in detail for detail in details)
    second = read_presence(board_db, scope, board=None, before="zara", limit=10, now=100)
    assert [item.name for item in second] == ["alice"]



def test_overview_watermarks_do_not_publish_hidden_event_ids(board_db):
    scope = Boards(frozenset({"Alpha"}))
    statements = []
    board_db.set_trace_callback(statements.append)
    raw = _watermarks(board_db, AllBoards(), None, True)[1]
    assert raw > 159
    assert _watermarks(board_db, scope, None, True) == (159, raw)
    assert _watermarks(board_db, Boards(frozenset()), None, True) == (None, raw)
    assert _watermarks(board_db, scope, "Alpha", False) == (159, 0)
    assert len(statements) == 4
    plan = list(board_db.execute("EXPLAIN QUERY PLAN " + statements[1]))
    assert any("events_by_board" in row["detail"] for row in plan)



def test_board_and_work_routes_keep_cursors_bound_to_snapshot_scope(board_db):
    scope = Boards(frozenset({"Alpha", "beta"}))
    database_path = Path(board_db.execute("PRAGMA database_list").fetchone()["file"])
    pool = ReadPool(database_path)
    pool.start()

    async def check():
        context = ApiContext(
            scope, "test-generation", CursorCodec(b"x" * 32, "test-generation"),
            100, BootstrapCache().bind(b"principal"),
            lambda: PresenceActivity({}, {}, {}, 100), pool, lambda: None,
        )
        boards = await list_boards(context, PageQuery(limit=1))
        assert [item.id for item in boards.items] == ["Alpha"]
        assert boards.next_cursor is not None
        assert [item.id for item in (await list_boards(context, PageQuery(before=boards.next_cursor))).items] == ["beta"]
        pending = await list_pending(context, BoardPageQuery(board="Alpha", limit=1))
        assert [item.event_id for item in pending.items] == ["e-158"]
        with pytest.raises(ApiError) as failure:
            await list_pending(context, BoardPageQuery(board="beta", before=pending.next_cursor))
        assert failure.value.code == "invalid_cursor"
        presence = await list_presence(context, BoardPageQuery(board="Alpha", limit=1))
        assert [item.name for item in presence.items] == ["zara"]
        assert presence.items[0].team == "team"
        assert presence.next_cursor is not None
        remainder = await list_presence(context, BoardPageQuery(board="Alpha", before=presence.next_cursor))
        assert [item.name for item in remainder.items] == ["alice"]

    try:
        asyncio.run(check())
    finally:
        pool.close()
        pool.wait_closed()



def test_overview_previews_continue_and_privately_bind_watermark(board_db):
    scope = Boards(frozenset({"Alpha"}))
    database_path = Path(board_db.execute("PRAGMA database_list").fetchone()["file"])
    context = ApiContext(
        scope, "test-generation", CursorCodec(b"x" * 32, "test-generation"),
        100, BootstrapCache().bind(b"principal"),
        lambda: PresenceActivity({}, {}, {}, 100), ReadPool(database_path), lambda: None,
    )
    latest_raw = board_db.execute("SELECT max(id) FROM events").fetchone()[0]
    statements = []
    board_db.set_trace_callback(statements.append)

    overview = _overview(board_db, context, None, True)
    assert 1 <= len(statements) <= 6
    assert overview.generation == "test-generation"
    assert overview.snapshot_event_id == "e-159"
    assert overview.bootstrap_cursor is not None
    assert context.bootstrap.lookup(scope, overview.bootstrap_cursor) == latest_raw
    assert context.bootstrap.lookup(AllBoards(), overview.bootstrap_cursor) is None
    assert overview.counts.done.count == 58
    assert [item.id for item in overview.tasks.items] == [f"T{task}" for task in range(159, 149, -1)]
    # The newest milestones: not one of the newer questions, which are no milestones.
    assert [item.id for item in overview.activity.items] == [f"e-{event}" for event in range(60, 50, -1)]
    assert [item.event_id for item in overview.pending.items] == [f"e-{event}" for event in range(158, 148, -1)]

    for page, endpoint, filters, expected in (
        (overview.tasks, "tasks", {"board": None, "state": None}, 150),
        (overview.activity, "activity", {"board": None}, 51),
        (overview.pending, "pending", {"board": None}, 149),
    ):
        assert page.next_cursor is not None
        assert context.cursors.decode(
            page.next_cursor, endpoint=endpoint, filters=filters, direction="desc", visibility=visibility_fingerprint(scope),
        ) == (expected,)


def _more_events(db, kind, count, board="Alpha"):
    """Add `count` newer events of one kind and return the ID of the first."""
    thread = 159 if board == "Alpha" else 160
    db.execute("PRAGMA query_only=OFF")
    first = db.execute("SELECT max(id) FROM events").fetchone()[0] + 1
    db.executemany(
        "INSERT INTO events(id, thread_id, type, state, created_at, data) VALUES (?, ?, ?, 'done', 13, ?)",
        ((event, thread, kind, json.dumps({"text": "Made-up text."})) for event in range(first, first + count)),
    )
    return first


MILESTONE_READERS = pytest.mark.parametrize(("scope", "board", "reach"), [
    (AllBoards(), None, MILESTONE_REACH), (AllBoards(), "Alpha", MILESTONE_REACH),
    (Boards(frozenset({"Alpha"})), None, MILESTONE_REACH), (Boards(frozenset({"Alpha", "beta"})), None, MILESTONE_REACH // 2),
], ids=["all", "one of all", "own", "two own"])


@MILESTONE_READERS
def test_reminders_and_posts_push_no_milestone_out(board_db, scope, board, reach):
    _more_events(board_db, "pickup.nudge", 200)
    _more_events(board_db, "post", 200)
    rows = read_milestones(board_db, scope, board=board, limit=11, now=100)
    assert [key for key, _ in rows] == list(range(60, 49, -1))
    assert {item.type for _, item in rows} == {"task.create"}


@MILESTONE_READERS
def test_milestones_look_back_a_fixed_number_of_events(board_db, scope, board, reach):
    oldest = _more_events(board_db, "task.create", 1)
    _more_events(board_db, "post", reach - 1)
    steps = []
    board_db.set_progress_handler(lambda: steps.append(1) and None, 100)
    assert [key for key, _ in read_milestones(board_db, scope, board=board, limit=1, now=100)] == [oldest]
    within = len(steps)
    # One more post and the milestone is out of reach; the reader gets none. A longer history costs no more.
    _more_events(board_db, "post", 1)
    assert read_milestones(board_db, scope, board=board, limit=1, now=100) == []
    _more_events(board_db, "post", 2 * reach)
    steps.clear()
    assert read_milestones(board_db, scope, board=board, limit=1, now=100) == []
    assert len(steps) <= within * 1.1


def test_milestones_stay_inside_the_scope(board_db):
    _more_events(board_db, "task.create", 3, board="hidden")
    rows = read_milestones(board_db, Boards(frozenset({"Alpha", "beta"})), board=None, limit=2, now=100)
    assert [key for key, _ in rows] == [60, 59]
    assert read_milestones(board_db, Boards(frozenset({"Alpha"})), board="hidden", limit=2, now=100) == []


def test_pending_rejects_text_over_its_stored_question_limit(board_db):
    board_db.execute("PRAGMA query_only=OFF")
    board_db.execute("UPDATE questions SET question=? WHERE id=158", ("💬" * 1025,))
    scope = Boards(frozenset({"Alpha"}))
    with pytest.raises(ApiError) as failure:
        read_pending(board_db, scope, board=None, before=None, limit=1)
    assert failure.value.code == "response_too_large"


def test_presence_emits_cursor_and_rejects_unrecognized_kind(board_db, tmp_path):
    from pydantic import ValidationError

    with closing(sqlite3.connect(tmp_path / "boards.sqlite")) as writer, writer:
        writer.execute("UPDATE agents SET kind='cursor' WHERE name='alice'")
    rows = read_presence(board_db, AllBoards(), board="Alpha", before=None, limit=10, now=100)
    alice = next(item for item in rows if item.name == "alice")
    assert alice.kind == "cursor"
    with pytest.raises(ValidationError):
        type(alice).model_validate({**alice.model_dump(), "kind": "unregistered"})


def test_presence_item_carries_not_listening_for_a_live_agent_with_pending_action(board):
    from agent_board.presence import WaitEpisode
    from conftest import BUILDER, COORDINATOR
    task, claim = board.start()
    board.question(task, claim)
    board.clock.advance(700)
    handle = board.store._db.execute("SELECT handle FROM sessions WHERE name=?", (COORDINATOR,)).fetchone()[0]
    activity = PresenceActivity({}, {}, {COORDINATOR: WaitEpisode(handle, 0.0, 0.0)}, 1000.0, 0.0)

    items = {item.name: item for item in read_presence(
        board.store._db, AllBoards(), board="#ctx-fix", before=None, limit=20, now=board.clock.now(), activity=activity,
    )}

    alert = items[COORDINATOR].not_listening
    assert alert is not None
    assert (alert.idle_seconds, alert.oldest_event, alert.oldest_task) == (700, "e-3", "T2")
    assert alert.oldest_at.timestamp() == 100.0
    assert items[BUILDER].not_listening is None
    assert items[COORDINATOR].status == "quiet"
    quiet = read_presence(board.store._db, AllBoards(), board="#ctx-fix", before=None, limit=20, now=board.clock.now())
    assert all(item.not_listening is None for item in quiet)


def test_presence_route_reads_pending_actions_on_the_real_read_pool(board):
    from agent_board.presence import WaitEpisode
    from conftest import COORDINATOR
    task, claim = board.start()
    board.question(task, claim)
    board.clock.advance(700)
    handle = board.store._db.execute("SELECT handle FROM sessions WHERE name=?", (COORDINATOR,)).fetchone()[0]
    activity = PresenceActivity({}, {}, {COORDINATOR: WaitEpisode(handle, 0.0, 0.0)}, 1000.0, 0.0)
    pool = ReadPool(board.path)
    pool.start()

    async def check():
        context = ApiContext(
            AllBoards(), "test-generation", CursorCodec(b"x" * 32, "test-generation"),
            board.clock.now(), BootstrapCache().bind(b"principal"), lambda: activity, pool, lambda: None,
        )
        page = await list_presence(context, BoardPageQuery(board="#ctx-fix", limit=20))
        return {item.name: item for item in page.items}

    try:
        items = asyncio.run(check())
    finally:
        pool.close()
        pool.wait_closed()
    assert items[COORDINATOR].not_listening is not None


@pytest.mark.parametrize("board_filter", ["#ctx-fix", None])
def test_presence_route_stays_within_the_read_budget_with_foreign_duties(board, board_filter):
    from time import perf_counter
    from test_store_presence import _flood_other_board
    names = [f"a{index:02}" for index in range(46)]
    for name in names:
        board.store.join(name, "codex", channels=["#ctx-fix"], team="claude")
    task = board.create()
    for start in range(0, len(names), 10):
        board.store.post("ctx-lead", task, " ".join(f"@{name}" for name in names[start:start + 10]))
    _flood_other_board(board)
    board.clock.advance(700)
    activity = PresenceActivity({}, {}, {}, 1000.0, 0.0)
    pool = ReadPool(board.path)
    pool.start()

    async def check():
        context = ApiContext(
            AllBoards(), "test-generation", CursorCodec(b"x" * 32, "test-generation"),
            board.clock.now(), BootstrapCache().bind(b"principal"), lambda: activity, pool, lambda: None,
        )
        started = perf_counter()
        page = await list_presence(context, BoardPageQuery(board=board_filter, limit=50))
        return page.items, (perf_counter() - started) * 1000

    try:
        items, elapsed = asyncio.run(check())
    finally:
        pool.close()
        pool.wait_closed()
    print(f"Presence route, 50 idle agents, 10k foreign duties, board={board_filter}: {elapsed:.1f} ms")
    mentioned = [item for item in items if item.name in names]
    assert len(mentioned) >= 40 and all(item.not_listening is not None for item in mentioned)


def test_all_boards_presence_answers_with_fifty_idle_agents_and_large_inboxes(board):
    from time import perf_counter
    from conftest import legacy_channels
    from test_store_presence import _unread_posts
    channels = ["#ctx-fix", *(f"board-{index}" for index in range(39))]
    names = [f"reader-{index:02}" for index in range(50)]
    for name in names:
        board.store.join(name, "codex", channels=["#ctx-fix"], team="claude")
        legacy_channels(board.store, name, channels, team="claude")
    first = _unread_posts(board.store, names, 10_000, channel="#ctx-fix")
    board.clock.advance(700)
    activity = PresenceActivity({}, {}, {}, 1000.0, 0.0)
    pool = ReadPool(board.path)
    pool.start()

    async def check():
        context = ApiContext(
            AllBoards(), "test-generation", CursorCodec(b"x" * 32, "test-generation"),
            board.clock.now(), BootstrapCache().bind(b"principal"), lambda: activity, pool, lambda: None,
        )
        started = perf_counter()
        page = await list_presence(context, BoardPageQuery(board=None, limit=50))
        return page.items, (perf_counter() - started) * 1000

    try:
        items, elapsed = asyncio.run(check())
    finally:
        pool.close()
        pool.wait_closed()
    print(f"All boards, 50 idle agents on 40 boards, 10k unacked each: {elapsed:.1f} ms")
    flagged = {item.name: item.not_listening for item in items if item.name in names}
    assert len(flagged) == 50
    assert all(alert is not None and alert.reason == "inbox_backlog" and alert.oldest_event == f"e-{first}"
               for alert in flagged.values())
