"""Taking a review back: the reviewer's duty ends and the task returns to its builder, or to Backlog."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from agent_board import api, cli_errors
from agent_board.errors import BoardError, StaleVerdict
from agent_board.store import FINDINGS_GRACE_SECONDS, Store
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER
from helpers_server import http_board  # noqa: F401  (fixture)
from test_cli import cli  # noqa: F401  (fixture)

CHANNEL = "#ctx-fix"
SHA = "ab" * 20
NEW_SHA = "cd" * 20
REASON = "The owner put this work on hold"


def _withdraw(store, actor, task, reason=REASON, **values):
    """Take back the named request, or the task's newest one."""
    newest = store._db.execute("SELECT max(id) FROM events WHERE thread_id=? AND type='review.request'", (int(task[1:]),)).fetchone()[0]
    return api.dispatch(store, store._agent(actor), "POST", f"/tasks/{task}/review/withdraw",
                        {"cause": f"e-{newest}", "reason": reason, **values})


def _line(error):
    return cli_errors.fix_line(error, None)


def _withdrawals(store, task):
    return [event.id for event in store.read_thread(COORDINATOR, task) if event.type == "review.withdraw"]


def _in_review(board, commit=SHA):
    task = board.store.create_task(
        COORDINATOR, CHANNEL, "Ship a change", builder=BUILDER, reviewer=REVIEWER, owned_files=["src/x.py"],
    ).task_id
    claim = board.store.claim(BUILDER, task, worktree=board.worktree)
    return task, claim, board.store.review_request(BUILDER, task, claim.id, commit)


def _pending(store, actor):
    return [event.id for event in store.pending_actions(actor)]


def _refused(call, *args, **values):
    with pytest.raises(BoardError) as refused:
        call(*args, **values)
    return refused.value


@pytest.mark.parametrize("actor", [COORDINATOR, BUILDER], ids=["lead", "requester"])
def test_withdrawing_ends_the_duty_and_returns_the_task_to_its_builder(board, actor):
    store = board.store
    task, claim, request = _in_review(board)
    assert request.id in _pending(store, REVIEWER)
    event = _withdraw(store, actor, task)
    assert (event["type"], event["state"], event["author"], event["cause"]) == ("review.withdraw", "building", actor, request.id)
    assert event["data"]["reason"] == REASON
    assert _pending(store, REVIEWER) == []
    assert event["id"] in [e.id for e in store.inbox(REVIEWER)]
    assert event["id"] in [e.id for e in store.inbox(BUILDER if actor == COORDINATOR else COORDINATOR)]
    card = store.handoff(BUILDER, task)
    assert (card.state, card.builder, card.claim_id, card.review_request_id, card.review_commit) == (
        "building", BUILDER, claim.id, None, None)
    assert store._db.execute("SELECT lease_until FROM claims WHERE superseded=0").fetchone()[0] == 100 + FINDINGS_GRACE_SECONDS
    assert not store._db.execute("SELECT 1 FROM pickups WHERE request_id=? AND closed_at IS NULL", (int(request.id[2:]),)).fetchone()


def test_a_late_verdict_is_refused_and_a_new_request_may_name_the_same_commit(board):
    store = board.store
    task, claim, request = _in_review(board)
    _withdraw(store, BUILDER, task)
    with pytest.raises(StaleVerdict) as refused:
        store.verdict(REVIEWER, task, SHA, "pass", "Looks right", cause=request.id)
    assert refused.value.details["why"] == "request_withdrawn"
    again = store.review_request(BUILDER, task, claim.id, SHA)
    assert store.handoff(BUILDER, task).state == "in_review" and _pending(store, REVIEWER) == [again.id]
    assert store.verdict(REVIEWER, task, SHA, "pass", "Looks right", cause=again.id).state == "passed_review"


def test_pool_members_are_told_too(board):
    task, _, _ = _in_review(board)
    api.dispatch(board.store, board.store._agent(COORDINATOR), "POST", f"/tasks/{task}/reviewer-pool",
                 {"members": [REVIEWER, OBSERVER]})
    event = _withdraw(board.store, COORDINATOR, task)
    assert all(event["id"] in [e.id for e in board.store.inbox(name)] for name in (REVIEWER, OBSERVER))


def test_only_the_lead_and_the_requester_may_withdraw(board):
    task, _, _ = _in_review(board)
    for actor in (REVIEWER, OBSERVER):
        assert _refused(_withdraw, board.store, actor, task).details["why"] == "withdraw_role"
    assert board.store.handoff(BUILDER, task).state == "in_review"


@pytest.mark.parametrize("park", [False, True], ids=["building", "parked"])
def test_a_repeat_after_a_new_request_returns_the_first_result(board, park):
    store = board.store
    task, claim, old = _in_review(board)
    first = _withdraw(store, COORDINATOR, task, cause=old.id, park=park)
    assert _withdraw(store, COORDINATOR, task, cause=old.id, park=park) == first
    if park:
        store.task_set_state(COORDINATOR, task, "ready", cause=first["id"])
        claim = store.claim(BUILDER, task, worktree=board.replacement)
    new = store.review_request(BUILDER, task, claim.id, NEW_SHA)
    assert _withdraw(store, COORDINATOR, task, cause=old.id, park=park) == first
    card = store.handoff(BUILDER, task)
    assert (card.state, card.claim_id, card.review_request_id) == ("in_review", claim.id, new.id)
    assert _pending(store, REVIEWER) == [new.id] and _withdrawals(store, task) == [first["id"]]
    # Taking the new review back is a new act that names the new request.
    second = _withdraw(store, COORDINATOR, task, cause=new.id, park=park)
    assert (second["cause"], second["id"] != first["id"]) == (new.id, True)
    assert _pending(store, REVIEWER) == [] and store.handoff(BUILDER, task).state == ("backlog" if park else "building")
    assert _withdraw(store, COORDINATOR, task, cause=old.id, park=park) == first
    assert _withdrawals(store, task) == [first["id"], second["id"]]


def test_a_repeat_is_answered_after_the_task_closed_or_the_lead_changed(board):
    store = board.store
    task, _, old = _in_review(board)
    first = _withdraw(store, COORDINATOR, task, cause=old.id)
    generation = store._db.execute("SELECT generation FROM channels WHERE channel=?", (CHANNEL,)).fetchone()[0]
    store.lead_take(OBSERVER, CHANNEL, replace=True, expect=f"{COORDINATOR}:{generation}")
    assert _withdraw(store, COORDINATOR, task, cause=old.id) == first
    store.task_cancel(OBSERVER, task, "Not needed")
    assert _withdraw(store, COORDINATOR, task, cause=old.id) == first


@pytest.mark.parametrize("case", ["other_reason", "other_park", "other_caller"])
def test_a_different_withdrawal_of_the_same_request_is_refused(board, case):
    store = board.store
    task, claim, old = _in_review(board)
    first = _withdraw(store, COORDINATOR, task, cause=old.id)
    actor = BUILDER if case == "other_caller" else COORDINATOR
    values = {"reason": "Another reason"} if case == "other_reason" else {"park": True} if case == "other_park" else {}
    before = _refused(_withdraw, store, actor, task, cause=old.id, **values)
    assert (before.code, before.details["why"]) == ("cause_reused", "withdraw_recorded")
    assert "open_request" not in before.details and "The open review request" not in _line(before)
    new = store.review_request(BUILDER, task, claim.id, NEW_SHA)
    after = _refused(_withdraw, store, actor, task, cause=old.id, **values)
    assert after.details["open_request"] == new.id
    assert _line(after).endswith(f"The open review request is {new.id}.")
    assert _pending(store, REVIEWER) == [new.id] and _withdrawals(store, task) == [first["id"]]


@pytest.mark.parametrize(("case", "why"), [
    ("verdict_given", "withdraw_settled"), ("replaced", "withdraw_settled"), ("task_closed", "withdraw_settled"),
    ("not_a_request", "withdraw_not_request"), ("other_task", "withdraw_not_request"), ("missing", "withdraw_not_request"),
])
def test_only_the_open_request_can_be_withdrawn(board, case, why):
    store = board.store
    task, claim, old = _in_review(board)
    cause, newest = old.id, old.id
    if case in {"verdict_given", "replaced"}:
        store.verdict(REVIEWER, task, SHA, "findings", "Fix it", cause=old.id)
        newest = None
    if case == "replaced":
        newest = store.review_request(BUILDER, task, claim.id, NEW_SHA).id
    elif case == "task_closed":
        store.task_cancel(COORDINATOR, task, "Not needed")
        newest = None
    elif case == "not_a_request":
        cause = store.post(BUILDER, task, "A note").id
    elif case == "other_task":
        other = board.store.create_task(COORDINATOR, CHANNEL, "Other", builder=REPLACEMENT, reviewer=REVIEWER).task_id
        held = store.claim(REPLACEMENT, other, worktree=board.replacement)
        cause = store.review_request(REPLACEMENT, other, held.id, NEW_SHA).id
    elif case == "missing":
        cause = "e-9999"
    before = store.handoff(BUILDER, task)
    refused = _refused(_withdraw, store, COORDINATOR, task, cause=cause)
    assert (refused.code, refused.details["why"], refused.details.get("open_request")) == ("invalid_transition", why, newest)
    assert _line(refused).endswith(f"The open review request is {newest}.") is (newest is not None)
    assert store.handoff(BUILDER, task) == before and _withdrawals(store, task) == []


@pytest.mark.parametrize("cause", ["", "7", "e-0", "T1"])
def test_a_malformed_request_id_is_refused(board, cause):
    task, _, _ = _in_review(board)
    assert _refused(_withdraw, board.store, COORDINATOR, task, cause=cause).code in {"invalid_input", "not_found"}
    assert board.store.handoff(BUILDER, task).state == "in_review"


def test_the_request_id_is_required(board):
    task, _, _ = _in_review(board)
    refused = _refused(api.dispatch, board.store, board.store._agent(COORDINATOR), "POST", f"/tasks/{task}/review/withdraw",
                       {"reason": REASON})
    assert refused.code == "invalid_input" and board.store.handoff(BUILDER, task).state == "in_review"


@pytest.mark.parametrize("attempt", range(8))
def test_two_callers_at_once_have_one_winner(board, attempt):
    task, _, old = _in_review(board)

    def run(call):
        try:
            return call()["author"]
        except BoardError as error:
            return error.details["why"]

    with closing(Store(board.path, clock=board.clock)) as other, ThreadPoolExecutor(2) as pool:
        results = list(pool.map(run, [
            lambda: _withdraw(board.store, COORDINATOR, task, cause=old.id),
            lambda: _withdraw(other, BUILDER, task, cause=old.id),
        ]))
    winner, = board.store._events([int(event[2:]) for event in _withdrawals(board.store, task)])
    assert sorted(results) == sorted([winner.author, "withdraw_recorded"])


@pytest.mark.parametrize("attempt", range(4))
def test_the_same_withdrawal_sent_twice_at_once_is_one_event(board, attempt):
    task, _, old = _in_review(board)
    with closing(Store(board.path, clock=board.clock)) as other, ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda store: _withdraw(store, COORDINATOR, task, cause=old.id), [board.store, other])
    assert first == second and _withdrawals(board.store, task) == [first["id"]]


@pytest.mark.parametrize("reason", ["", "  ", "two\nlines", "x" * 501])
def test_the_reason_is_one_short_line(board, reason):
    task, _, _ = _in_review(board)
    assert _refused(_withdraw, board.store, BUILDER, task, reason).code in {"invalid_input", "too_large"}


def test_a_review_waiting_on_the_owner_can_be_withdrawn(board):
    store = board.store
    task, _, request = _in_review(board)
    ask = store.decision_ask(COORDINATOR, task, "Keep it?", "yes", ["yes", "no"], cause=request.id)
    assert _withdraw(store, COORDINATOR, task)["state"] == "blocked_owner"
    assert _refused(_withdraw, store, COORDINATOR, task, "Park it", park=True).details["why"] == "withdraw_recorded"
    assert _pending(store, REVIEWER) == []
    assert store.decision_answer(COORDINATOR, ask.data["decision_id"], "yes").state == "building"


def test_the_lead_can_withdraw_and_park_in_one_step(board):
    store = board.store
    task, claim, _ = _in_review(board)
    assert _refused(_withdraw, store, BUILDER, task, park=True).details["why"] == "park_lead_only"
    event = _withdraw(store, COORDINATOR, task, park=True)
    assert event["data"]["parked"] is True
    card = store.handoff(COORDINATOR, task)
    assert (card.state, card.claim_id, card.review_commit) == ("backlog", None, None)
    assert _refused(store.claim_check, BUILDER, task, claim.id).code == "claim_lost"
    for name in (BUILDER, REVIEWER):
        assert _pending(store, name) == []
        assert [e.id for e in store.inbox(name) if e.type == "review.withdraw"] == [event["id"]]
    assert _withdraw(store, COORDINATOR, task, park=True)["id"] == event["id"]
    assert store.task_set_state(COORDINATOR, task, "ready", cause=event["id"]).state == "ready"
    assert store.claim(BUILDER, task, worktree=board.replacement).task_id == task


def test_open_questions_stop_the_parking_and_change_nothing(board):
    store = board.store
    task, _, _ = _in_review(board)
    store.ask(REVIEWER, task, BUILDER, "Which file?")
    assert _refused(_withdraw, store, COORDINATOR, task, park=True).details["why"] == "park_open_questions"
    assert store.handoff(BUILDER, task).state == "in_review"


@pytest.mark.parametrize("attempt", range(8))
def test_a_verdict_and_a_withdrawal_at_once_leave_one_outcome(board, attempt):
    task, _, request = _in_review(board)

    def run(call):
        try:
            return call()
        except BoardError as error:
            return error.code

    with closing(Store(board.path, clock=board.clock)) as other, ThreadPoolExecutor(2) as pool:
        results = set(pool.map(run, [
            lambda: _withdraw(board.store, COORDINATOR, task)["type"],
            lambda: other.verdict(REVIEWER, task, SHA, "findings", "Fix it", cause=request.id).type,
        ]))
    kinds = [e.type for e in board.store.read_thread(BUILDER, task) if e.type in {"verdict", "review.withdraw"}]
    assert len(kinds) == 1 and results <= {kinds[0], "stale_verdict", "invalid_transition"}


def _requested(http_board):
    task, claim = http_board.start()
    commit = http_board.make_commit("Change to take back")
    return task, http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER, body={"claim_id": claim, "commit": commit})


def test_cli_withdraws_and_tells_the_reviewer(cli, http_board):
    task, request = _requested(http_board)
    assert f"Open review request {request['id']}" in cli.ok(COORDINATOR, "handoff", task)
    line = cli.ok(BUILDER, "review", "withdraw", task, "--cause", request["id"], "--reason", REASON)
    assert "Open review request" not in cli.ok(COORDINATOR, "handoff", task)
    assert "review.withdraw" in line and REASON in line and "building" in line
    entries = cli.data(REVIEWER, "wait", "--for-me", "--type", "review.withdraw", "--timeout", "0")["entries"]
    assert [entry["cause"] for entry in entries] == [request["id"]]


def test_cli_repeat_leaves_the_next_review_alone(cli, http_board):
    task, old = _requested(http_board)
    command = ("review", "withdraw", task, "--cause", old["id"], "--reason", REASON)
    first = cli.data(COORDINATOR, *command)
    claim = cli.data(BUILDER, "handoff", task)["claim_id"]
    new = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER,
                        body={"claim_id": claim, "commit": http_board.make_commit("The next change")})
    assert cli.data(COORDINATOR, *command) == first
    assert cli.data(REVIEWER, "handoff", task)["review_request_id"] == new["id"]
    refused = cli.call(BUILDER, *command)
    assert refused.returncode != 0
    assert "already withdrawn" in refused.stderr and f"The open review request is {new['id']}." in refused.stderr
    assert cli.data(COORDINATOR, "review", "withdraw", task, "--cause", new["id"], "--reason", REASON)["cause"] == new["id"]


def test_cli_withdraws_and_parks(cli, http_board):
    task, request = _requested(http_board)
    refused = cli.call(COORDINATOR, "task", "park", task, "--cause", http_board.ok(
        "GET", f"/tasks/{task}/thread?limit=1", as_agent=COORDINATOR)["events"][0]["id"])
    assert refused.returncode != 0
    assert "Only a Ready task" in refused.stderr and "board review withdraw T --cause e-N --reason TEXT --park" in refused.stderr
    assert "backlog" in cli.ok(
        COORDINATOR, "review", "withdraw", task, "--cause", request["id"], "--reason", REASON, "--park").lower()


@pytest.mark.parametrize(("state", "why"), [
    ("building", "park_claimed"), ("passed_review", "park_claimed"), ("in_review", "park_in_review"),
    ("blocked_owner", "park_claimed"), ("stale", "park_claimed"), ("backlog", "already_parked"), ("done", "task_closed"),
])
def test_park_names_what_can_be_parked(board, state, why):
    store = board.store
    if state == "backlog":
        task = store.create_task(COORDINATOR, CHANNEL, "Later", builder=BUILDER).task_id
        cause = store.post(COORDINATOR, task, "Not now").id
        store.task_set_state(COORDINATOR, task, "backlog", cause=cause)
    else:
        task, _, request = _in_review(board)
        if state == "passed_review":
            store.verdict(REVIEWER, task, SHA, "pass", "Good", cause=request.id)
        elif state == "blocked_owner":
            store.decision_ask(COORDINATOR, task, "Keep it?", "yes", ["yes", "no"], cause=request.id)
        elif state in {"building", "stale"}:
            _withdraw(store, BUILDER, task)
            board.clock.advance(FINDINGS_GRACE_SECONDS + 1 if state == "stale" else 0)
        elif state == "done":
            store.mark_done(COORDINATOR, task, merged=SHA, cause=store.verdict(
                REVIEWER, task, SHA, "pass", "Good", cause=request.id).id)
    cause = store.post(COORDINATOR, task, "Put it on hold").id
    assert _refused(store.task_set_state, COORDINATOR, task, "backlog", cause=cause).details["why"] == why
