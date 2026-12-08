"""Test the frozen, channel-scoped presence projections in temporary stores."""

from dataclasses import FrozenInstanceError, asdict
import json
from time import perf_counter

import pytest

from agent_board.errors import NotAllowed
from agent_board.store_identity import ensure_channel
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER, legacy_channels
from helpers_server import CHANNEL


@pytest.fixture
def presence():
    from agent_board import store_presence
    return store_presence


def _agent(page, name):
    return next(row for row in page.agents if row.name == name)


def _who(presence, board, actor=BUILDER, channel=CHANNEL, **kwargs):
    with board.store._read() as now:
        return presence.who(board.store._db, actor, channel, now=now, **kwargs)


def _queries(board):
    statements = []
    board.store._db.set_trace_callback(statements.append)
    return statements


def _read_statements(statements):
    return [sql for statement in statements if (sql := statement.strip()).startswith(("SELECT", "WITH"))]


def test_membership_is_checked_before_loading_rows(presence, board):
    board.store.join("outsider", "codex", channels=["other"])
    statements = _queries(board)
    try:
        with pytest.raises(NotAllowed):
            _who(presence, board, actor="outsider")
    finally:
        board.store._db.set_trace_callback(None)
    reads = _read_statements(statements)
    assert len(reads) == 1 and "team_members" in reads[0]


@pytest.mark.parametrize("add_members, count", [(0, 5), (45, 50)])
def test_page_queries_are_bounded_and_read_only(presence, board, add_members, count):
    for index in range(add_members):
        board.store.join(f"a{index:02}", "codex", channels=[CHANNEL], team="claude")
    old_changes = board.store._db.total_changes
    statements = _queries(board)
    try:
        page = _who(presence, board)
    finally:
        board.store._db.set_trace_callback(None)
    assert len(page.agents) == count
    reads = _read_statements(statements)
    assert len(reads) == 6
    member_plan = [row[3] for row in board.store._db.execute("EXPLAIN QUERY PLAN " + reads[1])]
    assert any("team_members" in detail and "channel=? AND agent<?" in detail for detail in member_plan)
    assert not any(sql.lstrip().startswith(("INSERT", "UPDATE", "DELETE")) for sql in statements)
    assert board.store._db.total_changes == old_changes
    assert page.lead.holder == COORDINATOR
    assert any(slot.holder == COORDINATOR and slot.team == "claude" for slot in page.coordinators)


def test_cursor_returns_next_lower_page_in_ascending_order(presence, board):
    for index in range(46):
        board.store.join(f"a{index:02}", "codex", channels=[CHANNEL], team="claude")

    page = _who(presence, board)
    assert len(page.agents) == 50 and page.next_before == page.agents[0].name == "a01"
    lower = _who(presence, board, before="A01")
    assert [agent.name for agent in lower.agents] == ["a00"]
    assert lower.next_before is None


def test_owner_batch_pages_are_independent_and_include_empty_channels(presence, board):
    board.store.join("other-person", "codex", channels=["other"])
    with board.store._write():
        ensure_channel(board.store._db, "empty")
    statements = _queries(board)
    try:
        with board.store._read() as now:
            pages = presence.who_owner(board.store._db, [CHANNEL, "other", "empty", "missing"], per_channel=2, now=now)
    finally:
        board.store._db.set_trace_callback(None)

    assert set(pages) == {CHANNEL, "other", "empty"}
    assert len(pages[CHANNEL].agents) == 2 and pages[CHANNEL].next_before
    assert [member.name for member in pages["other"].agents] == ["other-person"]
    assert pages["empty"].agents == ()
    assert len(_read_statements(statements)) == 7


def test_persisted_status_and_privacy(presence, board):
    task, _ = board.start()
    board.question(task, board.store.claim_check(BUILDER, task, "c-1"))
    with board.store._write():
        board.store._db.execute("UPDATE sessions SET last_seen=100 WHERE name=?", (BUILDER,))
        board.store._db.execute("UPDATE sessions SET last_seen=NULL WHERE name=?", (REVIEWER,))
        board.store._db.execute("UPDATE sessions SET ended_at=110 WHERE name=?", (REPLACEMENT,))
        board.store._db.execute("DELETE FROM sessions WHERE name=?", (OBSERVER,))

    board.clock.advance(600)
    page = _who(presence, board)
    assert _agent(page, BUILDER).status == "active"
    board.clock.advance(1)
    page = _who(presence, board)
    assert _agent(page, BUILDER).status == "quiet"
    assert _agent(page, REVIEWER).status == "not seen"
    assert _agent(page, REPLACEMENT).session == "ended"
    assert _agent(page, REPLACEMENT).ended_at == 110
    assert _agent(page, OBSERVER).session == "none"
    assert asdict(_agent(page, BUILDER).pickup) == {
        "source": "w2", "open": 0, "oldest_request": None, "oldest_waited_s": None, "capped": False,
    }
    serialized = json.dumps(asdict(page))
    private = board.store._db.execute("SELECT handle,secret_hash FROM sessions WHERE name=?", (BUILDER,)).fetchone()
    for forbidden in (*private, str(board.worktree), "per tool or overall?", "capacity", "last_pickup"):
        assert forbidden not in serialized
    with pytest.raises(FrozenInstanceError):
        page.channel = "other"


def test_claims_are_scoped_and_done_and_expired_claims_are_read_only(presence, board):
    live, _ = board.start()
    done, _ = board.start()
    with board.store._write():
        board.store._db.execute("UPDATE tasks SET state='done' WHERE id=?", (int(done[1:]),))
    board.clock.advance(601)
    changes = board.store._db.total_changes

    page = _who(presence, board)
    claim, = _agent(page, BUILDER).claims
    assert (claim.task, claim.state) == (live, "stale")
    assert board.store._db.total_changes == changes


def _insert_inbox_events(board, subject, actor, count, *, first_at=100):
    event_ids = []
    for offset in range(count):
        event = board.store._db.execute(
            "INSERT INTO events(thread_id,type,state,created_at,data) VALUES (?,'post','ready',?,'{}')",
            (int(subject[1:]), first_at + offset),
        ).lastrowid
        board.store._db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?)", (actor, event))
        event_ids.append(f"e-{event}")
    return event_ids


def test_foreign_deliveries_and_role_data_do_not_affect_presence(presence, board):
    store = board.store
    other = "other"
    for member in (COORDINATOR, BUILDER, REVIEWER):
        legacy_channels(store, member, [CHANNEL, other], team="claude")
    store.coordinator_take(COORDINATOR, other)
    store.join("other-parent", "codex", channels=[other], team="claude")
    store.join("local-helper", "codex", channels=[CHANNEL], team="claude")
    foreign = store.create_task(COORDINATOR, other, "Foreign title", builder=BUILDER, reviewer=REVIEWER)
    claim = store.claim(BUILDER, foreign.task_id, worktree=board.replacement)
    store.review_request(BUILDER, foreign.task_id, claim.id, "abcdef0")
    with store._write():
        store._db.execute("UPDATE agents SET joined_by='other-parent' WHERE name='local-helper'")
        _insert_inbox_events(board, foreign.task_id, BUILDER, 550)
    before = _who(presence, board)
    assert _agent(before, BUILDER).unread.count == 0 and not _agent(before, BUILDER).unread.capped
    assert not _agent(before, BUILDER).claims and not _agent(before, REVIEWER).reviews_owed
    helper = _agent(before, "local-helper")
    assert helper.helper_of is None and "helper" in helper.roles

    local, local_claim = board.start()
    request = store.review_request(BUILDER, local, local_claim.id, "abcdef1")
    with store._write():
        matching = _insert_inbox_events(board, local, BUILDER, 48, first_at=200)
    current = _who(presence, board)
    unread = _agent(current, BUILDER).unread
    assert unread.count == 49 and not unread.capped
    assert unread.oldest_at == 100 and unread.oldest_event != matching[0]
    assert [claim.task for claim in _agent(current, BUILDER).claims] == [local]
    owed, = _agent(current, REVIEWER).reviews_owed
    assert (owed.task, owed.request_event, owed.picked_up) == (local, request.id, False)
    with store._write():
        _insert_inbox_events(board, local, BUILDER, 1)
    unread_at_cap = _agent(_who(presence, board), BUILDER).unread
    assert unread_at_cap.count == 50 and not unread_at_cap.capped
    with store._write():
        _insert_inbox_events(board, local, BUILDER, 1)
    above_cap = _agent(_who(presence, board), BUILDER).unread
    assert above_cap.count == 50 and above_cap.capped
    assert (unread_at_cap.oldest_event, unread_at_cap.oldest_at) == (unread.oldest_event, unread.oldest_at)


def test_500_matching_unreads_with_5000_done_tasks(presence, board):
    task, _ = board.start()
    with board.store._write():
        db = board.store._db
        for number in range(1000, 6000):
            db.execute("INSERT INTO threads(id,channel,kind) VALUES (?,?,'task')", (number, CHANNEL))
            db.execute("INSERT INTO tasks(id,channel,state,owned_files) VALUES (?,?,'done','[]')", (number, CHANNEL))
            db.execute("INSERT INTO claims(task_id,agent,worktree) VALUES (?,?,?)", (number, BUILDER, str(board.worktree)))
        _insert_inbox_events(board, task, BUILDER, 500)
    before = perf_counter()
    page = _who(presence, board)
    elapsed = perf_counter() - before
    row = _agent(page, BUILDER)
    assert not row.claims_more and [claim.task for claim in row.claims] == [task]
    assert row.unread.count == 50 and row.unread.capped
    print(f"Sparse presence read: {elapsed * 1000:.2f} ms")


def test_claim_and_review_caps_preserve_channel_local_order(presence, board):
    expected = []
    for _ in range(6):
        task, claim = board.start()
        review = board.store.review_request(BUILDER, task, claim.id, "abcdef0")
        expected.append((task, review.id))

    page = _who(presence, board)
    builder = _agent(page, BUILDER)
    assert builder.claims_more
    assert [claim.task for claim in builder.claims] == [task for task, _ in expected[:5]]
    assert [(review.task, review.request_event) for review in _agent(page, REVIEWER).reviews_owed] == expected[:5]


def test_reviews_scan_the_large_channel_once_for_a_wide_page(presence, board):
    task, claim = board.start()
    request = board.store.review_request(BUILDER, task, claim.id, "abcdef0")
    member_names = [REVIEWER, *(f"extra-{i}" for i in range(49))]
    db = board.store._db
    with board.store._write():
        db.execute("""
            INSERT INTO threads(id,channel,kind)
            SELECT value,?,'task' FROM json_each(?)
        """, (CHANNEL, json.dumps(list(range(1000, 51000)))))
        db.execute("""
            INSERT INTO tasks(id,channel,state,owned_files)
            SELECT id,channel,'done','[]' FROM threads WHERE id>=1000
        """)

    def measure(members):
        vm_steps = 0

        def count_steps():
            nonlocal vm_steps
            vm_steps += 1000
            return 0

        db.set_progress_handler(count_steps, 1000)
        begin = perf_counter()
        try:
            reviews = presence._reviews(db, json.dumps([(CHANNEL, member) for member in members]))
        finally:
            db.set_progress_handler(None, 0)
        owed, = reviews[CHANNEL, REVIEWER]
        assert (owed.task, owed.request_event) == (task, request.id)
        return vm_steps, (perf_counter() - begin) * 1000

    narrow_steps, narrow_ms = measure([REVIEWER])
    wide_steps, wide_ms = measure(member_names)
    assert 0 < narrow_steps <= wide_steps < 2 * narrow_steps
    print(f"50k done reviews: 1 projected reviewer {narrow_ms:.2f} ms/{narrow_steps} steps; "
          f"50 reviewers {wide_ms:.2f} ms/{wide_steps} steps")


def test_foreign_unread_scan_cost_keeps_foreign_rows_out_of_output(presence, board):
    store = board.store
    other = "other"
    ensure_channel(store._db, other)
    other_thread = store._db.execute("SELECT id FROM threads WHERE channel=? AND kind='room'", (other,)).fetchone()[0]
    with store._write():
        store._db.execute("""
            WITH RECURSIVE numbers(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM numbers WHERE n<100000)
            INSERT INTO events(thread_id,type,state,created_at,data)
            SELECT ?,'post','ready',n,'{}' FROM numbers
        """, (other_thread,))
        store._db.execute(
            "INSERT INTO inbox(agent,event_id) SELECT ?,id FROM events WHERE thread_id=?",
            (BUILDER, other_thread),
        )
    begin = perf_counter()
    projected = _who(presence, board)
    elapsed = (perf_counter() - begin) * 1000
    unread = _agent(projected, BUILDER).unread
    assert (unread.count, unread.capped, unread.oldest_event, unread.oldest_at) == (0, False, None, None)
    print(f"Presence with 100k foreign inbox rows: {elapsed:.2f} ms")


def _listening(presence, board, *, waits=None, recent=None, mono=1000.0, started=0.0, actor=BUILDER, **kwargs):
    activity = presence.PresenceActivity({}, waits or {}, recent or {}, mono, started)
    return _who(presence, board, actor=actor, activity=activity, **kwargs)


def _pend_for_lead(board):
    task, claim = board.start()
    return board.question(task, claim)


def _episode(handle, ended_mono):
    from agent_board.presence import WaitEpisode
    return WaitEpisode(handle, ended_mono, 0.0)


def _handle(board, name):
    return board.store._db.execute("SELECT handle FROM sessions WHERE name=?", (name,)).fetchone()[0]


@pytest.mark.parametrize(("idle", "shown"), [(599, False), (600, True), (601, True)])
def test_pending_agent_without_wait_is_not_listening_at_the_threshold(presence, board, idle, shown):
    _pend_for_lead(board)
    board.clock.advance(700)
    recent = {COORDINATOR: _episode(_handle(board, COORDINATOR), 1000 - idle)}
    row = _agent(_listening(presence, board, recent=recent), COORDINATOR)
    assert (row.not_listening is not None) is shown
    if shown:
        assert row.not_listening.idle_seconds == idle
        assert row.not_listening.oldest_event == "e-3"
        assert row.not_listening.oldest_task is not None
        assert row.not_listening.oldest_at == 100.0


def test_open_wait_is_never_not_listening(presence, board):
    from agent_board.presence import WaitTicket
    _pend_for_lead(board)
    handle = _handle(board, COORDINATOR)
    recent = {COORDINATOR: _episode(handle, 0)}
    for ticket in (WaitTicket(handle), WaitTicket(handle, blocked_since=5.0)):
        row = _agent(_listening(presence, board, waits={COORDINATOR: ticket}, recent=recent), COORDINATOR)
        assert row.not_listening is None


def test_agent_without_pending_actions_is_not_flagged(presence, board):
    recent = {BUILDER: _episode(_handle(board, BUILDER), 0)}
    assert _agent(_listening(presence, board, recent=recent), BUILDER).not_listening is None


def test_unobserved_wait_counts_from_the_later_of_server_start_and_oldest_action(presence, board):
    _pend_for_lead(board)  # oldest pending event is stamped at wall time 100
    assert _agent(_listening(presence, board, started=0.0), COORDINATOR).not_listening is None
    board.clock.advance(600)
    row = _agent(_listening(presence, board, started=0.0), COORDINATOR)
    assert row.not_listening is not None and row.not_listening.idle_seconds == 600
    assert _agent(_listening(presence, board, started=250.0), COORDINATOR).not_listening is None


def test_no_activity_or_ended_session_is_never_flagged(presence, board):
    _pend_for_lead(board)
    board.clock.advance(5000)
    assert _agent(_who(presence, board), COORDINATOR).not_listening is None
    with board.store._write():
        board.store._db.execute("UPDATE sessions SET ended_at=110 WHERE name=?", (COORDINATOR,))
    assert _agent(_listening(presence, board, started=0.0), COORDINATOR).not_listening is None


def test_helper_is_flagged_like_any_agent_and_exposes_its_parent(presence, board):
    board.store.join("claude-helper", "claude", channels=[CHANNEL], team="claude")
    with board.store._write():
        board.store._db.execute("UPDATE agents SET joined_by=? WHERE name='claude-helper'", (BUILDER,))
    task = board.create()
    board.store.post(COORDINATOR, task, "@claude-helper please look")
    board.clock.advance(700)
    row = _agent(_listening(presence, board, started=0.0), "claude-helper")
    assert row.helper_of == BUILDER and row.not_listening is not None


def test_owner_batch_flags_per_channel(presence, board):
    _pend_for_lead(board)
    board.clock.advance(700)
    activity = presence.PresenceActivity({}, {}, {}, 1000.0, 0.0)
    with board.store._read() as now:
        pages = presence.who_owner(board.store._db, [CHANNEL], now=now, activity=activity)
    assert _agent(pages[CHANNEL], COORDINATOR).not_listening is not None


def test_threshold_is_configurable(presence, board):
    _pend_for_lead(board)
    board.clock.advance(700)
    recent = {COORDINATOR: _episode(_handle(board, COORDINATOR), 1000 - 120)}
    activity = presence.PresenceActivity({}, {}, recent, 1000.0, 0.0)
    with board.store._read() as now:
        page = presence.who(board.store._db, BUILDER, CHANNEL, now=now, activity=activity, not_listening_after_seconds=60)
    assert _agent(page, COORDINATOR).not_listening is not None


def test_fresh_action_is_not_flagged_even_after_a_long_gap_since_the_last_wait(presence, board):
    _pend_for_lead(board)  # oldest pending action stamped at wall time 100
    recent = {COORDINATOR: _episode(_handle(board, COORDINATOR), 1000 - 1200)}
    board.clock.advance(60)
    assert _agent(_listening(presence, board, recent=recent), COORDINATOR).not_listening is None
    board.clock.advance(600)
    row = _agent(_listening(presence, board, recent=recent), COORDINATOR)
    assert row.not_listening is not None and row.not_listening.idle_seconds == 660


def test_default_threshold_comes_from_the_board_policy(presence, board, monkeypatch):
    from dataclasses import replace as _replace
    real = presence.resolve_board_policy
    monkeypatch.setattr(presence, "resolve_board_policy", lambda context: _replace(real(context), not_listening_after_seconds=60))
    _pend_for_lead(board)
    board.clock.advance(700)
    recent = {COORDINATOR: _episode(_handle(board, COORDINATOR), 1000 - 120)}
    assert _agent(_listening(presence, board, recent=recent), COORDINATOR).not_listening is not None
    activity = presence.PresenceActivity({}, {}, recent, 1000.0, 0.0)
    with board.store._read() as now:
        pages = presence.who_owner(board.store._db, [CHANNEL], now=now, activity=activity)
    assert _agent(pages[CHANNEL], COORDINATOR).not_listening is not None


def _mention_all(board, names):
    task = board.create()
    for start in range(0, len(names), 10):
        board.store.post(COORDINATOR, task, " ".join(f"@{name}" for name in names[start:start + 10]))


def _assert_oldest_matches_per_agent(presence, store):
    from agent_board import store_actions
    db = store._db
    pairs = [tuple(row) for row in db.execute("SELECT channel, agent FROM team_members")]
    grouped = {
        pair: f"e-{oldest.id}" for pair, found in presence.oldest_actions(db, pairs).items()
        for oldest in found if oldest.reason == "action"
    }
    store_actions.install(db)
    for channel, agent in pairs:
        single = store_actions._actions(db, {
            "actor": agent, "channels": json.dumps([channel]), "size": 1, "include_answered": 0,
        })
        assert grouped.get((channel, agent)) == (f"e-{single[0]}" if single else None), (channel, agent)
    channels = sorted({channel for channel, _ in pairs})
    now = store._clock.now()
    activity = presence.PresenceActivity({}, {}, {}, 0.0, now)
    flagged = presence._flag_channels(db, channels, now, 0, activity)
    assert {(channel, name): alert.oldest_event for channel, agents in flagged.items()
            for name, alert in agents.items()} == grouped
    return grouped


def test_oldest_actions_match_the_per_agent_query(presence, board):
    _pend_for_lead(board)
    board.store.post(COORDINATOR, board.create(), f"@{BUILDER} look")
    grouped = _assert_oldest_matches_per_agent(presence, board.store)
    assert (CHANNEL, BUILDER) in grouped and (CHANNEL, COORDINATOR) in grouped


_DUTY_SCENARIOS = [
    "test_review_survives_ack_and_pickup_moves_with_reviewer_and_pauses_when_blocked",
    "test_superseded_review_and_current_verdict_end_on_new_request_ack_or_closure",
    "test_document_request_survives_pickup_then_retires_on_update_or_verdict",
    "test_question_follows_current_role_even_when_original_delivery_acked",
    "test_new_post_mentions_frozen_through_handover_and_clear_on_ack_or_reply",
    "test_legacy_tokenizer_exact_boundaries_and_lead_role",
    "test_stale_exact_current_claim_and_loss_to_former_agent",
    "test_pickup_assignment_targets_named_builder_or_current_team_and_receipt_clears",
    "test_decision_priority_claim_team_then_lead_and_related_post_closes",
    "test_scopes_apply_to_every_domain_and_before_limit",
    "test_takeover_verdict_without_original_delivery_can_be_acked",
]


@pytest.mark.parametrize("scenario", _DUTY_SCENARIOS)
def test_oldest_actions_match_the_per_agent_query_through_every_duty_scenario(presence, board, monkeypatch, scenario):
    """Replay the pending-action scenarios and compare both queries for every member at each check."""
    import test_wait_actions
    checks = []
    original = test_wait_actions.ids

    def checked(store, actor, **kwargs):
        checks.append(_assert_oldest_matches_per_agent(presence, store))
        return original(store, actor, **kwargs)

    monkeypatch.setattr(test_wait_actions, "ids", checked)
    getattr(test_wait_actions, scenario)(board)
    assert checks and any(checks)


def test_fifty_agent_page_flags_with_a_fixed_statement_count(presence, board):
    names = [f"a{index:02}" for index in range(46)]
    for name in names:
        board.store.join(name, "codex", channels=[CHANNEL], team="claude")
    _mention_all(board, names)
    board.clock.advance(700)
    statements = _queries(board)
    try:
        page = _listening(presence, board, started=0.0)
    finally:
        board.store._db.set_trace_callback(None)
    assert len(page.agents) == 50
    flagged = [row for row in page.agents if row.not_listening is not None]
    assert len(flagged) >= 46
    reads = _read_statements(statements)
    assert len(reads) <= 7
    assert not any(sql.lstrip().startswith(("INSERT", "UPDATE", "DELETE")) for sql in statements)


def test_alerts_are_bounded_and_independent_of_roster_paging(presence, board):
    for index in range(46):
        board.store.join(f"a{index:02}", "codex", channels=[CHANNEL], team="claude")
    board.store.post(COORDINATOR, board.create(), "@a00 please look")  # a00 sorts outside the first roster page
    board.clock.advance(700)
    page = _listening(presence, board, started=0.0, before="a01")
    assert [agent.name for agent in page.agents] == ["a00"]
    assert "a00" in [alert.name for alert in page.alerts]
    _mention_all(board, [f"a{index:02}" for index in range(1, 11)])
    board.clock.advance(700)
    page = _listening(presence, board, started=0.0)
    assert len(page.alerts) == 5 and page.alerts_more >= 5


def _flood_other_board(board, count=10_000):
    """Open `count` questions, each with an open pickup, on a board none of the page's agents belong to."""
    from test_store_rooms import room
    store = board.store
    store.join("other-asker", "codex", channels=["other"])
    store.join("other-target", "codex", channels=["other"])
    seed = store.ask("other-asker", room(store, "other"), "@other-target", "Which one?")
    seed_id = int(seed.id[2:])
    with store._write():
        db = store._db
        first = db.execute("SELECT max(id) FROM events").fetchone()[0] + 1
        db.execute(
            """WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<:count)
               INSERT INTO events(thread_id,type,author,state,created_at,data)
               SELECT thread_id,type,author,state,created_at,data FROM events, n WHERE events.id=:seed""",
            {"count": count, "seed": seed_id},
        )
        db.execute(
            """INSERT INTO questions(thread_id,asker,target,question,ask_event_id,route,route_name)
               SELECT q.thread_id,q.asker,q.target,q.question,e.id,q.route,q.route_name
               FROM questions q JOIN events e ON e.id>=:first WHERE q.ask_event_id=:seed""",
            {"first": first, "seed": seed_id},
        )
        db.execute(
            """INSERT INTO pickups(request_id,thread_id,kind,slot,key,target,armed_at)
               SELECT e.id,e.thread_id,'assignment',0,'A-'||e.id,'other-target',e.created_at
               FROM events e WHERE e.id>=:first""",
            {"first": first},
        )
    open_questions = store._db.execute("SELECT count(*) FROM questions WHERE answer_event_id IS NULL").fetchone()[0]
    assert open_questions > count


def _vm_steps(db, read):
    ticks = [0]

    def tick():
        ticks[0] += 1
        return 0

    db.set_progress_handler(tick, 1000)
    try:
        started = perf_counter()
        result = read()
        elapsed = (perf_counter() - started) * 1000
    finally:
        db.set_progress_handler(None, 0)
    return result, ticks[0] * 1000, elapsed


def _alert_cost(presence, board):
    """VM steps and ms the not-listening lookup adds to a 50-agent page (page with activity minus without)."""
    page, with_steps, with_ms = _vm_steps(board.store._db, lambda: _listening(presence, board, started=0.0))
    _, without_steps, without_ms = _vm_steps(board.store._db, lambda: _who(presence, board))
    return page, with_steps - without_steps, with_ms - without_ms


def test_open_duties_on_an_unrelated_board_leave_the_page_cost_flat(presence, board):
    names = [f"a{index:02}" for index in range(46)]
    for name in names:
        board.store.join(name, "codex", channels=[CHANNEL], team="claude")
    _mention_all(board, names)
    board.clock.advance(700)
    page, quiet_steps, quiet_ms = _alert_cost(presence, board)
    assert len([row for row in page.agents if row.not_listening is not None]) >= 46
    _flood_other_board(board)
    page, flooded_steps, flooded_ms = _alert_cost(presence, board)
    assert len([row for row in page.agents if row.not_listening is not None]) >= 46
    print(f"Not-listening lookup for 50 idle agents: {quiet_steps} VM steps {quiet_ms:.1f} ms; "
          f"with 10k foreign duties: {flooded_steps} VM steps {flooded_ms:.1f} ms")
    assert flooded_steps <= quiet_steps + 20_000


@pytest.mark.parametrize("scope", ["page", "channel"])
def test_duty_query_plan_is_channel_scoped(presence, board, scope):
    from agent_board import store_actions
    store_actions.install(board.store._db)
    if scope == "page":
        sql, params = presence._oldest_actions_statement([(CHANNEL, BUILDER)])
    else:
        sql, params = presence._CHANNEL_ACTIONS, {
            "channels": json.dumps([CHANNEL]), "listening": json.dumps([[BUILDER, "abc"]]), "include_answered": 0,
            "inbox_cap": presence._UNREAD_MATCH_LIMIT,
        }
    plan = [row[3] for row in board.store._db.execute("EXPLAIN QUERY PLAN " + sql, params)]
    print("\n".join(plan))
    assert not any("questions_open_by_event" in detail or "pickups_one_open" in detail for detail in plan)
    assert any("USING INDEX questions_open (thread_id=?" in detail for detail in plan)
    assert any("USING INDEX pickups_open_thread (thread_id=?" in detail for detail in plan)
    inbox = [detail for detail in plan if "USING INDEX inbox_unacked" in detail]
    # The per-recipient cutoff (the cap-th row, LIMIT 1 OFFSET cap - 1) and the scan bounded by it.
    assert inbox == ["SEARCH i USING INDEX inbox_unacked (agent=?)",
                     "SEARCH i USING INDEX inbox_unacked (agent=? AND event_id<?)"]
    assert plan[plan.index("SCAN w") + 1] == inbox[1]  # w is inbox_window, one row per recipient
    if scope == "channel":
        assert any("one_live_session (name=?)" in detail for detail in plan)
        assert any("sqlite_autoindex_team_members_1 (channel=? AND agent=?)" in detail for detail in plan)
    ctes = {"cand", "chans", "listening", "recipients", "task_review", "doc_review", "routed",
            "current_verdict", "stale", "duties", "inbox_window", "scanned", "notices", "duty", "oldest", "picked", "r", "s", "w"}
    scans = [detail.split()[1] for detail in plan if detail.startswith("SCAN") and "VIRTUAL TABLE" not in detail]
    assert set(scans) <= ctes


def test_every_displayed_row_is_evaluated_past_a_hundred_longer_idle_agents(presence, board):
    from agent_board.presence import WaitEpisode
    names = [f"b{index:03}" for index in range(100)]
    for name in names:
        board.store.join(name, "codex", channels=[CHANNEL], team="claude")
    board.store.join("zz-late", "codex", channels=[CHANNEL], team="claude")
    board.store.post(COORDINATOR, board.create(), "@zz-late please look")
    board.clock.advance(700)
    handles = dict(board.store._db.execute("SELECT name, handle FROM sessions WHERE ended_at IS NULL").fetchall())
    recent = {name: WaitEpisode(handle, 1000.0, 0.0) for name, handle in handles.items()}
    recent.update({name: WaitEpisode(handles[name], 1000.0 - 6000, 0.0) for name in names})
    recent["zz-late"] = WaitEpisode(handles["zz-late"], 1000.0 - 650, 0.0)
    page = _listening(presence, board, recent=recent, started=0.0)
    row = _agent(page, "zz-late")
    assert row.not_listening is not None and row.not_listening.idle_seconds == 650
    assert [alert.name for alert in page.alerts] == ["zz-late"] and page.alerts_more == 0


def test_resumed_window_counts_idle_from_its_issue_time(presence, board):
    from agent_board.presence import WaitEpisode
    session = board.store.join("late", "codex", channels=[CHANNEL], team="claude")
    board.store.post(COORDINATOR, board.create(), "@late please look")
    board.clock.advance(700)
    recent = {"late": WaitEpisode(session.handle, 999.0, 0.0)}  # an accepted wait ended one second ago
    board.clock.advance(1)
    board.store.resume(session, "codex")
    assert _agent(_listening(presence, board, recent=recent, started=0.0), "late").not_listening is None
    board.clock.advance(599)
    assert _agent(_listening(presence, board, recent=recent, started=0.0), "late").not_listening is None
    board.clock.advance(1)
    row = _agent(_listening(presence, board, recent=recent, started=0.0), "late")
    assert row.not_listening is not None and row.not_listening.idle_seconds == 600


def test_owner_finds_the_only_overdue_agent_among_1050_members(presence, board):
    # The fixture starts with five members. The recipient is beyond 1000 in ascending
    # order and outside the first 30 in descending roster order.
    names = [f"member-{index:04}" for index in range(1045)]
    for name in names:
        board.store.join(name, "codex", channels=[CHANNEL], team="claude")
    recipient = names[1010]
    event = board.store.post(COORDINATOR, "R1", f"@{recipient} please look")
    board.clock.advance(700)
    activity = presence.PresenceActivity({}, {}, {}, 1000.0, 0.0)
    start = perf_counter()
    page = board.store.who_owner([CHANNEL], activity=activity)[CHANNEL]
    print(f"Owner notice for 1050 members took {(perf_counter() - start) * 1000:.1f} ms")
    assert recipient not in {row.name for row in page.agents}
    assert [(entry.name, entry.alert.oldest_event) for entry in page.alerts] == [(recipient, event.id)]
    assert page.alerts_more == 0


def test_open_waits_keep_large_inboxes_out_of_the_notice_lookup(presence, board):
    """Agents in open waits are not duty recipients, so their unacked inboxes are never read."""
    from agent_board.presence import WaitTicket
    names = [f"a{index:02}" for index in range(45)]
    for name in names:
        board.store.join(name, "codex", channels=[CHANNEL], team="claude")
    members = [row[0] for row in board.store._db.execute("SELECT agent FROM team_members WHERE channel=?", (CHANNEL,))]
    assert len(members) == 50
    with board.store._write() as now:
        db = board.store._db
        room = db.execute("SELECT id FROM threads WHERE channel=? AND kind='room'", (CHANNEL,)).fetchone()[0]
        db.executemany(
            "INSERT INTO events(thread_id,type,author,state,created_at,data) VALUES (?,?,?,?,?,?)",
            [(room, "post", COORDINATOR, "ready", now, json.dumps({"mentions": []}))] * 2000,
        )
        db.execute(
            "INSERT INTO inbox(agent,event_id) SELECT value,e.id FROM json_each(?) CROSS JOIN events e "
            "WHERE e.thread_id=? AND e.type='post'",
            (json.dumps(members), room),
        )
    board.clock.advance(700)
    handles = dict(board.store._db.execute("SELECT name, handle FROM sessions WHERE ended_at IS NULL").fetchall())
    waiting = presence.PresenceActivity({}, {name: WaitTicket(handles[name]) for name in members}, {}, 1000.0, 0.0)
    _, baseline, _ = _vm_steps(board.store._db, lambda: _who(presence, board))
    page, steps, _ = _vm_steps(board.store._db, lambda: _who(presence, board, activity=waiting))
    print(f"50 members x 2000 unacked, all waiting: {steps} VM steps vs {baseline} without activity")
    assert page.alerts == () and page.alerts_more == 0
    assert all(row.not_listening is None for row in page.agents)
    assert steps <= 2 * baseline


def _unread_posts(store, agents, count, channel=CHANNEL, mentions=()):
    """Append `count` room posts in `channel` and deliver each, unacked, to every agent."""
    db = store._db
    with store._write() as now:
        room = db.execute("SELECT id FROM threads WHERE channel=? AND kind='room'", (channel,)).fetchone()[0]
        first = db.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0] + 1
        db.executemany(
            "INSERT INTO events(thread_id,type,author,state,created_at,data) VALUES (?,?,?,?,?,?)",
            [(room, "post", COORDINATOR, "ready", now, json.dumps({"mentions": list(mentions)}))] * count,
        )
        db.execute(
            "INSERT INTO inbox(agent,event_id) SELECT a.value,e.id FROM json_each(?) a CROSS JOIN events e "
            "WHERE e.id>=? AND e.thread_id=?",
            (json.dumps(list(agents)), first, room),
        )
    return first


def test_owner_page_cost_stops_growing_past_the_inbox_cap(presence, board):
    for index in range(45):
        board.store.join(f"a{index:02}", "codex", channels=[CHANNEL], team="claude")
    members = [row[0] for row in board.store._db.execute("SELECT agent FROM team_members WHERE channel=?", (CHANNEL,))]
    assert len(members) == 50
    _unread_posts(board.store, members, 1000)
    board.clock.advance(700)
    activity = presence.PresenceActivity({}, {}, {}, 1000.0, 0.0)

    def owner():
        with board.store._read() as now:
            return presence.who_owner(board.store._db, [CHANNEL], now=now, activity=activity)[CHANNEL]

    small_page, small, _ = _vm_steps(board.store._db, owner)
    _unread_posts(board.store, members, 9000)
    page, large, elapsed = _vm_steps(board.store._db, owner)
    print(f"who_owner, 50 idle members: {small} VM steps at 1k unacked each, {large} at 10k each ({elapsed:.1f} ms)")
    assert large <= small * 1.1 + 20_000
    for alerts in (small_page, page):
        assert len(alerts.alerts) == 5 and alerts.alerts_more == 45
        assert all(entry.alert.reason == "inbox_backlog" for entry in alerts.alerts)


def test_action_behind_more_than_the_cap_of_older_posts_is_flagged_as_backlog(presence, board):
    first = _unread_posts(board.store, [BUILDER], 600)
    mention = board.store.post(COORDINATOR, "R1", f"@{BUILDER} please look")
    board.clock.advance(700)
    row = _agent(_listening(presence, board, started=0.0), BUILDER)
    assert row.not_listening is not None
    assert (row.not_listening.reason, row.not_listening.oldest_event) == ("inbox_backlog", f"e-{first}")
    assert mention.id != row.not_listening.oldest_event


def test_action_inside_the_cap_keeps_the_action_reason(presence, board):
    _unread_posts(board.store, [BUILDER], 100)
    mention = board.store.post(COORDINATOR, "R1", f"@{BUILDER} please look")
    board.clock.advance(700)
    row = _agent(_listening(presence, board, started=0.0), BUILDER)
    assert row.not_listening is not None
    assert (row.not_listening.reason, row.not_listening.oldest_event) == ("action", mention.id)


def test_agent_capped_by_another_boards_rows_is_flagged_there_not_here(presence, board):
    from conftest import legacy_channels
    legacy_channels(board.store, BUILDER, [CHANNEL, "other"], team="claude")
    board.store.join("other-lead", "codex", channels=["other"])
    first = _unread_posts(board.store, [BUILDER], 600, channel="other")
    board.store.post(COORDINATOR, "R1", f"@{BUILDER} please look")  # behind the cap, on this board
    board.clock.advance(700)
    activity = presence.PresenceActivity({}, {}, {}, 1000.0, 0.0)
    with board.store._read() as now:
        pages = presence.who_owner(board.store._db, [CHANNEL, "other"], now=now, activity=activity)
    assert _agent(pages[CHANNEL], BUILDER).not_listening is None
    there = _agent(pages["other"], BUILDER).not_listening
    assert there is not None and (there.reason, there.oldest_event) == ("inbox_backlog", f"e-{first}")


def test_exactly_the_cap_of_unread_rows_counts_as_capped(presence, board):
    first = _unread_posts(board.store, [BUILDER], presence._UNREAD_MATCH_LIMIT)
    board.clock.advance(700)
    row = _agent(_listening(presence, board, started=0.0), BUILDER)
    assert row.not_listening is not None
    assert (row.not_listening.reason, row.not_listening.oldest_event) == ("inbox_backlog", f"e-{first}")


def test_one_row_under_the_cap_is_not_a_backlog(presence, board):
    _unread_posts(board.store, [BUILDER], presence._UNREAD_MATCH_LIMIT - 1)
    board.clock.advance(700)
    assert _agent(_listening(presence, board, started=0.0), BUILDER).not_listening is None


def test_backlog_alert_uses_the_window_idle_time_not_the_unread_age(presence, board):
    board.clock.advance(700)
    _unread_posts(board.store, [BUILDER], 601)  # fresh posts, idle 700 s
    row = _agent(_listening(presence, board, started=0.0), BUILDER)
    assert row.not_listening is not None
    assert (row.not_listening.reason, row.not_listening.idle_seconds) == ("inbox_backlog", 800)


def test_a_found_fresh_action_is_not_replaced_by_a_backlog_alert(presence, board):
    _unread_posts(board.store, [BUILDER], 1)  # old info at row 1
    board.clock.advance(700)
    board.store.post(COORDINATOR, "R1", f"@{BUILDER} please look")  # fresh mention at row 2
    _unread_posts(board.store, [BUILDER], 500)
    page = _listening(presence, board, started=0.0)
    assert _agent(page, BUILDER).not_listening is None
    assert BUILDER not in {entry.name for entry in page.alerts}
