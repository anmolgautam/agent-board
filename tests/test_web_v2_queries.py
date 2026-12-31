"""Reader lifecycle and bounded read transactions used by the resource queries."""

import asyncio
from contextlib import closing
import re
import sqlite3
from statistics import median
from threading import Event, current_thread
from time import perf_counter

import pytest

from agent_board.store import Store
from agent_board.store_sidebar import cancel_reasons
from agent_board.store_threads import AllBoards, Boards
from agent_board.web_api.boards import _pending_page
from agent_board.web_api.errors import ApiError
from agent_board.web_api.reader import ReadPool
from agent_board.web_api.tasks import read_tasks
from waits import MUST_HAPPEN


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "reads.db"
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE sample(value)")
        db.execute("INSERT INTO sample VALUES(1)")
    return path


@pytest.fixture
def pool(database):
    reads = ReadPool(database)
    reads.start()
    try:
        yield reads
    finally:
        reads.close()
        reads.wait_closed()


def test_reader_uses_one_readonly_snapshot_per_job(pool, database):
    def job(db):
        assert current_thread().name.startswith("board-read")
        assert db.in_transaction
        assert db.execute("PRAGMA query_only").fetchone()[0] == 1
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 200
        value = db.execute("SELECT value FROM sample").fetchone()[0]
        with closing(sqlite3.connect(database, isolation_level=None)) as writer:
            writer.execute("UPDATE sample SET value=2")
        assert db.execute("SELECT value FROM sample").fetchone()[0] == value
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM sample")
        return value

    async def exercise():
        assert await pool.run(job) == 1
        assert await pool.run(lambda db: db.execute("SELECT value FROM sample").fetchone()[0]) == 2

    asyncio.run(exercise())


def test_no_file_created_on_reader_start_failure(tmp_path):
    from agent_board.web_api.reader import ReadPoolStartFailed
    from agent_board.web_startup import WebStartupReason

    path = tmp_path / "missing"
    reads = ReadPool(path)
    try:
        with pytest.raises(ReadPoolStartFailed, match="unavailable") as failure:
            reads.start()
        assert failure.value.reason is WebStartupReason.READ_CONNECTION_OPEN_FAILED
    finally:
        reads.close()
        reads.wait_closed()
    assert not path.exists()


@pytest.mark.parametrize("cause", ["thread_start", "timeout"])
def test_reader_start_distinguishes_worker_failure_from_timeout(database, monkeypatch, cause):
    from agent_board.web_api import reader
    from agent_board.web_startup import WebStartupReason

    reads = ReadPool(database)
    if cause == "thread_start":
        def failed_start(_thread):
            raise RuntimeError("private worker failure")

        monkeypatch.setattr(reader.Thread, "start", failed_start)
        reason = WebStartupReason.READ_WORKER_START_FAILED
        timeout = 1.0
    else:
        reason = WebStartupReason.READ_POOL_START_TIMEOUT
        timeout = 0.0

    try:
        with pytest.raises(reader.ReadPoolStartFailed) as failure:
            reads.start(timeout=timeout)
        assert failure.value.reason is reason
        assert str(failure.value) == "Service unavailable."
    finally:
        reads.close()
        reads.wait_closed()


def test_queue_limit_and_timeout(pool, monkeypatch):
    monkeypatch.setattr("agent_board.web_api.reader._READ_SECONDS", 3)
    events = [Event() for _ in range(4)]
    release = Event()
    ran = []

    def blocked(i):
        events[i].set()
        assert release.wait(MUST_HAPPEN)

    async def exercise():
        active = [asyncio.create_task(pool.run(lambda db, i=i: blocked(i))) for i in range(4)]
        try:
            for event in events:
                assert await asyncio.to_thread(event.wait, MUST_HAPPEN)
            queued = [asyncio.create_task(pool.run(lambda db: ran.append(1))) for _ in range(8)]
            await asyncio.sleep(0)
            with pytest.raises(ApiError) as busy:
                await pool.run(lambda db: None)
            assert busy.value.code == "busy"
            results = await asyncio.gather(*queued, return_exceptions=True)
            assert all(isinstance(r, ApiError) and r.code == "busy" for r in results)
        finally:
            release.set()
            await asyncio.gather(*active)
        assert await pool.run(lambda db: 42) == 42
        assert not ran

    asyncio.run(exercise())


def test_deadline_interrupts_sql(pool, monkeypatch):
    monkeypatch.setattr("agent_board.web_api.reader._READ_SECONDS", 0.02)
    interrupted = Event()

    def read(db):
        try:
            db.execute("WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r WHERE n<2000000) SELECT sum(n) FROM r").fetchone()
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
                interrupted.set()
            raise

    with pytest.raises(ApiError) as busy:
        asyncio.run(pool.run(read))
    assert busy.value.code == "busy"
    assert interrupted.wait(MUST_HAPPEN)


def test_cancelled_job_retains_its_connection_through_cleanup(pool):
    entered, release, done = Event(), Event(), Event()

    def read(db):
        entered.set()
        assert release.wait(MUST_HAPPEN)
        assert db.in_transaction
        done.set()

    async def exercise():
        job = asyncio.create_task(pool.run(read))
        try:
            assert await asyncio.to_thread(entered.wait, MUST_HAPPEN)
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
            assert not pool.close()
            with pytest.raises(ApiError) as unavailable:
                await pool.run(lambda db: 1)
            assert unavailable.value.code == "unavailable"
        finally:
            release.set()
            pool.wait_closed()
            assert done.is_set()

    asyncio.run(exercise())


def _seed_sparse_tasks(db):
    # Keep rare matches at the oldest end of a 10,000-task board.
    db.execute("INSERT INTO channels(channel) VALUES ('a')")
    db.execute("INSERT INTO agents(name,kind,channels) VALUES ('alice','codex','[]')")
    db.execute("""WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<10000)
                  INSERT INTO threads(id,channel,kind) SELECT x,'a','task' FROM n""")
    db.execute("""INSERT INTO tasks(id,channel,state,owned_files)
                  SELECT id,channel,CASE WHEN id<=40 THEN 'blocked_owner' WHEN id<=5040 THEN 'building' ELSE 'done' END,'[]'
                  FROM threads""")
    db.execute("""INSERT INTO claims(task_id,agent,worktree,lease_until)
                  SELECT id,'alice','fixture',CASE WHEN id<=80 THEN 100 ELSE 200 END FROM tasks WHERE state='building'""")
    db.execute("""INSERT INTO events(id,thread_id,type,state,created_at,data)
                  SELECT id,id,'task.create',state,0,'{"text":"fixture"}' FROM tasks""")
    db.execute("""INSERT INTO events(id,thread_id,type,state,created_at,data)
                  SELECT id+10000,id,CASE WHEN id%2=0 THEN 'question.ask' ELSE 'decision.ask' END,state,1,'{}' FROM tasks WHERE id<=40""")
    db.execute("""INSERT INTO questions(thread_id,asker,target,question,ask_event_id,route,route_name)
                  SELECT thread_id,'alice','alice','Question',id,'agent','alice' FROM events WHERE type='question.ask'""")
    db.execute("""INSERT INTO decisions(task_id,question,recommendation,options,ask_event_id)
                  SELECT thread_id,'Decision','A','[]',id FROM events WHERE type='decision.ask'""")


@pytest.fixture(scope="module")
def sparse_board(tmp_path_factory):
    with closing(Store(tmp_path_factory.mktemp("sparse") / "tasks.sqlite")) as store:
        with store._write():
            _seed_sparse_tasks(store._db)
        yield store._db


def _query_plan(db, action):
    statements = []
    steps = 0

    def progress():
        nonlocal steps
        steps += 100
        return 0

    db.set_progress_handler(progress, 100)
    db.set_trace_callback(statements.append)
    try:
        rows = action()
    finally:
        db.set_trace_callback(None)
        db.set_progress_handler(None, 0)
    (sql,) = statements
    plan = [row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + sql)]
    # Timings are diagnostic. Plan assertions below are independent of machine speed.
    ms = []
    for _ in range(30):
        start = perf_counter()
        action()
        ms.append((perf_counter() - start) * 1000)
    print(f"10k tasks, {len(rows)} matches, ~{steps} VM steps, median {median(ms):.3f} ms, p95 {sorted(ms)[28]:.3f} ms\n{plan}")
    return rows, plan


@pytest.mark.parametrize("scope,index", [(AllBoards(), "tasks_by_state"), (Boards(frozenset({"a"})), "tasks_by_channel_state")])
@pytest.mark.parametrize("state,newest", [("blocked_owner", 40), ("stale", 80)])
def test_sparse_state_filter_seeks_matching_keys(sparse_board, scope, index, state, newest):
    result, plan = _query_plan(sparse_board, lambda: read_tasks(sparse_board, scope, state=state, now=100, limit=31))
    assert [key for key, _ in result] == list(range(newest, newest - 31, -1))
    assert all(task.state == state for _, task in result)
    assert any(f"COVERING INDEX {index} " in step and "state=?" in step for step in plan), plan
    if state == "stale":
        assert any("claims_due" in step and "lease_until" in step for step in plan), plan


def test_sparse_pending_filter_uses_open_asks_to_find_threads(sparse_board):
    result, plan = _query_plan(
        sparse_board,
        lambda: _pending_page(sparse_board, Boards(frozenset({"a"})), board=None, before=10_038, limit=31),
    )
    assert [item.event_id for item in result] == [f"e-{key}" for key in range(10_037, 10_006, -1)]
    for index in ("questions_open_by_event", "decisions_open_by_event"):
        assert any(index in step and "ask_event_id<?" in step for step in plan), plan


def test_stale_state_merges_stored_and_expired_keys_before_paging(tmp_path):
    with closing(Store(tmp_path / "stale.sqlite")) as store, store._write():
        db = store._db
        db.execute("INSERT INTO channels(channel) VALUES ('a'), ('b')")
        db.execute("INSERT INTO agents(name,kind,channels) VALUES ('alice','codex','[]')")
        states = ["stale", "building", "stale", "fixing", "done", "building", "building", "fixing"]
        for key, state in enumerate(states, start=1):
            channel = "b" if key == 8 else "a"
            db.execute("INSERT INTO threads(id,channel,kind) VALUES (?,?,'task')", (key, channel))
            db.execute("INSERT INTO tasks(id,channel,state,owned_files) VALUES (?,?,?,'[]')", (key, channel, state))
        db.executemany(
            "INSERT INTO claims(task_id,agent,worktree,lease_until,superseded) VALUES (?,'alice','fixture',?,?)",
            [(2, 99, 0), (3, 100, 0), (4, 100, 0), (5, 99, 0), (6, 99, 1), (7, 101, 0), (8, 99, 0)],
        )
        scope = Boards(frozenset({"a"}))
        assert read_tasks(db, Boards(frozenset()), state="stale", limit=2, now=100) == []
        first = read_tasks(db, scope, state="stale", limit=2, now=100)
        second = read_tasks(db, scope, state="stale", limit=2, now=100, before=first[-1][0])
        assert [key for key, _ in first + second] == [4, 3, 2, 1]
        assert [key for key, _ in read_tasks(db, scope, state="building", limit=3, now=100)] == [7, 6]


def test_cancel_reasons_drives_task_lookups_from_selected_ids(tmp_path):
    with closing(Store(tmp_path / "sidebar.sqlite")) as store:
        db = store._db
        with store._write():
            _seed_sparse_tasks(db)
            db.execute("UPDATE tasks SET state='cancelled' WHERE id>8000")
            db.execute("""INSERT INTO events(thread_id,type,state,created_at,data)
                          SELECT id,'task.cancel',state,200,json_object('reason','Closed')
                          FROM tasks WHERE state='cancelled'""")
        selected = [f"T{i}" for i in range(8001, 8051)]
        queries = []
        db.set_trace_callback(queries.append)
        try:
            assert cancel_reasons(store, [*selected, "T1"]) == dict.fromkeys(selected, "Closed")
        finally:
            db.set_trace_callback(None)
        (sql,) = [q for q in queries if q.lstrip().startswith("SELECT")]
        plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql)]
        assert "SCAN selected" in plan[0], plan
        assert any("SEARCH tasks" in step and "id=?" in step for step in plan), plan


def _plan_args(sql: str) -> tuple[str, ...]:
    """The activity statements bind one JSON list; a plan needs a value of the right shape, not the page's own."""
    return ("[]",) * sql.count("?") if sql.count("?") else ()


def _no_table_is_walked(db, statements):
    """A step that scans may only walk rows that this statement has already narrowed to the asked boards."""
    stored = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for sql in statements:
        plan = [row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + sql)]
        aliases = {name.lower() for name in re.findall(r"(?:FROM|JOIN)\s+(?:" + "|".join(stored) + r")(?:\s+AS)?\s+(\w+)", sql)}
        walked = [step for step in plan if step.startswith("SCAN") and step.split()[1] in stored | aliases]
        assert walked in ([], ["SCAN decisions USING INDEX decisions_open"]), plan


def test_catalog_and_lane_query_plans_stay_scoped_on_ten_thousand_tasks(sparse_board):
    from agent_board.web_api.task_catalog import TaskQuery, _read_catalog, read_lane

    db = sparse_board
    scope = Boards(frozenset({"a"}))
    statements = []
    db.set_trace_callback(statements.append)
    started = perf_counter()
    try:
        rows, counts = _read_catalog(
            db, scope, TaskQuery(board="a", q="fixture", group="needs_you", sort="updated", limit=5),
            now=100, normalized="fixture", before=None,
        )
        lane = read_lane(db, scope, "a", 100, 0, 86_400)
    finally:
        db.set_trace_callback(None)
    elapsed_ms = 1000 * (perf_counter() - started)
    assert counts["all"] == 10_000 and counts["needs_you"] == 20
    assert len(rows) == 6
    groups = {group.key: group for group in lane.groups}
    assert groups["needs_you"].count == 20 and len(groups["needs_you"].preview) == 5
    assert groups["stuck"].count == 40 and len(groups["stuck"].preview) == 3
    # The catalog read, the lane read, and the two batched live-activity reads for the lane's preview rows,
    # plus one holder-history lookup per held slot ticket on the page (none on this board).
    # The needs-you list adds five: the questions of its shown tasks, and the projects, the waiting work, the wakes and
    # the owner's tasks. Agents and titles come on top only when somebody cannot be reached.
    # The catalog page adds one: the commit of each of its rows.
    held = 0
    assert len(statements) == 11 + held
    health = [sql for sql in statements if "chans(channel) AS MATERIALIZED" in sql]
    assert len(health) == 4
    commits, = [sql for sql in statements if "FROM json_each" in sql and "verdicts" in sql and sql not in health]
    questions, = [sql for sql in statements if "INDEXED BY decisions_open ON" in sql]
    live = [sql for sql in statements if "slot_tickets" in sql or "FROM tasks t LEFT JOIN claims" in sql]
    assert len(live) == 2
    plans = [[row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + sql, _plan_args(sql))]
             for sql in statements if sql not in (*live, *health, questions, commits)]
    for plan in plans:
        assert any("tasks_by_channel" in step for step in plan)
        assert any("events_by_thread" in step for step in plan)
        assert any("decisions_open" in step for step in plan)
    question_plan = [row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + questions)]
    assert [step for step in question_plan if step.startswith("SCAN")] == ["SCAN page VIRTUAL TABLE INDEX 1:"], question_plan
    assert any("SEARCH d USING INDEX decisions_open" in step for step in question_plan), question_plan
    commit_plan = [row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + commits)]
    assert [step for step in commit_plan if step.startswith("SCAN")] == ["SCAN wanted VIRTUAL TABLE INDEX 1:"], commit_plan
    assert any("SEARCH e USING" in step and "events_by_thread" in step for step in commit_plan), commit_plan
    _no_table_is_walked(db, health)
    live_plans = [[row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + sql, _plan_args(sql))] for sql in live]
    for plan in live_plans:
        # Bounded by the page's ids or agent names: every table is reached by a search, never a scan.
        assert not any(step.startswith("SCAN") and "json_each" not in step for step in plan), plan
    assert any("SEARCH t USING INTEGER PRIMARY KEY" in step for step in live_plans[0]), live_plans[0]
    assert any("events_by_thread" in step for step in live_plans[0]), live_plans[0]
    # The receipt of the review request is found by the request, never by walking the pickups.
    receipts = [step for step in live_plans[0] if "SEARCH taken" in step or "SEARCH waits" in step]
    assert len(receipts) == 2, live_plans[0]
    assert all("(request_id=?" in step for step in receipts), receipts
    assert any("slot_agent_tickets" in step for plan in live_plans for step in plan), live_plans
    from agent_board.activity import _LAST_SLOT_EVENT

    history = [row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + _LAST_SLOT_EVENT, ("suite", "agent"))]
    assert any("USING INDEX slot_holder_history" in step for step in history), history
    print(f"10k task query and lane: {elapsed_ms:.1f} ms; scoped plans: {plans}; live activity plans: {live_plans}")
