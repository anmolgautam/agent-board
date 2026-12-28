"""Shared thread behavior for documents and version-bound review obligations."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from agent_board import store_docs as docs
from agent_board import store_pickup_action as pickups
from agent_board.clock import FakeClock
from agent_board.errors import InvalidInput, NotAllowed, StalePickup, UseDocCommand
from agent_board.store import Store
from conftest import BUILDER, REVIEWER
from helpers_server import CHANNEL, http_board
from test_cli import cli
from test_docs_store import make, store
from waits import MUST_HAPPEN


def setup_review(store):
    store._clock = FakeClock(100)
    key = docs.create(store, "bob", "project", "Guide", "Text", "First").subject
    request = docs.request_review(store, "bob", key, 1, "alice")
    return key, request.id


def test_review_pickup_and_wake(store):
    key, request = setup_review(store)
    row, = pickups.open_pickups(store, "alice", "project")
    assert (row.subject, row.request, row.kind, row.target, row.slot) == (key, request, "review", "alice", 0)
    assert not pickups.open_pickups(store, "eve", "other")
    assert not pickups.pickup_due(store).processed
    store._clock.advance(120)
    batch = pickups.pickup_due(store, reserve=lambda db, pickup, stage, target, now: (stage, target))
    assert batch.jobs == (("W", "alice"),)
    assert not pickups.pickup_due(store).processed
    store._clock.advance(480)
    assert pickups.pickup_due(store).nudges == 1
    nudge, = store.inbox("alice", event_types=["pickup.nudge"])
    assert (nudge.subject, nudge.state, nudge.cause) == (key, "in_review", request)
    with pytest.raises(NotAllowed):
        pickups.pickup(store, "bob", request)
    with pytest.raises(InvalidInput):
        pickups.pickup(store, "alice", request, commit="abc1234")
    receipt, original = pickups.pickup_with_request(store, "alice", request)
    assert receipt.subject == original.subject == key
    assert receipt.task_id is original.task_id is None
    assert receipt.cause == request
    assert receipt.data["version"] == 1
    assert not pickups.open_pickups(store, "alice", "project")
    docs.update(store, "bob", key, "New", 1, "Edit")
    assert pickups.pickup(store, "alice", request) == receipt


@pytest.mark.parametrize("finish", ["pass", "findings", "update", "restore"])
def test_finish_review_closes_pickup(store, finish):
    key, first = setup_review(store)
    docs.update(store, "bob", key, "Second", 1, "Edit")
    event = docs.request_review(store, "bob", key, 2, "alice")
    assert [r.request for r in pickups.open_pickups(store, "alice", "project")] == [event.id]
    with pytest.raises(StalePickup):
        pickups.pickup(store, "alice", first)
    if finish == "update":
        docs.update(store, "bob", key, "Third", 2, "Edit")
    elif finish == "restore":
        docs.restore(store, "bob", key, 1, 2)
    else:
        docs.verdict(store, "alice", key, 2, finish, "Review")
    reason = store._db.execute("SELECT closed_reason FROM pickups WHERE request_id=?", (int(event.id[2:]),)).fetchone()[0]
    assert reason == ("picked" if finish in ("pass", "findings") else "superseded")
    assert not pickups.open_pickups(store, "alice", "project")
    store._clock.advance(600)
    assert not pickups.pickup_due(store).processed
    with pytest.raises(StalePickup):
        pickups.pickup(store, "alice", event.id)


def test_review_receipt_and_arming_atomic(store):
    key = make(store)
    store._db.execute("""CREATE TRIGGER no_pickup BEFORE INSERT ON pickups
                         BEGIN SELECT RAISE(ABORT,'cancelled'); END""")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError, match="cancelled"):
        docs.request_review(store, "alice", key, 1, "bob")
    assert docs.read(store, "alice", key).summary.status == "draft"
    assert not store.inbox("bob", event_types=["doc.review.request"])


def test_generic_answer_rejected_and_pending_excluded(store):
    key = make(store)
    event, = store.read_thread("bob", key)
    # Defensive exercise for an imported question linked to a doc thread.
    store._db.execute("""INSERT INTO questions(thread_id,asker,target,question,ask_event_id,route,route_name)
                         VALUES(?,'alice','bob','Why?',?,'agent','bob')""", (int(key[4:]), int(event.id[2:])))
    with pytest.raises(UseDocCommand):
        store.answer("bob", "Q-1", "Response")
    assert store.sidebar_pending(["project"])["project"][1] == []
    assert not store.channel_pending("project")[1]


@pytest.mark.parametrize("listing", ["rooms", "sidebar_tasks", "list_tasks", "overview", "next", "unrouted"])
def test_doc_excluded_from_lists(store, listing):
    store.lead_take("alice", "project")
    store.join("worker", "codex", channels=["project"])
    task = store.create_task("alice", "project", "Task", builder="worker", reviewer="bob")
    methods = {
        "rooms": lambda: store.sidebar_rooms(["project"]),
        "sidebar_tasks": lambda: store.sidebar_tasks(["project"]),
        "list_tasks": lambda: store.list_tasks("alice", "project"),
        "overview": lambda: store.task_overview("alice"),
        "next": lambda: store.task_next("worker"),
        "unrouted": lambda: store.unrouted_tasks("alice", "project"),
    }
    method = methods[listing]
    before = method()
    docs.create(store, "alice", "project", "leads", "body", "First")
    assert method() == before
    assert task


def new_doc(cli, tmp_path):
    path = tmp_path / "doc.md"
    path.write_text("Text")
    return cli.data(BUILDER, "doc", "create", "--board", CHANNEL, "--title", "Title", "--file", str(path), "--reason", "Initial")["subject"]


def test_generic_doc_cli(cli, tmp_path):
    key = new_doc(cli, tmp_path)
    cli.ok(BUILDER, "doc", "comment", key, "--text", "A comment")
    event = cli.data(BUILDER, "doc", "review", "request", key, "--version", "1", "--reviewer", REVIEWER)
    assert f"{key} at v1" in cli.ok(REVIEWER, "pickup", event["id"])
    assert cli.data(REVIEWER, "pickup", event["id"])["results"][0]["receipt"]["subject"] == key
    cli.ok(REVIEWER, "doc", "review", "verdict", key, "--version", "1", "pass", "Reviewed")
    page = cli.data(BUILDER, "read", key, "--all")
    assert [e["type"] for e in page["events"]] == ["doc.create", "doc.comment", "doc.review.request", "pickup", "doc.review.verdict"]
    assert all(e["subject"] == key and e["task_id"] is None for e in page["events"])
    output = cli.ok(BUILDER, "read", key)
    assert "v1" in output and "Initial" in output and "A comment" in output and "pass" in output
    for command in (("post", key, "text"), ("ask", key, f"@{REVIEWER}", "why"), ("answer", key, "thanks")):
        reply = cli.call(BUILDER, *command)
        assert reply.returncode == 3
        assert "use_doc_command" in reply.stderr and "board doc comment" in reply.stderr


def test_comment_mention_wakes_waiter(cli, tmp_path, monkeypatch):
    key = new_doc(cli, tmp_path)
    waiting = Event()
    original = Store.inbox

    def spy(self, actor, **kwargs):
        result = original(self, actor, **kwargs)
        if actor == REVIEWER and not result:
            waiting.set()
        return result

    monkeypatch.setattr(Store, "inbox", spy)
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiter = pool.submit(cli.data, REVIEWER, "wait", "--for-me", "--type", "doc.comment", "--timeout", "5s")
        assert waiting.wait(timeout=MUST_HAPPEN)
        event = cli.data(BUILDER, "doc", "comment", key, "--text", f"@{REVIEWER} comment")
        entry, = waiter.result(timeout=2)["entries"]
    assert entry["subject"] == key and entry["id"] == event["id"]
    assert key in cli.ok(REVIEWER, "wait", "--for-me", "--timeout", "0")


@pytest.mark.parametrize("supersede", [False, True])
def test_doc_review_uses_normal_wake_reservation(store, supersede):
    from agent_board.store_wake import reserve
    from agent_board.store_wake_delivery import begin_reminder
    from test_store_wake import _verify

    store._clock = FakeClock(1000)
    store.join("ada", "claude", channels=["project"])
    store.lead_take("ada", "project")
    store._db.execute("INSERT INTO board_control(singleton,channel) VALUES(1,'project')")
    reviewer = store.join("rex", "codex", channels=["project"])
    _verify(store, reviewer, now=store._clock.now())
    key = docs.create(store, "ada", "project", "Title", "Text", "Initial").subject
    docs.comment(store, "ada", key, "@rex notice")
    store._clock.advance(120)
    assert not pickups.pickup_due(store, reserve=reserve).processed
    request = docs.request_review(store, "ada", key, 1, "rex")
    store._clock.advance(120)
    job, = pickups.pickup_due(store, reserve=reserve).jobs
    assert (job.agent, job.stage) == ("rex", "W")
    if supersede:
        docs.update(store, "ada", key, "Next", 1, "Change")
    with store._write() as now:
        delivery = begin_reminder(store._db, job, now)
    if supersede:
        assert delivery is None
    else:
        assert delivery.event_number == int(request.id[2:])


def test_document_visibility_uses_current_membership(store):
    from agent_board.errors import NotFound
    key = make(store)
    store._db.execute("DELETE FROM team_members WHERE agent='bob' AND channel='project'")
    assert docs.list_docs(store, "bob") == []
    with pytest.raises(NotAllowed):
        docs.list_docs(store, "bob", board="project")
    with pytest.raises(NotFound):
        docs.read(store, "bob", key)
    with pytest.raises(NotAllowed):
        docs.request_review(store, "alice", key, 1, "bob")


@pytest.mark.parametrize("path", ["pending", "lead_handover"])
def test_legacy_question_projections_skip_doc_rows(store, path):
    from agent_board.store_roles import handover
    from agent_board.store_threads import AllBoards
    from agent_board.web_api.boards import read_pending

    key = make(store)
    eid, = store.read_thread("bob", key)
    room = store.sidebar_rooms(["project"])["project"]
    store.lead_take("alice", "project")
    legitimate = store.ask("bob", room, "@lead", "Room question")
    # A historical/imported question may have a doc parent even though D1 never writes one.
    store._db.execute("""INSERT INTO questions(thread_id,asker,target,question,ask_event_id,route)
                         VALUES(?,'alice','lead','Imported question',?,'lead')""", (int(key[4:]), int(eid.id[2:])))
    if path == "pending":
        items = read_pending(store._db, AllBoards(), board="project", before=None, limit=50)
        assert [(p.event_id, p.thread_id) for p in items] == [(legitimate.id, room)]
    else:
        with store._write():
            handover(store._db, "bob", "project", None)
        subjects = {item.id: item.subject for item in store.inbox("bob")}
        assert subjects.get(legitimate.id) == room
        assert eid.id not in subjects
