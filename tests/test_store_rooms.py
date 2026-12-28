"""D7 room membership, workflow isolation, delivery and thread queries."""

from contextlib import closing

import pytest

from agent_board.errors import BoardError
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, OWNER, REPLACEMENT, REVIEWER
from helpers_server import CHANNEL, http_board
from test_join_cli import invoke
from test_j2_cli import command
from test_store_migrate import seed_v4
from waits import MUST_HAPPEN


def room(store, channel=CHANNEL):
    row = store._db.execute(
        "SELECT id FROM threads WHERE kind='room' AND name='leads' AND channel=?", (channel,)
    ).fetchone()
    assert row is not None, "first join must create a leads room"
    return f"R{row[0]}"


def refuses(code, fn, *args, **kwargs):
    with pytest.raises(BoardError) as rejected:
        fn(*args, **kwargs)
    assert rejected.value.code == code


def test_first_join_creates_one_room_per_channel_even_without_a_lead(tmp_path):
    with closing(Store(tmp_path / "board.db")) as store:
        store.join("a", "codex", channels=("a",))
        store.join("other", "codex", channels=("b",))
        store.join("b", "claude", channels=("a",))
        assert room(store, "a") != room(store, "b")
        assert store._db.execute("SELECT count(*) FROM threads").fetchone()[0] == 2
        store.coordinator_take("a", "a")
        task = store.create_task("a", "a", "Brief")
        assert task.subject == task.task_id == "T3"


def test_missing_a1_v4_rooms_are_filled_on_open_without_reallocating_tasks(tmp_path, monkeypatch):
    path = tmp_path / "early.db"
    with seed_v4(path, monkeypatch) as store:
        store.bootstrap_owner("claude", channels=[CHANNEL])
        store.join(COORDINATOR, "claude", channels=[CHANNEL])
        store.join(OBSERVER, "claude", channels=[CHANNEL])
        store.coordinator_take(COORDINATOR, CHANNEL)
        task = store.create_task(COORDINATOR, CHANNEL, "Existing task").subject
        store._db.execute("DELETE FROM threads WHERE kind='room'")
        store._db.execute("UPDATE agents SET channels='[\"only-members\"]' WHERE name=?", (OBSERVER,))
    with closing(Store(path)) as store:
        assert room(store) != room(store, "only-members")
        assert store.read_thread(OWNER, task)[0].subject == task
    with closing(Store(path)) as store:
        assert store._db.execute("SELECT count(*) FROM threads").fetchone()[0] == 3


def test_current_v5_open_does_not_recreate_a_deleted_room(tmp_path):
    path = tmp_path / "board.db"
    with closing(Store(path)) as store:
        store.join(OBSERVER, "claude", channels=[CHANNEL])
        room(store)
        store._db.execute("DELETE FROM threads WHERE kind='room'")
    with closing(Store(path)) as store:
        assert store._db.execute("SELECT count(*) FROM threads WHERE kind='room'").fetchone()[0] == 0


def test_room_delivery_tracks_current_roles_not_past_authors(board):
    s = board.store
    r = room(s)
    s.join("outsider", "claude", channels=("elsewhere",))
    s._db.execute(
        "INSERT INTO teams(channel,name,coordinator,generation) VALUES (?,?,?,1)",
        (CHANNEL, "tools", REVIEWER),
    )
    s._db.execute("INSERT OR REPLACE INTO team_members VALUES (?,?,?)", (CHANNEL, BUILDER, "tools"))
    first = s.post(BUILDER, r, f"@{OBSERVER} @outsider")
    assert first.task_id is None and first.subject == r
    assert set(first.recipients) == {COORDINATOR, REVIEWER, OBSERVER}
    ask = s.ask(BUILDER, r, "@coordinator", "Ready?", cause=first.id)
    assert s.ask(BUILDER, r, "@coordinator", "Ready?", cause=first.id) == ask
    q = ask.data["question_id"]
    assert tuple(s._db.execute("SELECT route,route_name FROM questions").fetchone()) == ("team", "tools")
    s._db.execute("UPDATE teams SET coordinator=? WHERE channel=?", (REPLACEMENT, CHANNEL))
    s.coordinator_take(OBSERVER, CHANNEL, replace=True, expect=f"{COORDINATOR}:1")
    refuses("not_allowed", s.answer, REVIEWER, q, "Obsolete holder")
    answer = s.answer(REPLACEMENT, q, "Yes", cause=ask.id)
    assert answer.subject == r and set(answer.recipients) == {OBSERVER, BUILDER}
    assert s.answer(REPLACEMENT, q, "Yes", cause=ask.id) == answer
    assert set(s.post(BUILDER, r, "Thanks").recipients) == {OBSERVER, REPLACEMENT}
    assert s.read_thread(OWNER, r, snapshot=True)[0] == first
    assert s.read_thread(BUILDER, r, before=ask.id, limit=1) == [first]
    for fn, args in [
        (s.post, (r, "No")),
        (s.read_thread, (r,)),
        (s.ask, (r, "@lead", "No")),
        (s.answer, (q, "No")),
    ]:
        refuses("not_allowed", fn, "outsider", *args)
    assert s.inbox("outsider") == []
    refuses("not_allowed", s.ask, BUILDER, r, "@outsider", "No")
    refuses("not_allowed", s.post, OWNER, r, "browser is read only")


def test_room_questions_visible_in_pending_and_handed_to_new_lead(board):
    s = board.store
    r = room(s)
    q = s.ask(BUILDER, r, "@lead", "Room question")
    holder, pending = s.sidebar_pending([CHANNEL])[CHANNEL]
    assert holder == COORDINATOR
    assert [(p.subject, p.question) for p in pending] == [(r, "Room question")]
    assert s.channel_pending(CHANNEL) == (COORDINATOR, [q])
    s.coordinator_take(REPLACEMENT, CHANNEL, replace=True, expect=f"{COORDINATOR}:1")
    assert q.id in [e.id for e in s.inbox(REPLACEMENT)]
    s.answer(REPLACEMENT, q.data["question_id"], "Yes")
    assert s.channel_pending(CHANNEL) == (REPLACEMENT, [])


@pytest.mark.parametrize(
    "action",
    [
        "assign",
        "claim",
        "renew",
        "claim_check",
        "claim_status",
        "takeover",
        "review_request",
        "verdict",
        "decision_ask",
        "mark_done",
        "handoff",
        "snapshot",
    ],
)
def test_room_refuses_each_work_action_before_side_effects(board, action):
    s = board.store
    r = room(s)
    event = s.post(BUILDER, r, "Discussion")
    calls = {
        "assign": (s.task_assign, (COORDINATOR, r), {"builder": BUILDER}),
        "claim": (s.claim, (BUILDER, r), {"worktree": board.worktree}),
        "claim_check": (s.claim_check, (BUILDER, r, "c-1"), {}),
        "claim_status": (s.claim_status, (BUILDER, r, None), {}),
        "renew": (s.renew, (BUILDER, r, "c-1"), {}),
        "takeover": (s.takeover, (REPLACEMENT, r, board.replacement), {}),
        "review_request": (s.review_request, (BUILDER, r, "c-1", "abcdef1"), {}),
        "verdict": (s.verdict, (REVIEWER, r, "abcdef1", "pass", "ok"), {"cause": event.id}),
        "decision_ask": (
            s.decision_ask,
            (COORDINATOR, r, "choose", "a", ["a", "b"]),
            {"cause": event.id},
        ),
        "mark_done": (s.mark_done, (COORDINATOR, r), {"merged": "abcdef1", "cause": event.id}),
        "handoff": (s.handoff, (OWNER, r), {}),
        "snapshot": (s.handoff, (OWNER, r), {"snapshot": True}),
    }
    fn, args, kwargs = calls[action]
    refuses("not_a_task", fn, *args, **kwargs)
    assert s.read_thread(OWNER, r) == [event]
    assert s._db.execute("SELECT count(*) FROM claims").fetchone()[0] == 0


@pytest.mark.parametrize(
    "reader",
    [
        "task_next",
        "list_tasks",
        "task_overview",
        "include_done",
        "sidebar_tasks",
        "ready_claim",
        "handoff",
        "task_thread",
        "cause",
        "expiry",
        "owner_decisions",
        "channels",
        "pending",
        "inbox",
    ],
)
def test_room_chatter_does_not_displace_task_queries(board, reader):
    s = board.store
    t = board.create("Real brief")
    r = room(s)
    first = s.post(OBSERVER, r, "discussion")
    for _ in range(59):
        s.post(OBSERVER, r, "more")
    question = s.ask(OBSERVER, r, f"@{BUILDER}", "Room question")
    if reader == "task_next":
        assert [(x.id, x.title) for x in s.task_next(BUILDER)] == [(t, "Real brief")]
    elif reader == "list_tasks":
        assert [(x.id, x.title) for x in s.list_tasks(OWNER, CHANNEL)] == [(t, "Real brief")]
    elif reader in {"task_overview", "include_done"}:
        (result,) = s.task_overview(BUILDER, include_done=reader == "include_done")
        assert (result.id, result.title, result.open_questions) == (t, "Real brief", 0)
    elif reader == "sidebar_tasks":
        assert [x.id for x in s.sidebar_tasks([CHANNEL])[CHANNEL]] == [t]
    elif reader == "ready_claim":
        assert s.claim(BUILDER, ready_channel=CHANNEL, worktree=board.worktree).task_id == t
    elif reader == "handoff":
        summary = s.handoff(BUILDER, t)
        assert not summary.open_questions and summary.unread_count == 1
    elif reader == "task_thread":
        assert [e.subject for e in s.read_thread(OWNER, t)] == [t]
    elif reader == "cause":
        refuses("invalid_input", s.post, BUILDER, t, "wrong subject", cause=first.id)
        refuses("invalid_input", s.post, BUILDER, r, "wrong subject", cause=s.read_thread(OWNER, t)[0].id)
    elif reader == "expiry":
        assert s.expire_due() == 0 and not s.read_thread(OWNER, r)[-1].state
    elif reader == "owner_decisions":
        assert s.owner_decisions(OWNER) == []
    elif reader == "channels":
        assert s.list_channels(OWNER) == [CHANNEL]
    elif reader == "pending":
        assert [e.subject for e in s.channel_pending(CHANNEL)[1]] == [r]
    else:
        assert [e.subject for e in s.inbox(BUILDER)] == [t, r]
        assert s.ack(BUILDER, [question.id]) == 1


def test_room_cli_and_wait_use_subject_without_a_local_claim(http_board, tmp_path):
    with closing(Store(http_board.database)) as s:
        r = room(s)

    def identity(name):
        return http_board.tokens[name].partition(".")[0]

    b, lead = identity(BUILDER), identity(COORDINATOR)
    posted = command(b, tmp_path, "post", r, "Hello")
    asked = command(b, tmp_path, "ask", r, "@lead", "Ready?")
    assert posted["subject"] == r and posted["task_id"] is None
    waited = invoke("wait", "--for-me", "--timeout", "0", cwd=tmp_path, identity=lead)
    assert waited.returncode == 0 and f"{posted['id']} {r} " in waited.stdout
    command(lead, tmp_path, "answer", asked["data"]["question_id"], "Yes")
    assert len(command(b, tmp_path, "read", r, "--all")["events"]) == 3
    result = invoke("review", "request", r, "--commit", "abcdef1", cwd=tmp_path, identity=b)
    assert result.stderr.startswith("not_a_task")


def test_role_mentions_and_question_routes_stay_within_the_room_channel(board):
    s = board.store
    r = room(s)
    s._db.execute(
        "INSERT INTO teams(channel,name,coordinator) VALUES (?,?,?)", (CHANNEL, "tools", REVIEWER)
    )
    s._db.execute("INSERT INTO teams(channel,name) VALUES (?,?)", (CHANNEL, "empty"))
    s.join("team-member", "claude", channels=[CHANNEL])
    s.join("visitor", "codex", channels=["other"])
    note = s.post(OBSERVER, r, "@team:tools @lead @visitor")
    assert set(note.recipients) == {COORDINATOR, REVIEWER}
    asked = s.ask(BUILDER, r, "@team:tools", "team route")
    assert set(asked.recipients) == {COORDINATOR, REVIEWER}
    qid = asked.data["question_id"]
    refuses("not_allowed", s.answer, OBSERVER, qid, "No")
    assert s.answer(REVIEWER, qid, "OK").subject == r
    fallback = s.ask(BUILDER, r, "@team:empty", "vacant")
    s._db.execute("UPDATE teams SET coordinator=? WHERE name='empty'", (OBSERVER,))
    refuses("not_allowed", s.answer, OBSERVER, fallback.data["question_id"], "late take")
    assert s.answer(COORDINATOR, fallback.data["question_id"], "OK").subject == r
    refuses("no_team", s.ask, BUILDER, r, "@team:absent", "missing")
    refuses("no_route", s.ask, COORDINATOR, r, "@lead", "self")
    refuses("no_route", s.ask, "visitor", room(s, "other"), "@lead", "nobody")


def test_room_replacement_wait_identifies_room_as_well_as_the_channel(board):
    from dataclasses import asdict
    from agent_board.cli import _event

    r = room(board.store)
    board.store.coordinator_take(REPLACEMENT, CHANNEL, replace=True, expect=f"{COORDINATOR}:1")
    (notice,) = board.store.inbox(COORDINATOR)
    assert notice.subject == r
    assert f"{notice.id} {r} {CHANNEL} " in _event(asdict(notice), short=True)


def test_room_url_dispatches_only_its_typed_subject(http_board, monkeypatch):
    from agent_board import web
    from http.client import HTTPConnection
    from urllib.parse import urlsplit

    address = urlsplit(http_board.origin)

    def get(path, headers):
        with closing(HTTPConnection(address.hostname, address.port, timeout=5)) as client:
            client.request("GET", path, headers=headers)
            response = client.getresponse()
            return response.status, response.read().decode()

    with closing(Store(http_board.database)) as s:
        r = room(s)
    visited = []

    def render(store, subject, task_lists, *, full, before):
        visited.append((subject, full, before))
        return "owner room page"

    monkeypatch.setattr(web, "thread", render)
    headers = http_board.owner_headers()
    assert get(f"/legacy/rooms/{r}", {})[0] == 303
    assert get(f"/legacy/rooms/{r}?full=1", headers) == (200, "owner room page")
    assert get("/legacy/rooms/T1", headers)[0] == 400
    assert visited == [(r, True, None)]


def _join_worker(path, gate, name):
    with closing(Store(path)) as s:
        gate.wait(timeout=MUST_HAPPEN)
        s.join(name, "codex", channels=[CHANNEL])


def test_first_joins_in_separate_processes_allocate_one_room(tmp_path):
    import multiprocessing

    path = tmp_path / "board.db"
    with closing(Store(path)) as s:
        ctx = multiprocessing.get_context("spawn")
        gate = ctx.Barrier(4)
        workers = [ctx.Process(target=_join_worker, args=(path, gate, f"member-{i}")) for i in range(4)]
        try:
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=20)
                assert worker.exitcode == 0
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=2)
        assert s._db.execute("SELECT count(*) FROM agents").fetchone()[0] == 4
        assert s._db.execute("SELECT count(*) FROM threads").fetchone()[0] == 1
        assert room(s) == "R1"


def test_room_discussion_leaves_task_lease_and_checkout_ownership_alone(board):
    s = board.store
    task, claim = board.start()
    r = room(s)
    board.clock.advance(300)
    s.read_thread(BUILDER, r, claim_id=claim.id)
    s.post(BUILDER, r, "Update", claim_id=claim.id)
    asked = s.ask(BUILDER, r, f"@{REVIEWER}", "Question")
    s.answer(REVIEWER, asked.data["question_id"], "Answer")
    assert s.claim_status(BUILDER, task, claim.id).lease_until == claim.lease_until
    another = s.create_task(COORDINATOR, CHANNEL, "Second", builder=BUILDER)
    refuses("worktree_in_use", s.claim, BUILDER, another.task_id, worktree=board.worktree)
    board.clock.advance(301)
    s.read_thread(BUILDER, r)
    s.post(BUILDER, r, "Still here")
    assert s.expire_due() == 1
    assert s.handoff(BUILDER, task).state == "stale"
    assert [e.type for e in s.read_thread(OWNER, r)] == [
        "post",
        "question.ask",
        "question.answer",
        "post",
    ]


def test_thread_kind_is_checked_on_lookup_and_notifications_roll_back(board):
    s = board.store
    task = board.create()
    r = room(s)
    refuses("not_found", s.read_thread, BUILDER, "T" + r[1:])
    refuses("not_found", s.post, BUILDER, "R" + task[1:], "wrong kind")
    before = s.inbox(COORDINATOR)

    def fail(event_id):
        raise RuntimeError("injected")

    s._event_fault = fail
    with pytest.raises(RuntimeError, match="injected"):
        s.ask(BUILDER, r, "@lead", "Question")
    s._event_fault = None
    assert s.inbox(COORDINATOR) == before
    assert s.read_thread(BUILDER, r) == []
    assert s.sidebar_pending([CHANNEL])[CHANNEL][1] == []


def test_room_target_uses_same_ascii_name_validation_as_task_questions(board):
    s = board.store
    s.join("kate", "codex", channels=[CHANNEL])
    refuses("invalid_input", s.ask, BUILDER, room(s), "@Kate", "Name")


def test_sidebar_discovers_empty_rooms_for_selected_channels_in_one_bounded_read(board):
    s = board.store
    other = [f"other-{i}" for i in range(50)]
    for i, channel in enumerate(other):
        s.join(f"member-{i}", "codex", channels=[channel])
    selected = [CHANNEL, *other]
    expected = {channel: room(s, channel) for channel in selected[:50]}
    sql = []
    s._db.set_trace_callback(sql.append)
    try:
        assert s.sidebar_rooms(selected) == expected
    finally:
        s._db.set_trace_callback(None)
    assert sum("FROM threads" in stmt for stmt in sql) == 1
    assert not any("BEGIN IMMEDIATE" in stmt for stmt in sql)
