"""The new facts against the board's own duty list, against each other, and beside a writer."""

import json
import sqlite3
from threading import Event, Thread

from agent_board import health_read, store_docs
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store_presence import oldest_actions
from agent_board.store_threads import AllBoards
from conftest import BUILDER, COORDINATOR, OBSERVER, OWNER, REPLACEMENT, REVIEWER, init_git
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_board_status import HOUR, _hidden_project, _selector, running, status, this_computer  # noqa: F401
from test_health import BOARD, COMMIT, DAY, desk  # noqa: F401
from waits import MUST_HAPPEN

EVERYONE = (BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER)


def _board_list(desk):  # noqa: F811
    """Who owes an action by the list that `who` uses, with the thread of the oldest one."""
    found = oldest_actions(desk.store._db, [(BOARD, agent) for agent in EVERYONE])
    return {agent: items[0].thread_id for (_, agent), items in found.items() if items and items[0].reason == "action"}


def _own_list(desk, *, waiting=True):  # noqa: F811
    """Who owes work by the new reading. `waiting` leaves out what was picked up, as the board's list does."""
    duties, _ = health_read.read_duties(desk.store._db, AllBoards(), BOARD, desk.clock.now())
    return {duty.agent: duty.thread_id for duty in reversed(duties) if not waiting or duty.picked_up_at is None or duty.work == "claim"}


def _reads_the_posts(desk, agent):  # noqa: F811
    rows = desk.store._db.execute("SELECT event_id FROM inbox WHERE agent=? AND acked_at IS NULL", (agent,))
    desk.store.ack(agent, [f"e-{row[0]}" for row in rows.fetchall()])


def test_through_the_life_of_a_task_both_lists_name_the_same_agents(desk):  # noqa: F811
    """At each step the board's own list and the new one agree. Where they differ on purpose, the step says so."""
    store = desk.store
    task = desk.board.create()
    thread = int(task[1:])
    assert _board_list(desk) == _own_list(desk) == {BUILDER: thread}

    request = desk.assignment()
    store.pickup(BUILDER, request)
    # Picked up and not claimed: the board's list forgets it. The new one keeps it.
    assert _board_list(desk) == _own_list(desk) == {}
    assert _own_list(desk, waiting=False) == {BUILDER: thread}

    init_git(desk.board.worktree)
    claim = store.claim(BUILDER, task, worktree=desk.board.worktree)
    assert _board_list(desk) == _own_list(desk) == {}

    question = store.ask(BUILDER, task, OBSERVER, "Which folder?")
    assert _board_list(desk) == _own_list(desk) == {OBSERVER: thread}
    store.answer(OBSERVER, question.data["question_id"], "This one.")
    _reads_the_posts(desk, BUILDER)

    asked = desk.board.question(task, claim)
    _reads_the_posts(desk, COORDINATOR)  # A post that names an agent stands in the board's list. It is no open work.
    assert _own_list(desk) == {}
    answer = store.decision_answer(COORDINATOR, asked.data["decision_id"], "overall")
    assert _board_list(desk) == _own_list(desk) == {BUILDER: thread}
    store.pickup(BUILDER, answer.id)

    review = store.review_request(BUILDER, task, claim.id, COMMIT)
    assert _board_list(desk) == _own_list(desk) == {REVIEWER: thread}
    verdict = store.verdict(REVIEWER, task, COMMIT, "findings", "Fix this.", cause=review.id)
    assert _board_list(desk) == _own_list(desk) == {BUILDER: thread}
    store.ack(BUILDER, [verdict.id])
    assert _board_list(desk) == _own_list(desk) == {}

    desk.later(DAY)
    # The lease ran out. The board's list waits until the next sweep marks the task as stale.
    assert (_board_list(desk), _own_list(desk)) == ({}, {BUILDER: thread})
    store.expire_due()
    assert _board_list(desk) == _own_list(desk) == {BUILDER: thread}


def test_a_document_under_review_is_owed_in_both_lists(desk):  # noqa: F811
    doc = store_docs.create(desk.store, BUILDER, BOARD, "The plan", "Body", "First").data["doc_id"]
    store_docs.request_review(desk.store, BUILDER, doc, 1, REVIEWER)
    assert _board_list(desk) == _own_list(desk) and set(_own_list(desk)) == {REVIEWER}


def test_all_four_places_give_the_same_numbers(status, running, monkeypatch):  # noqa: F811
    """The side list, the projects, the agents and the command, over HTTP, for a project with problems and a quiet one."""
    _hidden_project(running, name="#second")
    for name in ("#quiet", "#large"):
        _hidden_project(running, name=name)
    with sqlite3.connect(running.database) as db:
        db.execute("UPDATE tasks SET state='done' WHERE channel='#quiet'")
    db.close()
    running.create()
    task, claim = running.start()
    running.question(task, claim)
    running.clock.advance(HOUR)
    report = _four_places(status, running)
    assert (report["needs_you"], report["problems"]["count"]) == ({"count": 4, "capped": False}, 3)
    monkeypatch.setattr(health_read, "WORK_LIMIT", 2)
    report = _four_places(status, running)
    assert report["needs_you"]["capped"] and any(project["needs_you"]["capped"] for project in report["projects"])


def _four_places(status, running):  # noqa: F811
    owner = running.owner_headers()
    report = json.loads(status("--json")[1])
    page = running.ok("GET", "/api/v1/boards", headers=owner)
    boards = {row["id"]: row["needs_you"] for row in page["items"]}
    assert {row["id"]: row["needs_you"] for row in report["projects"]} == boards and set(boards) == {CHANNEL, "#second", "#quiet", "#large"}
    whole = running.ok("GET", "/api/v1/lane", headers=owner)["needs_you"]
    assert (whole["count"], whole["capped"], whole["problems"]) == (*report["needs_you"].values(), report["problems"])
    for board, numbers in boards.items():
        name = board.replace("#", "%23")
        lane = running.ok("GET", f"/api/v1/lane?board={name}", headers=owner)["needs_you"]
        # Over the limit of all projects together, the reading of one project can still be complete. It never says less.
        assert {"count": lane["count"], "capped": lane["capped"]} == numbers or (numbers["capped"] and lane["count"] >= numbers["count"]), board
        rows = running.ok("GET", f"/api/v1/presence?board={name}", headers=owner)["items"]
        assert sum(row["needs_you"] is True for row in rows) == lane["unreachable"]["count"], board
        assert any(row["needs_you"] is None for row in rows) <= numbers["capped"], board
    return report


def test_all_four_places_know_that_a_wake_is_for_one_project(status, running, monkeypatch):  # noqa: F811
    """The agent owes work in both projects. The board can start it in one of them only."""
    monkeypatch.setattr(PickupRuntime, "wake_available", property(lambda _: True))
    _hidden_project(running, name="#second")
    running.create()
    with sqlite3.connect(running.database) as db:
        db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,generation_floor,expires_at,channel,repo_id)
               SELECT name,'codex_queue','11111111-2222-3333-4444-5555555589ab','verified',handle,1,1,1,9e9,'#second',? FROM sessions
               WHERE name=?""", ("0" * 32, BUILDER),
        )
    db.close()
    running.clock.advance(HOUR)
    owner = running.owner_headers()
    states = {CHANNEL: "not_reachable", "#second": "no_answer"}
    report = json.loads(status("--json")[1])
    assert {item["board"]: item["state"] for item in report["unreachable"]["items"]} == states
    whole = running.ok("GET", "/api/v1/lane", headers=owner)["needs_you"]["unreachable"]["items"]
    assert {item["board"]: item["state"] for item in whole} == states
    for board, state in states.items():
        name = board.replace("#", "%23")
        lane, = running.ok("GET", f"/api/v1/lane?board={name}", headers=owner)["needs_you"]["unreachable"]["items"]
        row, = [row for row in running.ok("GET", f"/api/v1/presence?board={name}", headers=owner)["items"] if row["name"] == BUILDER]
        assert (lane["state"], row["needs_you"], row["fix"]) == (state, True, lane["fix"])
        assert (row["wake"]["state"] == "verified") == (state == "no_answer")
    assert {row["id"]: row["needs_you"]["count"] for row in running.ok("GET", "/api/v1/boards", headers=owner)["items"]} == {
        CHANNEL: 1, "#second": 1}
    text = status()[1]
    assert f"{BUILDER} has not picked up " in text and f"{BUILDER} was sent " in text


def test_the_answer_for_an_agent_is_the_same_with_and_without_a_foreign_project(running, monkeypatch):  # noqa: F811
    running.create()
    running.clock.advance(HOUR)
    before = running.ok("GET", "/status", as_agent=OBSERVER)
    monkeypatch.setattr(health_read, "WORK_LIMIT", 5)
    for number in range(8):
        _hidden_project(running, name=f"#a{number}")
    assert running.ok("GET", "/status", as_agent=OBSERVER) == before
    assert before["problems"] == {"count": 1, "capped": False}


def test_readers_beside_a_writer_always_see_one_whole_state(running):  # noqa: F811
    """Each write moves a task between two states that both count once. A mixed reading would count none or two."""
    task, claim = running.start()
    running.question(task, claim)
    owner = running.owner_headers()
    terminal = {"Authorization": f"Owner {running.tokens[OWNER]}"}
    stop, wrong, writes = Event(), [], []

    def write():
        db = sqlite3.connect(running.database, timeout=MUST_HAPPEN, isolation_level=None)
        number, turn = int(task[1:]), 0
        while not stop.is_set():
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE decisions SET answer_event_id=? WHERE task_id=?", (None if turn % 2 else 1, number))
            db.execute("UPDATE tasks SET state=? WHERE id=?", ("blocked_owner" if turn % 2 else "passed_review", number))
            db.execute("COMMIT")
            turn += 1
        db.close()
        writes.append(turn)

    def read(path, unix):
        for _ in range(25):
            reply = running.call("GET", path, headers=terminal if unix else owner, unix=unix)
            needs = reply.data.get("needs_you") if reply.status == 200 else None
            if needs is None or needs["count"] != 1:
                wrong.append((path, reply.status, needs))

    writer = Thread(target=write)
    readers = [Thread(target=read, args=args) for args in
               (("/api/v1/lane", False), (f"/api/v1/lane?board={CHANNEL.replace('#', '%23')}", False), ("/owner/status", True))]
    writer.start()
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join(timeout=60)
    stop.set()
    writer.join(timeout=MUST_HAPPEN)
    assert not any(thread.is_alive() for thread in (writer, *readers))
    assert wrong == [] and writes[0] > 10
