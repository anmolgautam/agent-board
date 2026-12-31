"""Exercise ack (pickup or inbox ack per id) and wake on the command line against synthetic board replies."""

import json
import sys

import pytest

from agent_board import cli
from agent_board.errors import Busy, InvalidInput, InvalidTransition, NotAllowed, NotFound, StalePickup
from agent_board.store_identity import Session


UUID = "01234567-89ab-cdef-0123-456789ab89ab"
NONCE = "w-test-only"
AGENT = "codex-rev"
MASKED = "…89ab"
REVIEW = {
    "id": "e-107", "task_id": "T5", "type": "review.request", "author": "opus-b",
    "state": "in_review", "created_at": 100, "cause": None, "data": {"commit": "def5678"}, "subject": "T5",
}
RECEIPT = {
    "id": "e-109", "task_id": "T5", "type": "pickup", "author": AGENT, "state": "in_review",
    "created_at": 120, "cause": "e-107", "data": {"request": "e-107", "commit": "def5678"},
    "recipients": ["opus-b"], "subject": "T5",
}
NUDGE = {
    "id": "e-108", "task_id": "T5", "type": "pickup.nudge", "author": None, "subject": "T5",
    "data": {"request": "e-107", "kind": "review", "target": AGENT, "stage": 1, "waited_s": 600, "late": True},
}


@pytest.fixture
def command(monkeypatch, capsys):
    monkeypatch.setattr(cli.Paths, "read_session", lambda *args: Session(AGENT, "abc", "fixture-session-proof"))

    def run(args, reply):
        calls = []

        def request(client, method, path, **fields):
            calls.append((method, path, {key: value for key, value in fields.items() if value is not None}))
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(cli.Client, "request", request)
        monkeypatch.setattr(sys, "argv", ["board", "--as", f"{AGENT}@abc", *args])
        status = cli.main()
        return status, capsys.readouterr(), calls

    return run


@pytest.mark.parametrize(("args", "method", "path", "fields", "reply"), [
    (["wake", "enable", "--codex-thread", UUID], "POST", "/wake/enable", {"codex_thread": UUID},
     {"agent": AGENT, "state": "pending", "thread": MASKED, "handshake": None}),
    (["wake", "approve", AGENT], "POST", "/wake/approve", {"agent": AGENT},
     {"agent": AGENT, "state": "approved", "handshake": None}),
    (["wake", "confirm", NONCE], "POST", "/wake/confirm", {"nonce": NONCE},
     {"agent": AGENT, "state": "verified"}),
    (["wake", "disable"], "POST", "/wake/disable", {},
     {"agent": AGENT, "state": "off", "approval": "kept"}),
    (["wake", "disable", AGENT], "POST", "/wake/disable", {"agent": AGENT},
     {"agent": AGENT, "state": "off", "approval": "revoked"}),
    (["wake", "show", AGENT], "GET", "/wake", {"agent": AGENT},
     {"agent": AGENT, "wake": "verified", "thread": MASKED, "handshake": "sent", "parent_route": None}),
    (["wake", "parent-route", "on", "sec-rev"], "POST", "/wake/parent-route",
     {"route": "on", "agent": "sec-rev"}, {"agent": "sec-rev", "parent_route": "on", "parent": "lead-claude"}),
])
@pytest.mark.parametrize("position", ["global", "command"])
def test_command_uses_approved_route_and_keeps_json(command, args, method, path, fields, reply, position):
    args = ["--json", *args] if position == "global" else [*args, "--json"]
    status, output, calls = command(args, reply)
    assert status == 0 and not output.err
    assert calls == [(method, path, fields)]
    assert json.loads(output.out) == reply


@pytest.mark.parametrize(("state", "expected"), [
    ("failed", "wake confirm failed; request wake again with board wake enable --codex-thread UUID (Claude Code: --claude-channel UUID; OpenCode: --opencode)"),
    ("expired", "wake handshake expired; request wake again with board wake enable --codex-thread UUID (Claude Code: --claude-channel UUID; OpenCode: --opencode)"),
])
def test_confirm_negative_outcomes_have_exit_one(command, state, expected):
    status, output, _ = command(["wake", "confirm", NONCE], {"agent": AGENT, "state": state})
    assert (status, output.out, output.err) == (1, expected + "\n", "")
    assert NONCE not in output.out


def test_ambiguous_confirm_explains_recovery_without_echoing_token(command):
    status, output, _ = command(["wake", "confirm", NONCE], Busy(ambiguous_write=True))
    assert (status, output.out, output.err) == (3, "", "busy Run board wake show before retrying.\n")


@pytest.mark.parametrize("args", [["wait", "--for-me", "--timeout", "0", "--type", "pickup,pickup.nudge"]])
def test_raw_wait_renders_pickup_and_routing(command, args):
    reply = {"entries": [NUDGE, RECEIPT], "routed": {"e-108": ["sec-rev"]}}
    status, output, calls = command(args, reply)
    assert status == 0 and not output.err
    assert output.out == (
        "e-108 T5 for sec-rev: system pickup.nudge stage 1: e-107 review request for codex-rev, waiting 10 min (late)\n"
        "e-109 T5 codex-rev pickup e-107 at def5678\n"
    )
    assert calls == [("GET", "/wait", {"timeout": 0, "type": "pickup,pickup.nudge"})]
    _, json_output, _ = command(["--json", *args], reply)
    assert json.loads(json_output.out) == reply


@pytest.mark.parametrize(("args", "result", "line"), [
    (["wake", "enable", "--codex-thread", UUID],
     {"agent": AGENT, "state": "pending", "thread": MASKED, "handshake": None},
     "wake pending approval for codex-rev (codex thread …89ab)"),
    (["wake", "enable", "--codex-thread", UUID],
     {"agent": AGENT, "state": "approved", "thread": MASKED, "handshake": "queued"},
     "wake approved for codex-rev (codex thread …89ab); handshake queued, confirm it in this window"),
    (["wake", "approve", AGENT], {"agent": AGENT, "state": "approved", "handshake": None},
     "wake approved for codex-rev; ask codex-rev or its channel lead to run board wake show for status"),
    (["wake", "approve", AGENT], {"agent": AGENT, "state": "approved", "handshake": "queued"},
     "wake approved for codex-rev; handshake queued"),
    (["wake", "confirm", NONCE], {"agent": AGENT, "state": "verified"}, "wake verified for codex-rev"),
    (["wake", "disable", AGENT], {"agent": AGENT, "state": "off", "approval": "revoked"},
     "wake off for codex-rev (approval revoked; the next enable needs approval)"),
    (["wake", "show"], {"agent": AGENT, "wake": "verified", "thread": MASKED, "handshake": None, "parent_route": None},
     "codex-rev wake verified (codex thread …89ab) | handshake - | parent route -"),
    (["wake", "parent-route", "off", "sec-rev"], {"agent": "sec-rev", "parent_route": "off"},
     "parent route off for sec-rev"),
])
def test_wake_output_distinguishes_approval_delivery_and_opt_out(command, args, result, line):
    status, output, _ = command(args, result)
    assert (status, output.out, output.err) == (0, line + "\n", "")


def test_ambiguous_approve_points_to_actor_with_access(command):
    status, output, _ = command(["wake", "approve", AGENT], Busy(ambiguous_write=True))
    assert (status, output.out, output.err) == (
        3, "", "busy Ask the agent or its channel lead to run board wake show before retrying.\n",
    )


@pytest.mark.parametrize("args", [["--json", "wake", "show"], ["wake", "show"]])
def test_full_uuid_is_never_printed_from_invalid_show_response(command, args):
    result = {"agent": AGENT, "wake": "verified", "thread": UUID, "handshake": None, "parent_route": None}
    status, output, _ = command(args, result)
    line = "invalid_response Check the board server."
    assert (status, output.out) == (3, "")
    if "--json" in args:
        assert json.loads(output.err) == {"error": "invalid_response", "reason": None, "message": line}
    else:
        assert output.err == line + "\n"
    assert UUID not in output.err


def test_enable_parent_routing_conflict_explains_opt_out(command):
    status, output, _ = command(["wake", "enable", "--codex-thread", UUID], InvalidTransition())
    assert (status, output.out, output.err) == (
        3, "", "invalid_transition Turn parent routing off first (board wake parent-route off)\n",
    )


@pytest.mark.parametrize(("args", "token", "reply"), [
    (["wake", "confirm", NONCE], NONCE, {"agent": AGENT, "state": "verified"}),
    (["wake", "enable", "--codex-thread", UUID], UUID,
     {"agent": AGENT, "state": "approved", "thread": MASKED, "handshake": None}),
])
def test_submission_values_are_redacted_in_json(command, args, token, reply):
    result = {**reply, "fixture_echo": token}
    status, output, _ = command(["--json", *args], result)
    assert status == 0 and not output.err
    assert json.loads(output.out)["fixture_echo"] == "[redacted]"
    assert token not in output.out


@pytest.mark.parametrize("args", [["wake", "approve", AGENT], ["--json", "wake", "approve", AGENT]])
def test_approve_does_not_report_an_unapproved_binding_as_approved(command, args):
    result = {"agent": AGENT, "state": "pending", "handshake": None}
    status, output, _ = command(args, result)
    line = "invalid_response Check the board server."
    assert (status, output.out) == (3, "")
    if "--json" in args:
        assert json.loads(output.err) == {"error": "invalid_response", "reason": None, "message": line}
    else:
        assert output.err == line + "\n"


def test_unknown_pickup_kind_keeps_wait_entries_available(command):
    future_nudge = {**NUDGE, "data": {**NUDGE["data"], "kind": "future_kind"}}
    reply = {"entries": [future_nudge, RECEIPT]}
    args = ["wait", "--for-me", "--timeout", "0"]
    status, output, _ = command(args, reply)
    assert (status, output.err) == (0, "")
    assert "e-107 pickup request for codex-rev" in output.out
    assert "e-109 T5 codex-rev pickup e-107 at def5678" in output.out
    status, output, _ = command(["--json", *args], reply)
    assert status == 0 and json.loads(output.out) == reply


def test_wake_missing_route_explains_old_server(command):
    status, output, _ = command(["wake", "show"], NotFound())
    assert (status, output.out, output.err) == (
        3, "", "not_found If the board predates W2, ask the lead to restart it on the current version.\n",
    )


def test_parent_route_on_conflict_explains_wake_opt_out(command):
    status, output, _ = command(["wake", "parent-route", "on"], InvalidTransition())
    assert (status, output.out, output.err) == (
        3, "", "invalid_transition Turn wake-ups off first (board wake disable)\n",
    )


VERDICT = {
    "id": "e-110", "task_id": "T5", "type": "verdict", "author": "codex-rev", "state": "fixing", "subject": "T5",
    "created_at": 130, "cause": "e-107", "data": {"result": "findings", "commit": "def5678", "text": "P1"},
}
OTHERS = {**REVIEW, "id": "e-111", "type": "task.assign", "data": {"builder": "someone-else"}}
STALE = {"id": "e-112", "task_id": "T6", "type": "state.stale", "author": None, "state": "stale", "subject": "T6",
         "created_at": 140, "cause": None, "data": {"claim_id": "c-9"}}
EVENTS = {event["id"]: event for event in (REVIEW, VERDICT, OTHERS, STALE)}


@pytest.fixture
def acker(monkeypatch, capsys):
    """Run ack against routes: GET /events, POST pickup, POST /ack and GET /pending, each overridable."""
    monkeypatch.setattr(cli.Paths, "read_session", lambda *args: Session(AGENT, "abc", "fixture-session-proof"))

    def run(args, *, pickups=None, acks=None, pending=("e-107",)):
        calls = []
        pickups = pickups if pickups is not None else {"e-107": {"request": REVIEW, "receipt": RECEIPT}}
        acks = list(acks or [])

        def request(client, method, path, **fields):
            fields = {key: value for key, value in fields.items() if value is not None}
            calls.append((method, path, fields))
            reply = None
            if method == "GET" and path.startswith("/events/"):
                reply = EVENTS.get(path.removeprefix("/events/"), NotFound())
            elif method == "POST" and path.endswith("/pickup"):
                reply = pickups.get(path.split("/")[2], NotAllowed())
            elif (method, path) == ("POST", "/ack"):
                reply = acks.pop(0) if acks else {"acked": 1}
            elif (method, path) == ("GET", "/pending"):
                if isinstance(pending, (Exception, dict)):
                    reply = pending
                else:
                    reply = {"entries": [EVENTS[event_id] for event_id in pending]}
            if reply is None:
                pytest.fail(f"unexpected request {method} {path}")
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(cli.Client, "request", request)
        monkeypatch.setattr(sys, "argv", ["board", "--as", f"{AGENT}@abc", *args])
        status = cli.main()
        return status, capsys.readouterr(), calls

    return run


def test_mixed_batch_reports_each_id_and_applies_the_valid_ones(acker):
    status, output, calls = acker(["ack", "e-107", "e-110", "e-111", "e-999", "bogus"])
    assert status == 1 and not output.err
    assert output.out.splitlines() == [
        "e-107 picked up (review request T5 at def5678); still owed: verdict",
        "e-110 acked",
        "e-111 acked; not yours to pick up",
        "e-999 refused: not_found",
        "argument 5 refused: invalid_input (not an event id like e-12)",
    ]
    assert [path for method, path, _ in calls if method == "POST"] == [
        "/events/e-107/pickup", "/ack", "/ack", "/events/e-111/pickup", "/ack",
    ]
    assert [fields["event_ids"] for method, path, fields in calls if path == "/ack"] == [["e-107"], ["e-110"], ["e-111"]]
    # The pickup carries no commit: the receipt records the task's current review commit.
    assert [fields for _, path, fields in calls if path.endswith("/pickup")] == [{}, {}]


def test_every_id_cleared_exits_zero_and_json_lists_each_result(acker):
    status, output, _ = acker(["--json", "ack", "e-107", "e-110"])
    results = json.loads(output.out)["results"]
    assert status == 0
    assert [(result["id"], result["result"]) for result in results] == [("e-107", "picked_up"), ("e-110", "acked")]
    assert results[0]["receipt"] == RECEIPT and results[1]["acked"] == 1


def test_pickup_then_failed_inbox_ack_keeps_the_receipt_and_replays(acker):
    status, output, calls = acker(["ack", "e-107"], acks=[InvalidInput()])
    assert status == 1
    assert output.out == ("e-107 picked up (review request T5 at def5678); inbox ack refused: "
                          "invalid_input. Fix: run board ack e-107 again (the pickup replays)\n")
    assert [path for method, path, _ in calls if method == "POST"] == ["/events/e-107/pickup", "/ack"]
    status, output, _ = acker(["ack", "e-107"])
    assert (status, output.out) == (0, "e-107 picked up (review request T5 at def5678); still owed: verdict\n")


def test_replaced_request_is_acked_and_says_so(acker):
    status, output, _ = acker(["ack", "e-107"], pickups={"e-107": StalePickup()})
    assert (status, output.out) == (0, "e-107 acked; that request was replaced or closed\n")


def test_other_pickup_refusal_stops_that_id_before_the_ack(acker):
    status, output, calls = acker(["ack", "e-107", "e-110"], pickups={"e-107": Busy(ambiguous_write=True)})
    assert status == 1
    assert output.out.splitlines() == ["e-107 refused: busy", "e-110 acked"]
    assert [fields["event_ids"] for _, path, fields in calls if path == "/ack"] == [["e-110"]]


def test_a_receipt_for_another_request_is_refused(acker):
    status, output, _ = acker(["ack", "e-107"], pickups={"e-107": {"request": {**REVIEW, "id": "e-108"}, "receipt": RECEIPT}})
    assert (status, output.out) == (1, "e-107 refused: invalid_response\n")


def test_own_stale_claim_is_not_cleared(acker):
    status, output, calls = acker(["ack", "e-112", "e-110"], pending=["e-112"])
    assert status == 1
    assert output.out.splitlines() == [
        "e-112 not cleared: your claim on T6 is stale. Fix: do its clear: step (board pending shows it)",
        "e-110 acked",
    ]
    assert ("GET", "/pending", {}) in calls


def test_an_old_stale_notice_no_longer_pending_is_just_acked(acker):
    status, output, _ = acker(["ack", "e-112"], pending=[])
    assert (status, output.out) == (0, "e-112 acked\n")


def test_ack_all_is_inbox_only(acker):
    status, output, calls = acker(["ack", "--all", "--task", "T5"], acks=[{"acked": 3}])
    assert (status, output.out) == (0, "acked 3\n")
    assert calls == [("POST", "/ack", {"all": True, "task": "T5"})]


def test_too_many_ids_are_refused_before_any_request(acker):
    status, output, calls = acker(["ack", *(f"e-{n}" for n in range(1, 52))])
    assert (status, calls) == (3, [])
    assert output.err.startswith("too_large")


def test_duplicate_ids_are_cleared_once(acker):
    status, output, _ = acker(["ack", "e-110", "e-110"])
    assert (status, output.out) == (0, "e-110 acked\n")


def test_hidden_pickup_command_runs_as_ack(acker):
    status, output, _ = acker(["pickup", "e-107", "--commit", "def5678"])
    assert (status, output.out) == (0, "e-107 picked up (review request T5 at def5678); still owed: verdict\n")


@pytest.mark.parametrize(("request_event", "label"), [
    ({**REVIEW, "type": "doc.review.request", "subject": "DOC-2", "data": {"version": 3}}, "review request DOC-2 at v3"),
    ({**REVIEW, "type": "question.ask", "data": {"question_id": "Q-4"}}, "question Q-4 on T5"),
    ({**REVIEW, "type": "decision.answer", "data": {"decision_id": "D-2"}}, "owner answer D-2 on T5"),
    ({**REVIEW, "type": "task.move", "data": {}}, "assignment on T5"),
])
def test_pickup_lines_name_the_request(acker, monkeypatch, request_event, label):
    monkeypatch.setitem(EVENTS, "e-107", request_event)
    status, output, _ = acker(["ack", "e-107"], pickups={"e-107": {"request": request_event, "receipt": RECEIPT}})
    owed = {"doc.review.request": "; still owed: doc verdict", "question.ask": "; still owed: answer"}
    assert (status, output.out) == (0, f"e-107 picked up ({label}){owed.get(request_event['type'], '')}\n")



def test_a_failed_stale_check_still_reports_every_id(acker):
    status, output, _ = acker(["ack", "e-112", "e-110"], pending=Busy())
    assert status == 1 and not output.err
    assert output.out.splitlines() == [
        "e-112 acked; pending check refused: busy. Fix: board whoami lists it if it is still pending",
        "e-110 acked",
    ]



@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_a_malformed_id_is_named_by_position_and_never_echoed(acker, flags):
    pasted = "worker@abc.0123456789abcdef0123456789abcdef"
    status, output, calls = acker([*flags, "ack", "e-110", pasted])
    assert status == 1 and pasted not in output.out + output.err
    assert all(pasted not in path for _, path, _ in calls)
    if flags:
        assert json.loads(output.out)["results"][1] == {
            "id": None, "argument": 2, "result": "refused", "code": "invalid_input",
            "line": "argument 2 refused: invalid_input (not an event id like e-12)",
        }


def test_an_id_missing_from_the_inbox_that_is_still_pending_is_not_cleared(acker):
    # An inherited verdict is pending for the new builder but was never delivered to its inbox.
    status, output, _ = acker(["ack", "e-110"], acks=[{"acked": 0, "skipped": 1}], pending=["e-110"])
    assert status == 1
    assert output.out == ("e-110 not cleared: it is not in your inbox yet. "
                          "Fix: run board wait to receive it, then board ack e-110\n")


def test_an_id_missing_from_the_inbox_and_not_pending_is_never_called_acked(acker):
    status, output, _ = acker(["ack", "e-110"], acks=[{"acked": 0, "skipped": 1}], pending=[])
    assert (status, output.out) == (0, "e-110 not in your inbox; nothing to ack\n")


def test_fifty_one_copies_of_one_id_are_refused_before_any_request(acker):
    status, output, calls = acker(["ack", *(["e-107"] * 51)])
    assert (status, calls) == (3, [])
    assert output.err.startswith("too_large")


def test_a_replayed_receipt_does_not_claim_a_finished_duty(acker):
    # The verdict is already in: the review request is no longer pending.
    status, output, _ = acker(["ack", "e-107"], pending=[])
    assert (status, output.out) == (0, "e-107 picked up (review request T5 at def5678)\n")


def test_a_failed_pending_check_drops_the_still_owed_note(acker):
    status, output, _ = acker(["ack", "e-107"], pending=Busy())
    assert (status, output.out) == (0, "e-107 picked up (review request T5 at def5678)\n")



@pytest.mark.parametrize("reply", [
    {"entries": [{"id": {"nested": "e-112"}, "type": "state.stale"}]},
    {"entries": [{"id": ["e-112"]}]},
    {"entries": [{"type": "state.stale"}]},
    {"entries": [{"id": "e-01"}]},
    {"entries": [{"id": "e-9223372036854775808"}]},
    {"entries": "e-112"},
    {},
])
def test_a_malformed_pending_reply_still_reports_every_id(acker, reply):
    # The acks are already committed; a bad pending reply must not erase the batch's output.
    status, output, _ = acker(["ack", "e-112", "e-107", "e-110"], pending=reply)
    assert status == 1 and not output.err
    assert output.out.splitlines() == [
        "e-112 acked; pending check refused: invalid_response. Fix: board whoami lists it if it is still pending",
        "e-107 picked up (review request T5 at def5678)",
        "e-110 acked",
    ]
