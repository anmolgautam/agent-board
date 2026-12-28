"""Responsibility and atomic delivery for the action-aware wait."""

from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from test_store_rooms import room
from waits import MUST_HAPPEN

CHANNEL = "#ctx-fix"
REVIEW_COMMIT = "a" * 40


def test_post_records_only_resolved_member_mentions_and_keeps_replay_identity(board):
    store = board.store
    task = board.create()
    store.join("obs", "codex", channels=[CHANNEL])
    store.join("outsider", "codex", channels=["elsewhere"])
    base = store.post(BUILDER, task, "ordinary")
    assert base.data["mentions"] == []
    text = "@OBSERVER @observer @outsider x@obs @@obs é@obs @obs-long @coordinator"
    event = store.post(BUILDER, task, text, cause=base.id)
    assert event.data["mentions"] == sorted([OBSERVER, COORDINATOR])
    assert REVIEWER in event.recipients and REVIEWER not in event.data["mentions"]
    store.lead_take(REVIEWER, CHANNEL, replace=True, expect=f"{COORDINATOR}:1")
    replay = store.post(BUILDER, task, text, cause=base.id)
    assert replay.id == event.id and replay.data == event.data


def test_room_officer_copies_are_separate_from_resolved_roles(board):
    store = board.store
    store._db.execute("INSERT INTO teams(channel,name,coordinator) VALUES (?,?,?)", (CHANNEL, "tools", REVIEWER))
    target = room(store)
    post = store.post(BUILDER, target, "@team:tools")
    assert COORDINATOR in post.recipients and post.data["mentions"] == [REVIEWER]
    assert store.post(BUILDER, target, "@lead").data["mentions"] == [COORDINATOR]


def ids(store, actor, **kw):
    return [e.id for e in store.pending_actions(actor, **kw)]


def review(board):
    task, claim = board.start()
    return task, claim, board.store.review_request(BUILDER, task, claim.id, REVIEW_COMMIT)


def verdict(store, task, req, result="findings", actor=REVIEWER):
    return store.verdict(actor, task, req.data["commit"], result, "Review", cause=req.id)


def team(store, actor):
    from agent_board.store_roles import team_slot

    slot = team_slot(store._db, CHANNEL, "claude")
    store.team_take(actor, CHANNEL, "claude", replace=True, expect=f"{slot['holder']}:{slot['generation']}")


def test_review_survives_ack_and_pickup_moves_with_reviewer_and_pauses_when_blocked(board):
    s = board.store
    task, claim, req = review(board)
    s.ack_all(REVIEWER)
    assert ids(s, REVIEWER) == [req.id]
    s.pickup(REVIEWER, req.id, commit=REVIEW_COMMIT)
    assert ids(s, REVIEWER) == [req.id]
    d = board.question(task, claim)
    assert ids(s, REVIEWER) == []
    s.decision_answer(COORDINATOR, d.data["decision_id"], "overall")
    s.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    assert not ids(s, REVIEWER)
    assert ids(s, OBSERVER) == [req.id]
    verdict(s, task, req, "pass", actor=OBSERVER)
    assert not ids(s, OBSERVER)


def test_superseded_review_and_current_verdict_end_on_new_request_ack_or_closure(board):
    s = board.store
    task, claim, old = review(board)
    req = s.review_request(BUILDER, task, claim.id, "b" * 40)
    assert ids(s, REVIEWER) == [req.id] and req.id != old.id
    found = verdict(s, task, req)
    assert ids(s, BUILDER) == [found.id]
    req = s.review_request(BUILDER, task, claim.id, "c" * 40)
    assert not ids(s, BUILDER)
    found = verdict(s, task, req)
    assert s.ack(BUILDER, [found.id]) == 1
    assert not ids(s, BUILDER)
    req = s.review_request(BUILDER, task, claim.id, "d" * 40)
    passed = verdict(s, task, req, "pass")
    assert ids(s, BUILDER) == [passed.id] and not ids(s, COORDINATOR)
    s.mark_done(COORDINATOR, task, merged="e" * 40, cause=passed.id)
    assert not ids(s, BUILDER)


def test_document_request_survives_pickup_then_retires_on_update_or_verdict(board):
    from agent_board import store_docs as d

    s = board.store
    doc = d.create(s, BUILDER, CHANNEL, "Doc", "V1", "First").data["doc_id"]
    req = d.request_review(s, BUILDER, doc, 1, REVIEWER)
    s.ack_all(REVIEWER)
    s.pickup(REVIEWER, req.id)
    assert ids(s, REVIEWER) == [req.id]
    d.update(s, BUILDER, doc, "V2", 1, "Edit")
    assert not ids(s, REVIEWER)
    req = d.request_review(s, BUILDER, doc, 2, REVIEWER)
    assert ids(s, REVIEWER) == [req.id]
    d.verdict(s, REVIEWER, doc, 2, "pass", "ok")
    assert not ids(s, REVIEWER)


def test_question_follows_current_role_even_when_original_delivery_acked(board):
    s = board.store
    task, _ = board.start()
    room_id = room(s)
    lead = s.ask(BUILDER, room_id, "@lead", "Lead")
    teamq = s.ask(BUILDER, task, "@team:claude", "Team")
    named = s.ask(BUILDER, task, f"@{REVIEWER}", "Named")
    s.ack_all(COORDINATOR)
    s.pickup(REVIEWER, named.id)
    assert ids(s, COORDINATOR) == [lead.id, teamq.id]
    assert ids(s, REVIEWER) == [named.id]
    team(s, REVIEWER)
    s.lead_take(OBSERVER, CHANNEL, replace=True, expect=f"{COORDINATOR}:1")
    assert ids(s, OBSERVER) == [lead.id]
    assert ids(s, REVIEWER) == [teamq.id, named.id]
    assert not ids(s, COORDINATOR)
    s.answer(BUILDER, named.data["question_id"], "withdraw")
    assert ids(s, REVIEWER) == [teamq.id]
    s.task_cancel(OBSERVER, task, "Close")
    assert not ids(s, REVIEWER)


def test_new_post_mentions_frozen_through_handover_and_clear_on_ack_or_reply(board):
    s = board.store
    task, _ = board.start()
    another = room(s)
    mention = s.post(BUILDER, task, "@coordinator")
    s.lead_take(OBSERVER, CHANNEL, replace=True, expect=f"{COORDINATOR}:1")
    assert ids(s, COORDINATOR) == [mention.id]
    assert not ids(s, OBSERVER)
    s.post(COORDINATOR, another, "different thread")
    assert ids(s, COORDINATOR) == [mention.id]
    s.post(COORDINATOR, task, "respond")
    assert not ids(s, COORDINATOR)
    a = s.post(BUILDER, another, "@lead")
    b = s.post(BUILDER, another, "@lead")
    assert ids(s, OBSERVER) == [a.id, b.id]
    s.ack(OBSERVER, [b.id])
    assert ids(s, OBSERVER) == [a.id]
    s.post(OBSERVER, another, "ok")
    assert not ids(s, OBSERVER)


def test_legacy_tokenizer_exact_boundaries_and_lead_role(board):
    s = board.store
    s.join("obs", "codex", channels=[CHANNEL])
    task, _ = board.start()
    s.post("obs", task, "subscribe")
    a = s.post(BUILDER, task, "@OBSERVER @@obs @obs-long é@obs name@obs")
    b = s.post(BUILDER, task, "@coordinator")
    c = s.post(BUILDER, room(s), "@team:claude")
    s._db.execute("UPDATE events SET data=json_remove(data,'$.mentions') WHERE type='post'")
    assert not ids(s, "obs")
    assert ids(s, OBSERVER) == [a.id]
    assert ids(s, COORDINATOR) == [b.id, c.id]


def test_stale_exact_current_claim_and_loss_to_former_agent(board):
    from conftest import REPLACEMENT

    s = board.store
    task, old = board.start()
    board.clock.advance(600)
    (stale,) = s.pending_actions(BUILDER)
    assert stale.type == "state.stale" and stale.data["claim_id"] == old.id
    s.ack_all(BUILDER)
    assert ids(s, BUILDER) == [stale.id] and not ids(s, COORDINATOR)
    new = s.takeover(REPLACEMENT, task, board.replacement, from_claim=old.id)
    (lost,) = s.pending_actions(BUILDER)
    assert lost.type == "claim.lost" and lost.data["claim_id"] == old.id
    assert not ids(s, REPLACEMENT) and not ids(s, REVIEWER)
    s.ack_all(BUILDER)
    board.clock.advance(600)
    assert not ids(s, BUILDER)
    (stale,) = s.pending_actions(REPLACEMENT)
    assert stale.data["claim_id"] == new.id
    s.task_cancel(COORDINATOR, task, "closed")
    (lost,) = s.pending_actions(REPLACEMENT)
    assert lost.type == "claim.lost"
    s.ack(REPLACEMENT, [lost.id])
    assert not ids(s, REPLACEMENT)


def test_pickup_assignment_targets_named_builder_or_current_team_and_receipt_clears(board):
    s = board.store
    task = board.create()
    (named,) = s.pending_actions(BUILDER)
    assert named.type == "task.create" and named.task_id == task
    s.ack_all(BUILDER)
    assert ids(s, BUILDER) == [named.id]
    s.pickup(BUILDER, named.id)
    assert not ids(s, BUILDER)
    unbound = s.create_task(COORDINATOR, CHANNEL, "Team")
    assert ids(s, COORDINATOR) == [unbound.id]
    team(s, OBSERVER)
    assert ids(s, OBSERVER) == [unbound.id] and not ids(s, COORDINATOR)
    assign = s.task_assign(COORDINATOR, unbound.task_id, builder=BUILDER)
    assert not ids(s, OBSERVER) and ids(s, BUILDER) == [assign.id]
    s._db.execute("UPDATE pickups SET paused_at=10 WHERE request_id=?", (int(assign.id[2:]),))
    assert not ids(s, BUILDER)


def test_decision_priority_claim_team_then_lead_and_related_post_closes(board):
    s = board.store
    task, claim = board.start()
    d = board.question(task, claim)
    answer = s.decision_answer(COORDINATOR, d.data["decision_id"], "overall")
    team(s, OBSERVER)
    s.ack_all(COORDINATOR)
    s.ack_all(BUILDER)
    assert ids(s, BUILDER) == [answer.id] and not ids(s, OBSERVER)
    s._db.execute("DELETE FROM team_members WHERE agent=?", (BUILDER,))
    assert not ids(s, BUILDER) and ids(s, OBSERVER) == [answer.id]
    s._db.execute("DELETE FROM team_members WHERE agent=?", (OBSERVER,))
    assert ids(s, COORDINATOR) == [answer.id]
    s.post(COORDINATOR, task, "received", cause=answer.id)
    assert not ids(s, COORDINATOR)


def test_scopes_apply_to_every_domain_and_before_limit(board):
    s = board.store
    for _ in range(55):
        board.create()
    task, _, req = review(board)
    mention = s.post(BUILDER, task, f"@{REVIEWER}")
    assert ids(s, REVIEWER, limit=1) == [req.id]
    assert ids(s, REVIEWER, channel_ids=[]) == []
    assert ids(s, REVIEWER, channel_ids=["other"]) == []
    assert ids(s, REVIEWER, channel_ids=[CHANNEL, "other"]) == [req.id, mention.id]
    s._db.execute("DELETE FROM team_members WHERE channel=? AND agent=?", (CHANNEL, REVIEWER))
    assert not ids(s, REVIEWER)
    assert len(ids(s, BUILDER, limit=1000)) == 50
    last = s.create_task(COORDINATOR, CHANNEL, "For another", builder=OBSERVER)
    assert ids(s, OBSERVER, limit=1) == [last.id]


def page(s, actor, **kw):
    return [(entry.delivery, entry.event.id) for entry in s.classified_page(actor, **kw).entries]


def test_bare_prioritizes_actions_and_acks_only_the_info_it_returns(board):
    s = board.store
    task, _ = board.start()
    s.ack_all(REVIEWER)
    info = [s.post(BUILDER, task, "update") for _ in range(2)]
    ask = s.ask(BUILDER, task, "@" + REVIEWER, "Which file?")
    mention = s.post(BUILDER, task, "@" + REVIEWER)
    acts = [("action", ask.id), ("action", mention.id)]
    assert page(s, REVIEWER, limit=1) == acts[:1]
    assert page(s, REVIEWER, needs_me=True) == acts
    assert s.inbox(REVIEWER) == [*info, ask, mention]
    assert page(s, REVIEWER, limit=3) == [*acts, ("info", info[0].id)]
    assert s.inbox(REVIEWER) == [info[1], ask, mention]
    assert page(s, REVIEWER) == [*acts, ("info", info[1].id)]
    assert page(s, REVIEWER) == acts
    assert s.ack_all(REVIEWER) == 2
    assert page(s, REVIEWER) == acts[:1]
    assert all(e in s.read_thread(REVIEWER, task) for e in info)


def test_parent_and_nudge_are_info_even_for_open_pickup(board):
    s = board.store
    task, _, req = review(board)
    with s._write() as now:
        s._db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?)", (OBSERVER, int(req.id[2:])))
        s._db.execute("INSERT INTO parent_copies(parent,event_id,for_agent) VALUES (?,?,?)", (OBSERVER, int(req.id[2:]), REVIEWER))
        nudge = s._append(s._task(int(task[1:])), "pickup.nudge", None, now, {"request": req.id}, targets=(REVIEWER, OBSERVER))
    assert not page(s, OBSERVER, needs_me=True)
    assert page(s, OBSERVER) == [("info", req.id), ("info", nudge.id)]
    assert not page(s, OBSERVER)
    assert page(s, REVIEWER, needs_me=True) == [("action", req.id)]
    mixed = page(s, REVIEWER)
    assert mixed[0] == ("action", req.id) and mixed[-1] == ("info", nudge.id)


def test_takeover_verdict_without_original_delivery_can_be_acked(board):
    from conftest import REPLACEMENT

    s = board.store
    task, old, req = review(board)
    found = verdict(s, task, req)
    board.clock.advance(1800)
    s.takeover(REPLACEMENT, task, board.replacement, from_claim=old.id)
    assert not any(e.id == found.id for e in s.inbox(REPLACEMENT))
    assert ids(s, REPLACEMENT) == [found.id]
    (got,) = s.classified_page(REPLACEMENT, needs_me=True).entries
    assert got.delivery == "action" and got.event == found
    assert s.ack(REPLACEMENT, [found.id]) == 1
    assert not page(s, REPLACEMENT, needs_me=True)


def test_hidden_info_is_not_returned_or_consumed(board):
    s = board.store
    task, _ = board.start()
    mention = s.post(BUILDER, task, "@observer")
    s._db.execute("DELETE FROM team_members WHERE agent=?", (OBSERVER,))
    assert not page(s, OBSERVER)
    assert mention in s.inbox(OBSERVER)


def test_page_rollback_includes_ack_and_info_remains_readable(board):
    import sqlite3
    import pytest

    s = board.store
    task, _ = board.start()
    s.ack_all(REVIEWER)
    notes = [s.post(BUILDER, task, "a") for _ in range(2)]
    s._db.execute(f"""CREATE TRIGGER fail_ack BEFORE UPDATE OF acked_at ON inbox
                      WHEN NEW.event_id={int(notes[-1].id[2:])}
                      BEGIN SELECT RAISE(FAIL,'synthetic'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        page(s, REVIEWER)
    assert s.inbox(REVIEWER) == notes


def test_other_connection_rotation_before_writer_keeps_pending_info(board):
    from contextlib import closing
    import pytest
    from agent_board.errors import SessionReplaced
    from agent_board.store import Store

    s = board.store
    proof = s.join("reader", "codex", channels=[CHANNEL])
    task, _ = board.start()
    s.post("reader", task, "subscribe")
    info = s.post(BUILDER, task, "news")
    with closing(Store(board.path, clock=board.clock)) as other, s.authenticated(proof):
        other.resume(proof, "codex")
        with pytest.raises(SessionReplaced):
            s.classified_page("reader", proof=proof)
    assert info in s.inbox("reader")


def test_two_connections_ack_one_delivery_once_and_both_return_the_action(board):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Barrier
    from agent_board.store import Store

    s = board.store
    task, _ = board.start()
    s.ack_all(REVIEWER)
    info = s.post(BUILDER, task, "update")
    ask = s.ask(BUILDER, task, "@" + REVIEWER, "Which file?")
    barrier = Barrier(2)

    def read(store):
        barrier.wait(timeout=MUST_HAPPEN)
        return page(store, REVIEWER)

    with closing(Store(board.path, clock=board.clock)) as other, ThreadPoolExecutor(2) as pool:
        results = list(pool.map(read, [s, other]))
    assert all(p[0] == ("action", ask.id) for p in results)
    assert sum(p.count(("info", info.id)) for p in results) == 1


def _race(board, agent, write):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Event
    from agent_board.store import Store

    inside, attempted = Event(), Event()
    s = board.store

    def trace(query):
        if "visible AS MATERIALIZED" in query and not inside.is_set():
            inside.set()
            attempted.wait(MUST_HAPPEN)

    def race(other):
        assert inside.wait(MUST_HAPPEN)
        other._db.set_trace_callback(lambda q: attempted.set() if q == "BEGIN IMMEDIATE" else None)
        return write(other)

    with closing(Store(board.path, clock=board.clock, busy_timeout=2)) as other, ThreadPoolExecutor(1) as pool:
        future = pool.submit(race, other)
        s._db.set_trace_callback(trace)
        try:
            first = page(s, agent)
        finally:
            s._db.set_trace_callback(None)
        wrote = future.result(timeout=5)
        assert attempted.is_set()
    return first, wrote


def test_answer_racing_wait_preserves_first_page_and_next_read_sees_answer(board):
    s = board.store
    task, _ = board.start()
    ask = s.ask(BUILDER, task, "@" + REVIEWER, "Which?")
    first, answer = _race(board, REVIEWER, lambda o: o.answer(BUILDER, ask.data["question_id"], "resolved"))
    assert first[0] == ("action", ask.id)
    assert not page(s, REVIEWER, needs_me=True)
    assert ("info", answer.id) in page(s, REVIEWER)


def test_reviewer_replacement_racing_wait_moves_duty(board):
    task, _, req = review(board)
    first, _ = _race(board, REVIEWER, lambda o: o.task_assign(COORDINATOR, task, reviewer=OBSERVER))
    assert first[0] == ("action", req.id)
    assert not page(board.store, REVIEWER, needs_me=True)
    assert page(board.store, OBSERVER, needs_me=True) == [("action", req.id)]


def test_large_history_uses_indexes_and_keeps_late_actions(board):
    import re
    from time import perf_counter

    from agent_board import store_actions as a

    s = board.store
    task, _ = board.start()
    s.ack_all(REVIEWER)
    db = s._db
    with s._write():
        db.execute(
            """WITH RECURSIVE gen(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM gen WHERE n<50000)
                      INSERT INTO events(thread_id,type,author,state,created_at,data)
                      SELECT ?, 'post', ?, 'building', 100, '{"text":"progress","mentions":[]}' FROM gen""",
            (int(task[1:]), BUILDER),
        )
        db.execute("INSERT INTO inbox(agent,event_id) SELECT ?,id FROM events WHERE type='post'", (REVIEWER,))
    token = s.post(BUILDER, task, "@" + REVIEWER)
    cases = {
        "room_roles": a._ROOM_ROLES, "pending": a._PENDING, "reported": a._REPORTED, "count_after": a._COUNT_AFTER,
        "info": a._INFO, "handover": a._RECEIPTS, "ack": a._ACK,
    }
    params = {**a._params(s, REVIEWER, None, 50), "ids": "[1]", "remaining": 49, "now": 100, "channel": CHANNEL, "roles": 1, "teams": "[]"}
    for label, statement in cases.items():
        plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + statement, {**params, "reports": "[1]", "after": 0})]
        print(label)
        print("\n".join(dict.fromkeys(row for row in plan if row.startswith(("SEARCH ", "SCAN ")))))
        scans = [row for row in plan if re.search(r"^SCAN (?:i|inbox|events|e|reply|t|p|th|d|q|c|v|task|member)\b", row)]
        assert not scans, scans
        if label == "pending":
            for index in (
                "inbox_unacked",
                "thread_posters",
                "claims_current",
                "tasks_by_channel_state",
                "events_by_thread",
                "docs_status",
                "pickups_one_open",
                "questions_open_by_event",
            ):
                assert any(index in detail for detail in plan)
    start = perf_counter()
    got = page(s, REVIEWER)
    print(f"page ms {(perf_counter() - start) * 1000:.2f}")
    assert got[0] == ("action", token.id)
    assert len(got) == 50 and all(kind == "info" for kind, _ in got[1:])


def test_task_colon_is_punctuation_in_existing_tokenizer(board):
    s = board.store
    task, _ = board.start()
    event = s.post(BUILDER, task, "@coordinator:status?")
    assert event.data["mentions"] == [COORDINATOR]
    assert event.id in ids(s, COORDINATOR)
    s._db.execute("UPDATE events SET data=json_remove(data,'$.mentions') WHERE type='post'")
    assert event.id in ids(s, COORDINATOR)


def test_shown_actions_are_left_out_and_the_page_still_fills_past_them(board):
    s = board.store
    task = board.create()
    s.ack_all(REVIEWER)
    asks = [s.ask(COORDINATOR, task, "@" + REVIEWER, f"Question {n}?") for n in range(3)]
    assert page(s, REVIEWER, needs_me=True) == [("action", ask.id) for ask in asks]
    assert page(s, REVIEWER, needs_me=True, shown=[asks[0].id], limit=2) == [("action", a.id) for a in asks[1:]]
    assert page(s, REVIEWER, shown=[a.id for a in asks]) == []
    assert ids(s, REVIEWER) == [a.id for a in asks]


def test_shown_notice_is_not_delivered_as_info_and_stays_unacked(board):
    s = board.store
    task, _ = board.start()
    s.ack_all(REVIEWER)
    mention = s.post(BUILDER, task, "@" + REVIEWER + " please look")
    note = s.post(BUILDER, task, "progress")
    assert page(s, REVIEWER, shown=[mention.id]) == [("info", note.id)]
    assert s.inbox(REVIEWER) == [mention]
    assert ids(s, REVIEWER) == [mention.id]
    assert page(s, REVIEWER) == [("action", mention.id)]


def test_shown_rejects_malformed_ids_before_any_write(board):
    import pytest
    from agent_board.errors import InvalidInput

    s = board.store
    task, _ = board.start()
    s.ack_all(REVIEWER)
    note = s.post(BUILDER, task, "progress")
    with pytest.raises(InvalidInput):
        s.classified_page(REVIEWER, shown=["T1"])
    with pytest.raises(InvalidInput):
        s.classified_page(REVIEWER, shown=[f"e-{n}" for n in range(1, 502)])
    with pytest.raises(InvalidInput):
        s.wait_page(REVIEWER, shown=[f"e-{n}" for n in range(1, 52)])
    assert s.inbox(REVIEWER) == [note]


def test_store_wait_page_keeps_delivery_list_for_existing_callers(board):
    store = board.store
    task = board.create()
    action = store.ask(COORDINATOR, task, "@" + REVIEWER, "Ready?")
    entries = store.wait_page(REVIEWER, needs_me=True)
    assert [(entry.delivery, entry.event) for entry in entries] == [("action", action)]
    counted = store.classified_page(REVIEWER, needs_me=True, show_once=True)
    assert counted.entries == entries and counted.pending_count == 1
