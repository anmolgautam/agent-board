"""Exercise the pickup and wake command line against synthetic board replies."""

import json
import sys

import pytest

from agent_board import cli
from agent_board.errors import Busy, InvalidTransition, NotFound, StalePickup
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
    (["pickup", "e-107", "--commit", "def5678"], "POST", "/events/e-107/pickup",
     {"commit": "def5678"}, {"request": REVIEW, "receipt": RECEIPT}),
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
    ("failed", "wake confirm failed; run board wake enable again"),
    ("expired", "wake handshake expired; run board wake enable again"),
])
def test_confirm_negative_outcomes_have_exit_one(command, state, expected):
    status, output, _ = command(["wake", "confirm", NONCE], {"agent": AGENT, "state": state})
    assert (status, output.out, output.err) == (1, expected + "\n", "")
    assert NONCE not in output.out


def test_pickup_displays_request_then_keeps_replay_output(command):
    args = ["pickup", "e-107"]
    status, output, _ = command(args, {"request": REVIEW, "receipt": RECEIPT})
    assert status == 0 and not output.err
    assert output.out == "picked up e-107 (review request T5 at def5678)\ne-107 T5 opus-b review.request def5678\n"
    _, replay, _ = command(args, {"request": REVIEW, "receipt": {**RECEIPT, "recipients": ["observer"]}})
    assert replay == output


@pytest.mark.parametrize(("error", "hint"), [
    (StalePickup(), "Read the thread; that request was replaced or closed."),
    (NotFound(), "Check the event id. If the board predates W2, ask the lead to restart it on the current version."),
])
def test_pickup_gives_typed_legacy_and_stale_errors(command, error, hint):
    status, output, _ = command(["pickup", "e-107"], error)
    assert (status, output.out, output.err) == (3, "", f"{error.code} {hint}\n")


def test_ambiguous_confirm_explains_recovery_without_echoing_token(command):
    status, output, _ = command(["wake", "confirm", NONCE], Busy(ambiguous_write=True))
    assert (status, output.out, output.err) == (3, "", "busy Run board wake show before retrying.\n")


@pytest.mark.parametrize("args", [["wait", "--for-me", "--timeout", "0", "--type", "pickup,pickup.nudge"],
                                  ["listen", "--timeout", "0"]])
def test_wait_and_listen_render_pickup_and_routing(command, args):
    reply = {"entries": [NUDGE, RECEIPT], "routed": {"e-108": ["sec-rev"]}}
    status, output, calls = command(args, reply)
    assert status == 0 and not output.err
    assert output.out == (
        "e-108 T5 for sec-rev: system pickup.nudge stage 1: e-107 review request for codex-rev, waiting 10 min (late)\n"
        "e-109 T5 codex-rev pickup e-107 at def5678\n"
    )
    fields = {"timeout": 0, "type": "pickup,pickup.nudge"} if args[0] == "wait" else {"timeout": 0}
    assert calls == [("GET", "/wait", fields)]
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
    assert (status, output.out, output.err) == (3, "", "invalid_response Check the board server.\n")
    assert UUID not in output.err


def test_pickup_rejects_a_different_request_even_when_receipt_matches_it(command):
    result = {"request": REVIEW, "receipt": RECEIPT}
    status, output, _ = command(["pickup", "e-108"], result)
    assert (status, output.out, output.err) == (3, "", "invalid_response Check the board server.\n")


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
    assert (status, output.out, output.err) == (3, "", "invalid_response Check the board server.\n")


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
