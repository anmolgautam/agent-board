"""Editing leases follow authenticated requests and live wait and suite heartbeats."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from threading import Event
from unittest.mock import Mock

import pytest

from agent_board import api, lease_presence, server, store_slots
from agent_board.client import UnixConnection
from agent_board.lease_presence import renew_due
from agent_board.errors import BoardError, SessionReplaced
from agent_board.store_repo import head
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, REPLACEMENT, REVIEWER, init_committed_git
from helpers_server import CHANNEL as HTTP_CHANNEL, http_board
from test_reclaim_store import CHANNEL, recovery
from test_server_presence import _request, presence_board
from waits import MUST_HAPPEN


def deadline(store, claim):
    return store._db.execute("SELECT lease_until FROM claims WHERE id=?", (int(claim.id[2:]),)).fetchone()[0]


@pytest.fixture
def active(presence_board, tmp_path):
    board, s, clock, session = presence_board
    lead = s.join("lead-agent", "claude")
    s.coordinator_take(lead.name, "general")
    task = s.create_task(lead.name, "general", "Edit", builder=session.name, reviewer=lead.name, team="codex").task_id
    checkout = tmp_path / "checkout"
    init_committed_git(checkout)
    claim = s.claim(session.name, task, worktree=checkout)
    return board, s, clock, session, claim


def test_who_alone_keeps_lease_live_across_original_deadline(active):
    board, s, clock, session, claim = active
    events = s.read_thread(session.name, claim.task_id, snapshot=True)
    for _ in range(3):
        clock.advance(400)
        status, _ = _request(board, "GET", "/who", session)
        assert status == 200 and deadline(s, claim) == clock.now() + 630
        assert s.expire_due() == 0
    assert clock.now() > claim.lease_until
    assert s.read_thread(session.name, claim.task_id, snapshot=True) == events
    assert s._db.execute("SELECT last_seen FROM sessions WHERE name=?", (session.name,)).fetchone()[0] == 100


def test_burst_obeys_strict_threshold_and_write_budget(active):
    board, s, clock, session, claim = active
    statements = []
    s._db.set_trace_callback(lambda sql: statements.append(1) if sql == "BEGIN IMMEDIATE" else None)
    try:
        assert _request(board, "GET", "/who", session)[0] == 200
        assert not statements and deadline(s, claim) == clock.now() + 600
        clock.advance(1)
        changes = s._db.total_changes
        for _ in range(100):
            assert _request(board, "GET", "/who", session)[0] == 200
        assert s._db.total_changes - changes == len(statements) == 1
        clock.advance(30)
        assert _request(board, "GET", "/who", session)[0] == 200
        assert len(statements) == 1 and deadline(s, claim) == clock.now() + 600
        clock.advance(0.25)
        assert _request(board, "GET", "/who", session)[0] == 200
        assert len(statements) == 2 and deadline(s, claim) == clock.now() + 630
    finally:
        s._db.set_trace_callback(None)


def test_admission_precedes_normal_dispatch(active, monkeypatch):
    board, s, clock, session, claim = active
    clock.advance(1)
    original = server.dispatch
    seen = []

    def check(*args, **kwargs):
        seen.append(deadline(s, claim))
        return original(*args, **kwargs)

    monkeypatch.setattr(server, "dispatch", check)
    assert _request(board, "GET", "/whoami", session)[0] == 200
    assert seen == [clock.now() + 630]


def test_wait_renews_on_admission_and_coalesces_rechecks(active, monkeypatch):
    board, s, clock, session, claim = active
    clock.advance(599)
    seen = []

    def wake(delay):
        seen.append(deadline(s, claim))
        clock.advance(delay)

    monkeypatch.setattr(server, "monotonic", clock.now)
    monkeypatch.setattr(board._changed, "wait", wake)
    probe = Mock(wraps=renew_due)
    monkeypatch.setattr(lease_presence, "renew_due", probe)
    expected = clock.now() + 630
    assert _request(board, "GET", "/wait?timeout=30&type=verdict", session) == (200, {"timeout": True})
    probe.assert_called_once_with(s, session)
    assert seen == [expected] * 30 and deadline(s, claim) == expected


def test_heartbeat_seeks_by_holder_then_probed_claim_id(recovery):
    db = recovery.store._db
    params = {"actor": BUILDER, "now": 101, "threshold": 701, "until": 731, "ids": "[1]"}
    for query, seek in (
        (lease_presence._PROBE, "claims_by_agent (agent=?)"),
        (lease_presence._EXTEND, "INTEGER PRIMARY KEY (rowid=?)"),
        (lease_presence._SLOT_EXTEND, "claims_by_agent (agent=?)"),
    ):
        steps = [row[-1] for row in db.execute("EXPLAIN QUERY PLAN " + query, params)]
        assert any("SEARCH claims" in step and seek in step for step in steps), steps


def park(board, clock, session, monkeypatch, *, on_wake=None, timeout=720):
    """Drive the shared poll loop with virtual time and no client readmissions."""
    def wake(delay):
        clock.advance(delay)
        if on_wake is not None:
            on_wake()

    with monkeypatch.context() as patch:
        patch.setattr(server, "monotonic", clock.now)
        patch.setattr(server, "_WAIT_RECHECK_SECONDS", 90)
        patch.setattr(board._changed, "wait", wake)
        return board.wait(session, timeout, event_types=["question.ask"])


@pytest.mark.parametrize("phase", ["building", "fixing"])
def test_open_wait_keeps_editing_claim_until_wait_ends(active, monkeypatch, phase):
    board, s, clock, session, claim = active
    if phase == "fixing":
        commit = head(claim.worktree)
        review = s.review_request(session.name, claim.task_id, claim.id, commit)
        s.verdict("lead-agent", claim.task_id, commit, "findings", "Fix", cause=review.id)
        clock.advance(1200)  # The longer findings grace now has 600 seconds left.
    assert park(board, clock, session, monkeypatch) == {"timeout": True}
    actual = deadline(s, claim)
    assert actual is not None and actual > clock.now()
    assert s.handoff(session.name, claim.task_id).state == phase
    clock.advance(actual - clock.now())
    assert s.expire_due() == 1


def test_wait_waking_at_its_deadline_leaves_claim_untouched(active, monkeypatch):
    board, s, clock, session, claim = active
    # The first poll wakes exactly at timeout. The claim is still eligible to renew.
    assert park(board, clock, session, monkeypatch, timeout=90) == {"timeout": True}
    assert deadline(s, claim) == claim.lease_until
    clock.advance(claim.lease_until - clock.now())
    assert s.expire_due() == 1


def test_replaced_window_stops_open_wait_heartbeat(active, monkeypatch):
    board, s, clock, session, claim = active
    before_replace = []

    def replace_after_pulse():
        if clock.now() == 280:
            before_replace.append(deadline(s, claim))
            s.resume(session, "codex", cwd=claim.worktree)

    with pytest.raises(SessionReplaced):
        park(board, clock, session, monkeypatch, on_wake=replace_after_pulse)
    assert before_replace[0] > claim.lease_until
    assert deadline(s, claim) == before_replace[0]
    clock.advance(630)
    assert s.expire_due() == 1


@pytest.mark.parametrize("phase", ["in_review", "passed_review"])
def test_open_wait_only_renews_editable_claims(active, tmp_path, monkeypatch, phase):
    board, s, clock, session, paused = active
    commit = head(paused.worktree)
    review = s.review_request(session.name, paused.task_id, paused.id, commit)
    if phase == "passed_review":
        s.verdict("lead-agent", paused.task_id, commit, "pass", "OK", cause=review.id)
    task = s.create_task("lead-agent", "general", "Edit again", builder=session.name, reviewer="lead-agent", team="codex").task_id
    checkout = tmp_path / "second"
    init_committed_git(checkout)
    editing = s.claim(session.name, task, worktree=checkout)
    assert park(board, clock, session, monkeypatch) == {"timeout": True}
    assert s.handoff(session.name, editing.task_id).state == "building"
    assert s.handoff(session.name, paused.task_id).state == phase and deadline(s, paused) is None


def test_wait_renews_only_the_waiting_builders_claim(active, tmp_path, monkeypatch):
    board, s, clock, session, idle = active
    waiter = s.join("waiting-builder", "codex")
    task = s.create_task("lead-agent", "general", "Edit too", builder=waiter.name, reviewer="lead-agent", team="codex").task_id
    checkout = tmp_path / "second"
    init_committed_git(checkout)
    editing = s.claim(waiter.name, task, worktree=checkout)
    assert park(board, clock, waiter, monkeypatch) == {"timeout": True}
    assert s.handoff(waiter.name, editing.task_id).state == "building"
    assert s.handoff(session.name, idle.task_id).state == "stale"


@pytest.mark.parametrize(("method", "path", "body"), [
    ("GET", "/wait?timeout=3&type=question.ask", None),
    ("POST", "/wait", '{"mode":"needs_me","timeout":3}'),
])
def test_wait_stops_polling_after_peer_closes(presence_board, monkeypatch, method, path, body):
    board, _, clock, session = presence_board
    parked, closed = Event(), Event()
    wakes = []

    def wake(delay):
        wakes.append(delay)
        parked.set()
        assert closed.wait(MUST_HAPPEN)
        clock.advance(delay)

    monkeypatch.setattr(board._changed, "wait", wake)
    monkeypatch.setattr(server, "monotonic", clock.now)
    headers = {"Authorization": f"Bearer {session.name}@{session.handle}.{session.secret}", "Content-Type": "application/json"}
    with closing(UnixConnection(board.unix.server_address, timeout=3)) as peer:
        peer.request(method, path, body=body, headers=headers)
        assert parked.wait(MUST_HAPPEN)
    closed.set()
    with board._requests:
        assert board._requests.wait_for(lambda: board._active == 0, timeout=MUST_HAPPEN)
    assert len(wakes) == 1


def test_wait_heartbeat_contends_with_expiry_at_deadline(active, tmp_path, monkeypatch):
    board, s, clock, session, claim = active
    updating, contending = Event(), Event()

    def hold_heartbeat(sql):
        if sql.startswith("UPDATE claims") and "SET lease_until=" in sql:
            updating.set()
            contending.wait(MUST_HAPPEN)

    with closing(Store(tmp_path / "board.db", clock=clock)) as rival:
        def expire_at_deadline():
            if not updating.wait(MUST_HAPPEN):
                return "no heartbeat"
            clock.advance(1)
            return rival.expire_due()

        rival._db.set_trace_callback(lambda sql: contending.set() if sql == "BEGIN IMMEDIATE" else None)
        # First wake at deadline - 1. Expiry attempts BEGIN IMMEDIATE while
        # the wait's UPDATE still holds the SQLite writer on another connection.
        clock.advance(509)
        s._db.set_trace_callback(hold_heartbeat)
        try:
            with ThreadPoolExecutor(max_workers=1) as worker:
                expiry = worker.submit(expire_at_deadline)
                assert park(board, clock, session, monkeypatch, timeout=92) == {"timeout": True}
                assert expiry.result(timeout=5) == 0
        finally:
            s._db.set_trace_callback(None)
    assert updating.is_set() and contending.is_set()
    assert s.handoff(session.name, claim.task_id).claim_id == claim.id
    assert deadline(s, claim) == claim.lease_until - 1 + 630


def test_renew_all_due_claims_of_holder_only(recovery):
    r = recovery
    other = r.store.create_task(COORDINATOR, CHANNEL, "More", builder=BUILDER, reviewer=REVIEWER).task_id
    second = r.store.claim(BUILDER, other, worktree=r.replacement)
    r.clock.advance(31)
    unrelated = r.store.join("unrelated", "codex", channels=[CHANNEL], team="claude")
    before = r.store._db.total_changes
    renew_due(r.store, unrelated)
    assert r.store._db.total_changes == before
    renew_due(r.store, r.proof)
    assert deadline(r.store, second) == deadline(r.store, r.claim) == r.clock.now() + 630
    assert r.store._db.total_changes == before + 2


@pytest.mark.parametrize("delay", [0, 1])
def test_expired_claim_is_left_for_normal_expiry(recovery, delay):
    r = recovery
    r.expire(delay=delay)
    before = r.store._db.total_changes
    renew_due(r.store, r.proof)
    assert r.store._db.total_changes == before and deadline(r.store, r.claim) == r.claim.lease_until
    assert r.store.expire_due() == 1
    before = r.store._db.total_changes
    renew_due(r.store, r.proof)
    assert r.store._db.total_changes == before and r.handoff().state == "stale"


def test_late_suite_pulse_renews_ticket_and_leaves_expired_claim_for_sweep(recovery):
    r = recovery
    grant = store_slots.take(r.store, BUILDER, "suite", ttl=1800)
    store_slots.renew(r.store, BUILDER, "suite", grant.ticket, proof=r.proof)
    until = deadline(r.store, r.claim)
    r.clock.advance(until - r.clock.now() + 1)
    assert r.clock.now() < grant.expires_at

    pulse = store_slots.renew(r.store, BUILDER, "suite", grant.ticket, proof=r.proof)
    assert pulse.status == "held" and pulse.expires_at == r.clock.now() + grant.ttl
    assert deadline(r.store, r.claim) == until
    assert r.store.expire_due() == 1


def test_pause_and_findings_grace_survive_presence(recovery):
    r = recovery
    commit = head(r.checkout)
    req = r.store.review_request(BUILDER, r.task, r.claim.id, commit)
    r.clock.advance(999)
    before = r.store._db.total_changes
    renew_due(r.store, r.proof)
    assert deadline(r.store, r.claim) is None and r.store._db.total_changes == before
    r.store.verdict(REVIEWER, r.task, commit, "findings", "Revise", cause=req.id)
    grace = r.clock.now() + 1800
    before = r.store._db.total_changes
    for _ in range(2):
        r.clock.advance(600)
        renew_due(r.store, r.proof)
        assert deadline(r.store, r.claim) == grace and r.store._db.total_changes == before
    r.clock.advance(1)
    renew_due(r.store, r.proof)
    assert deadline(r.store, r.claim) == r.clock.now() + 630


def outcome(operation):
    try:
        return operation()
    except BoardError as error:
        return error.code


def race(r, other, competitor, presence_first, monkeypatch, heartbeat=None):
    """Start a heartbeat at deadline - 1 and its rival at deadline, forcing both writer orders."""
    probed, locked, attempted = Event(), Event(), Event()
    first, second = (r.store, other) if presence_first else (other, r.store)
    first_write, second_write = first._write, second._write

    @contextmanager
    def hold_first():
        with first_write() as now:
            locked.set()
            if presence_first:
                probed.set()
            assert attempted.wait(MUST_HAPPEN), "second writer did not contend"
            yield now

    @contextmanager
    def queue_second():
        if not presence_first:
            probed.set()
        assert locked.wait(MUST_HAPPEN), "first writer did not acquire lock"
        with second_write() as now:
            yield now

    def trace(sql):
        if sql == "BEGIN IMMEDIATE":
            attempted.set()

    def pulse():
        if heartbeat is None:
            renew_due(r.store, r.proof)
        else:
            heartbeat()
        return "admitted"

    r.clock.advance(599)
    second._db.set_trace_callback(trace)
    before = r.store._db.total_changes
    try:
        with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
            patch.setattr(first, "_write", hold_first)
            patch.setattr(second, "_write", queue_second)
            presence = pool.submit(outcome, pulse)
            assert probed.wait(MUST_HAPPEN)
            r.clock.advance(1)
            rival = pool.submit(outcome, competitor)
            return presence.result(timeout=8), rival.result(timeout=8), r.store._db.total_changes - before
    finally:
        second._db.set_trace_callback(None)


@pytest.mark.parametrize("presence_first", [True, False])
@pytest.mark.parametrize("rival", ["expire", "takeover", "rotate"])
def test_renewal_serializes_against_expiry_takeover_and_rotation(recovery, presence_first, rival, monkeypatch):
    r = recovery
    base = head(r.checkout)
    with closing(Store(r.database, clock=r.clock)) as other:

        def competitor():
            if rival == "expire":
                return other.expire_due()
            if rival == "rotate":
                # After expiry, resume can succeed away from the original checkout.
                other.resume(r.proof, "codex", cwd=r.replacement)
                return "rotated"
            return other.takeover(REPLACEMENT, r.task, r.replacement, public=True, from_claim=r.claim.id, base=base).id

        presence, result, writes = race(r, other, competitor, presence_first, monkeypatch)
    observed = r.store.handoff(COORDINATOR, r.task, snapshot=True)
    if presence_first:
        assert writes == 1 and presence == "admitted"
        assert result == {"expire": 0, "takeover": "claim_changed", "rotate": "worktree_mismatch"}[rival]
        assert deadline(r.store, r.claim) == r.clock.now() + 629
        assert (observed.state, observed.claim_id) == ("building", r.claim.id)
    else:
        assert writes == 0
        if rival == "rotate":
            assert result == "rotated" and presence == "session_replaced"
            assert deadline(r.store, r.claim) == r.claim.lease_until and observed.state == "stale"
        elif rival == "expire":
            assert result == 1 and presence == "admitted"
            assert deadline(r.store, r.claim) is None and observed.state == "stale"
        else:
            assert result == observed.claim_id and result != r.claim.id and presence == "admitted"
            assert deadline(r.store, r.claim) is None and observed.builder == REPLACEMENT


@pytest.mark.parametrize("presence_first", [True, False])
def test_slot_heartbeat_and_reclaim_have_one_winner(recovery, monkeypatch, presence_first):
    r = recovery
    agent = r.store.authenticate(r.proof)
    slot = store_slots.take(r.store, BUILDER, "suite", ttl=1200)
    with closing(Store(r.database, clock=r.clock)) as other:
        def pulse():
            api.dispatch(r.store, agent, "POST", "/slots/renew", {"name": "suite", "ticket": slot.ticket}, proof=r.proof)

        def reclaim():
            return r.reclaim(other)[0].id

        presence, result, _ = race(r, other, reclaim, presence_first, monkeypatch, pulse)

    current = r.handoff()
    held, = store_slots.who(r.store, BUILDER).slots
    if presence_first:
        assert (presence, result, current.claim_id) == ("admitted", "claim_changed", r.claim.id)
        assert deadline(r.store, r.claim) == r.clock.now() - 1 + 630
        assert held.expires_at == r.clock.now() - 1 + slot.ttl
    else:
        assert presence == "session_replaced" and result == current.claim_id != r.claim.id
        assert deadline(r.store, r.claim) is None and held.expires_at == slot.expires_at
        assert r.store.claim_status(BUILDER, r.task, result).lease_until == r.clock.now() + 600


@contextmanager
def after_probe(r, monkeypatch, mutate):
    original = r.store._write
    with closing(Store(r.database, clock=r.clock)) as other, monkeypatch.context() as patch:

        @contextmanager
        def writer():
            mutate(other)
            with original() as now:
                yield now

        patch.setattr(r.store, "_write", writer)
        yield


@pytest.mark.parametrize("change", ["deadline", "pause", "findings", "session", "other_request"])
def test_recheck_after_probe(recovery, change, monkeypatch):
    r = recovery
    r.clock.advance(10)
    expected = None

    def intervene(other):
        nonlocal expected
        if change == "deadline":
            r.expire()
        elif change == "session":
            other.resume(r.proof, "codex", cwd=r.checkout)
        elif change == "other_request":
            renew_due(other, r.proof)
            r.clock.advance(1)
        else:
            commit = head(r.checkout)
            req = other.review_request(BUILDER, r.task, r.claim.id, commit)
            if change == "findings":
                other.verdict(REVIEWER, r.task, commit, "findings", "Revise", cause=req.id)
        expected = deadline(other, r.claim)

    before = r.store._db.total_changes
    with after_probe(r, monkeypatch, intervene):
        if change == "session":
            with pytest.raises(SessionReplaced):
                renew_due(r.store, r.proof)
        else:
            renew_due(r.store, r.proof)
    assert deadline(r.store, r.claim) == expected
    assert r.store._db.total_changes == before


def test_new_claim_not_in_probe_is_untouched(recovery, monkeypatch):
    r = recovery
    r.clock.advance(1)
    second = None

    def fresh(other):
        nonlocal second
        task = other.create_task(COORDINATOR, CHANNEL, "More", builder=BUILDER, reviewer=REVIEWER).task_id
        second = other.claim(BUILDER, task, worktree=r.replacement)
        r.clock.advance(1)

    with after_probe(r, monkeypatch, fresh):
        renew_due(r.store, r.proof)
    assert deadline(r.store, r.claim) == r.clock.now() + 630
    assert deadline(r.store, second) == second.lease_until


def test_ended_window_cannot_open_writer(recovery):
    r = recovery
    r.store.resume(r.proof, "codex", cwd=r.checkout)
    r.clock.advance(1)
    writers = []
    r.store._db.set_trace_callback(lambda sql: writers.append(1) if sql == "BEGIN IMMEDIATE" else None)
    try:
        with pytest.raises(SessionReplaced):
            renew_due(r.store, r.proof)
    finally:
        r.store._db.set_trace_callback(None)
    assert not writers and deadline(r.store, r.claim) == r.claim.lease_until


@pytest.mark.parametrize("change", ["holder", "phase", "retired"])
def test_writer_checks_each_guard_even_when_deadline_is_unchanged(recovery, change, monkeypatch):
    r = recovery
    r.clock.advance(1)

    # Isolate each check. Normal transitions also clear the lease, which
    # could conceal a missing phase or retirement check in a race test.
    def intervene(other):
        with other._write():
            if change == "phase":
                other._db.execute("UPDATE tasks SET state='in_review' WHERE id=?", (int(r.task[1:]),))
            elif change == "holder":
                other._db.execute("UPDATE claims SET agent=? WHERE id=?", (REPLACEMENT, int(r.claim.id[2:])))
            else:
                other._db.execute("UPDATE claims SET superseded=1 WHERE id=?", (int(r.claim.id[2:]),))

    before = r.store._db.total_changes
    with after_probe(r, monkeypatch, intervene):
        renew_due(r.store, r.proof)
    assert r.store._db.total_changes == before and deadline(r.store, r.claim) == r.claim.lease_until


@pytest.mark.parametrize("operation", ["up", "bad-up", "helper", "resume", "wrong-checkout", "bad-join"])
def test_startup_and_registration_leave_leases_unchanged(http_board, operation):
    from agent_board.store_repo import Repository

    board = http_board
    repo = Repository.inspect(board.repo)
    binding = {"repo": repo.root, "git_dir": repo.git_dir}
    with closing(Store(board.database, clock=board.clock)) as s:
        s._db.execute("UPDATE channels SET branch=? WHERE channel=?", (repo.branch, HTTP_CHANNEL))
        task, claim_id = board.start()
        claim = s.claim_status(BUILDER, task, claim_id)
        board.clock.advance(1)
        if operation in ("up", "bad-up"):
            route = "/up"
            payload = binding if operation == "up" else {"attach": "invalid"}
        elif operation == "helper":
            route = "/join"
            payload = {"name": "codex-helper", "kind": "codex", "helper": True, "channels": [HTTP_CHANNEL], **binding}
        elif operation == "bad-join":
            route = "/join"
            payload = {"kind": "invalid"}
        else:
            route = "/join"
            cwd = claim.worktree if operation == "resume" else str(board.replacement)
            handle = s._db.execute("SELECT handle FROM sessions WHERE name=? AND ended_at IS NULL", (BUILDER,)).fetchone()[0]
            payload = {"name": BUILDER, "kind": "codex", "resume": handle, "cwd": cwd}
        response = board.call("POST", route, as_agent=BUILDER, body=payload)
        if operation in ("up", "helper", "resume"):
            assert response.status == 200
        else:
            expected = "worktree_mismatch" if operation == "wrong-checkout" else "invalid_input"
            assert response.data["error"] == expected
        assert deadline(s, claim) == claim.lease_until


def test_busy_renewal_writer_does_not_fail_who(active, tmp_path, caplog):
    board, s, clock, session, claim = active
    clock.advance(1)
    with closing(Store(tmp_path / "board.db", clock=clock)) as rival:
        s._db.execute("PRAGMA busy_timeout=1")
        with rival._write():
            assert _request(board, "GET", "/who", session)[0] == 200
            assert deadline(s, claim) == claim.lease_until
        assert "lease_renewal_busy" in caplog.messages
        assert _request(board, "GET", "/who", session)[0] == 200
        assert deadline(s, claim) == clock.now() + 630


def test_concurrent_burst_changes_one_row(active, monkeypatch):
    from threading import Barrier

    board, s, clock, session, claim = active
    clock.advance(1)
    before = s._db.total_changes
    # The platform default accept backlog can be smaller than six.
    board.unix.socket.listen(12)
    pending = Barrier(6)
    write = s._write

    @contextmanager
    def wait_for_other_probes():
        pending.wait(timeout=MUST_HAPPEN)
        with write() as now:
            yield now

    monkeypatch.setattr(s, "_write", wait_for_other_probes)

    def hit(_):
        return _request(board, "GET", "/who", session)[0]

    with ThreadPoolExecutor(max_workers=6) as clients:
        assert list(clients.map(hit, range(100))) == [200] * 100
    assert s._db.total_changes - before == 1
    assert deadline(s, claim) == clock.now() + 630
