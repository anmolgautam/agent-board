"""A resume, recovery or reclaim must not silently break a Claude chat's channel wake."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from threading import Barrier
from time import sleep
from types import SimpleNamespace

import pytest

from agent_board import api_wake, mcp_tools, pickup_runtime, server
from agent_board.errors import IdentityConflict, NotAllowed, SessionReplaced
from agent_board.mcp_context import StdioClient, ToolContext
from agent_board.paths import Paths
from agent_board.store import Store
from agent_board.store_identity import RECOVER_QUIET_SECONDS, Session
from agent_board.store_repo import Repository
from agent_board.store_wake_binding import binding_status
from agent_board.wake_channel_registry import LEASE_SECONDS, ChannelNotice, ChannelRegistry
from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_cli import cli  # noqa: F401

_BINDING = "11111111-2222-4333-8444-5555555589ab"
_OTHER_BINDING = "22222222-3333-4444-8555-6666666689ab"
_INSTANCE = "bbbbbbbb-cccc-4ddd-8eee-eeeeeeeeeeee"
_PINNED = {"error": "identity_conflict", "reason": "pinned"}


class _LeaseClock:
    """The registry's monotonic clock, advanced by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def board(monkeypatch, request):
    """A disposable board whose live connector registry and Store the test can reach."""
    lease_clock = _LeaseClock()
    monkeypatch.setattr(pickup_runtime, "ChannelRegistry", lambda: ChannelRegistry(clock=lease_clock))
    captured = []
    real = server._make_runtime

    def make(store, paths, notify):
        runtime = real(store, paths, notify)
        captured.append((store, runtime))
        return runtime

    monkeypatch.setattr(server, "_make_runtime", make)
    http = request.getfixturevalue("http_board")
    store, runtime = captured[0]
    return SimpleNamespace(http=http, store=store, registry=runtime.channels, lease_clock=lease_clock)


def _session(http, name=REVIEWER):
    selector, _, secret = http.tokens[name].partition(".")
    actor, _, handle = selector.partition("@")
    return Session(actor, handle, secret)


def _seed(board, state="verified", name=REVIEWER, binding=_BINDING):
    """Persist a claude_channel row on the agent's live handle in the given state."""
    handle = _session(board.http, name).handle
    with closing(Store(board.http.database, clock=board.http.clock)) as store, store._write() as now:
        approved = None if state == "pending" else COORDINATOR
        generation = 1 if state == "verified" else 0
        expires = now + 7200 if state == "verified" else None
        nonce_until = now + 600 if state == "approved" else None
        store._db.execute(
            """INSERT OR REPLACE INTO wake_targets(agent,method,thread_uuid,state,session_handle,approved_by,set_at,
               generation,generation_floor,channel,repo_id,expires_at,nonce_until)
               SELECT ?,'claude_channel',?,?,?,?,?,?,?,channel,repo_id,?,? FROM channels WHERE channel=?""",
            (name, binding, state, handle, approved, now, generation, generation, expires, nonce_until, CHANNEL),
        )


def _connect(board, name=REVIEWER, binding=_BINDING):
    """Admit one connector poll through the server's own check, as the channel route does."""
    handle = _session(board.http, name).handle
    lease = api_wake.register_channel(
        board.store, board.registry, name, handle, {"binding": binding, "instance": _INSTANCE}, capacity=8,
    )
    lease.polling = False
    return lease


def _row(http, name=REVIEWER):
    with closing(Store(http.database, clock=http.clock)) as store, store._read() as now:
        row = store._db.execute(
            "SELECT state,session_handle,generation,expires_at FROM wake_targets WHERE agent=?", (name,),
        ).fetchone()
        if row is None:
            return None
        return row["state"], row["session_handle"], binding_status(row["state"], row["generation"], row["expires_at"], now)


def _sessions(http, name=REVIEWER):
    with closing(Store(http.database, clock=http.clock)) as store, store._read():
        return [tuple(row) for row in store._db.execute(
            "SELECT handle,ended_at IS NULL FROM sessions WHERE name=? ORDER BY rowid", (name,),
        )]


def _resume_body(http, name=REVIEWER, **extra):
    return {"name": name, "kind": "claude", "resume": _session(http, name).handle, "cwd": str(http.repo), **extra}


def _dump(http):
    """Every row of every table, to compare a refused attempt against the state before it."""
    with closing(Store(http.database, clock=http.clock)) as store, store._read():
        tables = [row[0] for row in store._db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {table: sorted(map(repr, map(tuple, store._db.execute(f'SELECT * FROM "{table}"')))) for table in tables}


def _assert_untouched(board, before, after=None):
    after = _dump(board.http) if after is None else after
    changed = [table for table in before if before[table] != after.get(table)]
    assert changed == [] and after.keys() == before.keys(), f"A refused attempt changed {changed}"
    handle = _session(board.http).handle
    assert board.registry.connected(REVIEWER, handle, _BINDING), "A refusal must leave the connector lease alone"


def _assert_rotated(board, reply, old_handle):
    assert reply.status == 200, (reply.status, reply.data)
    assert reply.data["handle"] != old_handle
    assert _sessions(board.http) == [(old_handle, 0), (reply.data["handle"], 1)]


# --- Part 2: a live connector lease pins the identity on every rotating path ---------------------


def _mcp_resume(board, host_kind):
    http = board.http
    client = StdioClient(Paths())
    try:
        client.connection_id()  # open the MCP connection before taking the snapshot
        before = _dump(http)
        ctx = ToolContext(client, str(http.repo), str(http.repo), Repository.inspect(http.repo).git_dir, host_kind,
                          connection_id=client.connection_id)
        args = {"mode": "resume", "kind": "claude", "name": REVIEWER, "handle": _session(http).handle}
        result = mcp_tools.call_tool(ctx, "board_join", args)
        after = _dump(http)  # before closing, which deletes the connection row
    finally:
        client.close()
    return result, before, after


@pytest.mark.parametrize("host_kind", ["claude", None], ids=["detected-host", "undetected-host"])
def test_mcp_resume_is_refused_while_the_connector_lease_is_live(board, host_kind):
    _seed(board)
    _connect(board)

    result, before, after = _mcp_resume(board, host_kind)

    payload = json.loads(result["content"][0]["text"])
    assert result["isError"] is True, payload
    assert (payload["error"], payload["reason"]) == ("identity_conflict", "pinned")
    # Without a detected host the hint falls back to the join's own kind argument.
    assert "board --as NAME@HANDLE" in payload["fix"] and "about a minute" in payload["fix"]
    assert "ends that terminal's wake" in payload["fix"] and "channel-setup" in payload["fix"]
    assert "Codex" not in payload["fix"]
    _assert_untouched(board, before, after)
    assert board.http.ok("GET", "/wake", as_agent=REVIEWER)["binding_state"] == "ready"


def test_http_resume_with_live_connector_and_no_row_keeps_enable_working(board, monkeypatch):
    # The exact field sequence: the connector polls before wake enable, so no wake row exists yet.
    _connect(board)
    monkeypatch.setattr(pickup_runtime.PickupRuntime, "enqueue_handshake", lambda *_: True)

    before = _dump(board.http)
    refused = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))

    assert (refused.status, refused.data) == (409, _PINNED)
    _assert_untouched(board, before)
    enabled = board.http.ok("POST", "/wake/enable", as_agent=REVIEWER, body={"claude_channel": _BINDING})
    assert enabled["state"] == "pending"


def test_recover_is_refused_while_the_connector_lease_is_live(board):
    _seed(board)
    _connect(board)
    board.http.clock.advance(RECOVER_QUIET_SECONDS + 1)
    before = _dump(board.http)

    refused = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http, recover=True))

    assert (refused.status, refused.data) == (409, _PINNED)
    _assert_untouched(board, before)


def test_recover_succeeds_once_the_lease_lapses_and_the_old_row_reads_expired(board):
    _seed(board)
    _connect(board)
    old_handle = _session(board.http).handle
    board.http.clock.advance(RECOVER_QUIET_SECONDS + 1)
    board.lease_clock.now += LEASE_SECONDS - 1
    still = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http, recover=True))
    assert (still.status, still.data) == (409, _PINNED)

    board.lease_clock.now += 1
    reply = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http, recover=True))

    _assert_rotated(board, reply, old_handle)
    assert _row(board.http) == ("stale", old_handle, "expired")


def test_recover_with_another_kind_is_invalid_before_the_pin_shows(board):
    _seed(board)
    _connect(board)
    board.http.clock.advance(RECOVER_QUIET_SECONDS + 1)
    before = _dump(board.http)
    body = {**_resume_body(board.http, recover=True), "kind": "codex"}

    refused = board.http.call("POST", "/join", as_agent=REVIEWER, body=body)

    assert (refused.status, refused.data) == (400, {"error": "invalid_input"})
    _assert_untouched(board, before)


def test_recover_reports_the_pin_before_recent_activity(board):
    _seed(board)
    _connect(board)
    before = _dump(board.http)

    refused = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http, recover=True))

    assert (refused.status, refused.data) == (409, _PINNED), "Recovery must refuse the same way as resume"
    _assert_untouched(board, before)


def test_cli_resume_is_refused_with_the_claude_hint(board, cli):
    _seed(board)
    _connect(board)
    handle = _session(board.http).handle
    before = _dump(board.http)

    result = cli.call(REVIEWER, "join", REVIEWER, "--resume", handle, "--kind", "claude")

    assert result.returncode == 2
    assert result.stderr.startswith("identity_conflict: pinned.")
    assert "Claude terminal" in result.stderr and "about a minute" in result.stderr
    assert "board --as NAME@HANDLE" in result.stderr
    # Closing the terminal to resume elsewhere has a cost, and the hint must say so.
    assert "ends that terminal's wake" in result.stderr and "channel-setup" in result.stderr
    assert "lead's approval" in result.stderr
    _assert_untouched(board, before)


def test_cli_join_json_refusal_follows_json(board, cli):
    _seed(board)
    _connect(board)
    handle = _session(board.http).handle

    result = cli.call(REVIEWER, "--json", "join", REVIEWER, "--resume", handle, "--kind", "claude")

    assert result.returncode == 2
    refusal = json.loads(result.stderr)
    assert (refusal["error"], refusal["reason"]) == ("identity_conflict", "pinned")
    assert refusal["message"].startswith("identity_conflict: pinned.") and "ends that terminal's wake" in refusal["message"]
    assert result.stdout == ""


def test_cli_json_refusals_share_one_json_path(board, cli):
    # Any refusal printed by the CLI error path follows --json, not only the pin.
    other = cli.call(REVIEWER, "--json", "join", REVIEWER, "--resume", "notmyhandle", "--kind", "claude")
    plain = cli.call(REVIEWER, "join", REVIEWER, "--resume", "notmyhandle", "--kind", "claude")

    refusal = json.loads(other.stderr)
    assert other.returncode == plain.returncode != 0
    assert refusal["error"] == plain.stderr.split(":")[0].split()[0]
    assert refusal["message"] == plain.stderr.strip()


def _reviewer_task(http):
    body = {**http.task_body(), "builder": REVIEWER, "reviewer": BUILDER}
    return http.ok("POST", "/tasks", as_agent=COORDINATOR, body=body)["task_id"]


def _poll_in_flight(board, workers):
    """Start one real connector poll as the agent's current window and wait for its lease."""
    poll = workers.submit(board.http.call, "POST", "/wake/channel/next", as_agent=REVIEWER,
                          body={"binding": _BINDING, "instance": _INSTANCE})
    handle = _session(board.http).handle
    for _ in range(200):
        if board.registry.holds(REVIEWER, handle):
            return poll
        sleep(0.01)
    raise AssertionError("the connector poll was not admitted")


def test_cli_reclaim_with_a_live_connector_rotates_and_nothing_reaches_the_old_lease(board, cli):
    # Reclaim is exempt from the pin: a woken builder must be able to recover its own stale claim.
    task = _reviewer_task(board.http)
    cli.data(REVIEWER, "task", "claim", task, "--worktree", ".")
    board.http.clock.advance(601)
    _seed(board)
    old = _session(board.http)
    with ThreadPoolExecutor(1) as workers:
        poll = _poll_in_flight(board, workers)

        result = cli.data(REVIEWER, "task", "reclaim", task)

        new_handle = result["session"]["handle"]
        assert new_handle != old.handle
        assert _row(board.http) == ("stale", old.handle, "expired")
        # The old lease stays in the registry until it lapses, but no notice can be delivered through it.
        assert board.registry.holds(REVIEWER, old.handle)
        outcome = board.registry.send(REVIEWER, old.handle, _BINDING, ChannelNotice(1, count=1, generation=1), timeout=2)
        reply = poll.result(5)
    assert outcome != "sent"
    assert (reply.status, reply.data.get("error")) == (409, "session_replaced")
    assert "notification" not in reply.data
    assert _row(board.http)[2] != "ready"
    live = cli.data(None, "--as", f"{REVIEWER}@{new_handle}", "claim", "check", task)
    assert live["id"] == result["claim"]["id"], "The reclaimed claim must be usable from the new window"
    board.lease_clock.now += LEASE_SECONDS
    assert not board.registry.holds(REVIEWER, old.handle)


# --- Lockout: no live lease means no pin, whatever the row says ----------------------------------


def test_resume_succeeds_once_the_lease_lapses_and_the_old_row_reads_expired(board):
    _seed(board)
    _connect(board)
    old_handle = _session(board.http).handle
    board.lease_clock.now += LEASE_SECONDS - 1
    still = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))
    assert (still.status, still.data) == (409, _PINNED)

    board.lease_clock.now += 1
    reply = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))

    _assert_rotated(board, reply, old_handle)
    assert _row(board.http) == ("stale", old_handle, "expired")


@pytest.mark.parametrize("state", ["approved", "verified"])
def test_approved_or_verified_row_without_connector_rotates_and_goes_stale(board, state):
    _seed(board, state)
    old_handle = _session(board.http).handle

    reply = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))

    _assert_rotated(board, reply, old_handle)
    assert _row(board.http) == ("stale", old_handle, "expired")


def test_pending_row_without_connector_rotates_and_never_reads_ready(board, monkeypatch):
    _seed(board, "pending")
    old_handle = _session(board.http).handle
    monkeypatch.setattr(pickup_runtime.PickupRuntime, "enqueue_handshake", lambda *_: True)

    reply = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))

    _assert_rotated(board, reply, old_handle)
    # Same rule as Codex: a never-approved opt-in stays pending, bound to the ended handle.
    assert _row(board.http) == ("pending", old_handle, "awaiting_verification")
    poll = board.http.call("POST", "/wake/channel/next", as_agent=REVIEWER, body={"binding": _BINDING, "instance": _INSTANCE})
    assert poll.status != 200, "The ended handle's connector must not be admitted"
    late = board.http.call("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": REVIEWER})
    assert late.status != 200 or late.data["handshake"] is None, "A late approval must not hand a handshake to an ended handle"
    assert _row(board.http)[2] != "ready"


def test_re_enabling_from_the_new_handle_still_needs_the_leads_approval(board):
    _seed(board)
    reply = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))
    assert reply.status == 200
    board.http.tokens[REVIEWER] = f"{REVIEWER}@{reply.data['handle']}.{reply.data['secret']}"
    # The old binding stays owned by the ended handle; a relaunched terminal sets up a new one.
    fields = {"binding": _OTHER_BINDING, "instance": _INSTANCE}
    lease = api_wake.register_channel(board.store, board.registry, REVIEWER, reply.data["handle"], fields, capacity=8)
    lease.polling = False

    enabled = board.http.ok("POST", "/wake/enable", as_agent=REVIEWER, body={"claude_channel": _OTHER_BINDING})

    assert enabled["state"] == "pending"
    assert _row(board.http) == ("pending", reply.data["handle"], "awaiting_verification")


def test_another_agents_live_lease_does_not_block(board):
    _seed(board, name=COORDINATOR, binding=_OTHER_BINDING)
    _connect(board, name=COORDINATOR, binding=_OTHER_BINDING)
    old_handle = _session(board.http).handle

    reply = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))

    _assert_rotated(board, reply, old_handle)


def test_same_name_lease_on_another_handle_does_not_block(board):
    _seed(board)
    lease = board.registry.register(REVIEWER, "elsewhere0", _BINDING, _INSTANCE, capacity=8)
    lease.polling = False
    old_handle = _session(board.http).handle

    reply = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))

    _assert_rotated(board, reply, old_handle)


# --- Concurrency and leaks ------------------------------------------------------------------------


def _race_resume(board, proof, gate, delay):
    gate.wait()
    sleep(delay)
    try:
        return board.store.resume_join(proof, "claude", cwd=str(board.http.repo), codex_thread=None)
    except IdentityConflict as error:
        return error


def _race_register(board, proof, gate, delay):
    gate.wait()
    sleep(delay)
    try:
        return api_wake.register_channel(board.store, board.registry, REVIEWER, proof.handle,
                                         {"binding": _BINDING, "instance": _INSTANCE}, capacity=8)
    except (NotAllowed, SessionReplaced) as error:  # an ended window is refused before any lease
        return error


def test_resume_racing_a_connector_registration_never_leaves_a_ready_row_on_a_dead_handle(board):
    outcomes = set()
    for round_number in range(30):
        board.lease_clock.now += LEASE_SECONDS  # drop the previous round's lease
        _seed(board)
        proof, gate = _session(board.http), Barrier(2)
        # Alternate a small head start so both orders occur; the threads still contend for the lock.
        head_start = [0.0, 0.0, 0.005][round_number % 3]
        with ThreadPoolExecutor(2) as workers:
            resumed = workers.submit(_race_resume, board, proof, gate, head_start)
            registered = workers.submit(_race_register, board, proof, gate, 0.005 - head_start if round_number % 3 else 0.0)
            resumed, registered = resumed.result(5), registered.result(5)
        if isinstance(resumed, IdentityConflict):
            outcomes.add("refused")
            assert resumed.details == {"reason": "pinned"}
            assert board.registry.connected(REVIEWER, proof.handle, _BINDING)
            assert _row(board.http) == ("verified", proof.handle, "ready")
            registered.polling = False
        else:
            outcomes.add("rotated")
            assert isinstance(registered, (NotAllowed, SessionReplaced)), "A connector must never hold a lease on an ended handle"
            assert not board.registry.holds(REVIEWER, proof.handle)
            assert _row(board.http) == ("stale", proof.handle, "expired")
            board.http.tokens[REVIEWER] = f"{REVIEWER}@{resumed.handle}.{resumed.secret}"
        with closing(Store(board.http.database, clock=board.http.clock)) as store, store._read() as now:
            for row in store._db.execute(
                """SELECT w.state,w.generation,w.expires_at,w.session_handle FROM wake_targets w JOIN sessions s
                   ON s.name=w.agent AND s.handle=w.session_handle WHERE s.ended_at IS NOT NULL""",
            ):
                # A lease may outlive its ended handle (reclaim is not pinned) only beside a row that is not ready.
                assert binding_status(row[0], row[1], row[2], now) != "ready", (row[3], board.registry.holds(REVIEWER, row[3]))
    assert outcomes == {"refused", "rotated"}, outcomes


def test_refusal_carries_no_secret_proof_or_other_handle(board, cli):
    _seed(board)
    _connect(board)
    _connect(board, name=COORDINATOR, binding=_OTHER_BINDING)
    mine, theirs = _session(board.http), _session(board.http, COORDINATOR)

    refused = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))
    printed = cli.call(REVIEWER, "join", REVIEWER, "--resume", mine.handle, "--kind", "claude")

    text = json.dumps(refused.data) + printed.stdout + printed.stderr
    for sentinel in (mine.secret, theirs.secret, theirs.handle, _BINDING, _OTHER_BINDING, _INSTANCE, mine.handle):
        assert sentinel not in text


def test_wake_disable_alone_does_not_end_a_live_connector_pin(board):
    # Disable turns the row off, but the connector keeps polling, so its lease still pins the window.
    _seed(board)
    _connect(board)
    assert board.http.ok("POST", "/wake/disable", as_agent=REVIEWER, body={})["state"] == "off"
    before = _dump(board.http)

    refused = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))

    assert (refused.status, refused.data) == (409, _PINNED)
    _assert_untouched(board, before)


def test_a_codex_window_is_never_pinned_by_a_connector_lease(board):
    selector = board.http.tokens[BUILDER].partition(".")[0]
    old_handle = selector.partition("@")[2]
    lease = board.registry.register(BUILDER, old_handle, _BINDING, _INSTANCE, capacity=8)
    lease.polling = False
    body = {"name": BUILDER, "kind": "codex", "resume": old_handle, "cwd": str(board.http.repo)}

    reply = board.http.call("POST", "/join", as_agent=BUILDER, body=body)

    assert reply.status == 200 and reply.data["handle"] != old_handle


def test_registry_holds_only_a_live_lease_for_the_exact_window():
    clock = _LeaseClock()
    registry = ChannelRegistry(clock=clock)
    assert not registry.holds("agent-a", "h1")
    registry.register("agent-a", "h1", _BINDING, _INSTANCE, capacity=4)

    assert registry.holds("agent-a", "h1")
    assert not registry.holds("agent-a", "h2") and not registry.holds("agent-b", "h1")
    clock.now += LEASE_SECONDS - 0.5
    assert registry.holds("agent-a", "h1")
    clock.now += 0.5
    assert not registry.holds("agent-a", "h1"), "A lapsed lease must not pin, with no admin step"
    registry.register("agent-a", "h1", _OTHER_BINDING, _INSTANCE, capacity=4)
    registry.close()
    assert not registry.holds("agent-a", "h1")
