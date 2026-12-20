"""Exercise the Claude Channel doorbell with an isolated board socket."""

import pytest

from agent_board import wake_claude
from agent_board.client import InvalidResponse

from test_wake_claude import BINDING, SELECTOR, _connector, _receive, _send, unix_replies as unix_replies


@pytest.mark.parametrize("notification", [
    {"count": 0}, {"count": -1}, {"count": True}, {"count": "3"}, {"count": 1.5},
    {"count": 2**63}, {"count": 3, "event_id": "e-2"}, {"count": 3, "confirm": "w-0011223344556677"},
])
def test_doorbell_refuses_invalid_counts_and_mixed_notifications(notification):
    with pytest.raises(InvalidResponse):
        wake_claude._doorbell({"notification": notification}, SELECTOR)


def test_count_notice_contains_only_fixed_board_text():
    assert wake_claude._doorbell({"notification": {"count": 1, "text": "Review is ready", "task": "T5"}}, SELECTOR) == (
        "[Agent Board] 1 items waiting."
    )


def test_initialize_offering_2026_protocol_selects_channel_capable_revision():
    result = wake_claude._initialize({"protocolVersion": "2026-07-28"})
    assert result is not None
    assert result["protocolVersion"] == "2025-11-25"
    assert result["capabilities"] == {"experimental": {"claude/channel": {}}}


def test_channel_falls_back_from_modern_discovery_then_sends_a_doorbell(unix_replies):
    received, answers = unix_replies
    with _connector() as process:
        try:
            _send(process.stdin, method="server/discover", id="discover", params={})
            assert _receive(process.stdout) == {
                "jsonrpc": "2.0", "id": "discover", "error": {"code": -32601, "message": "Method not found"},
            }
            assert received.empty()
            _send(process.stdin, method="initialize", id="init", params={"protocolVersion": "2025-11-25"})
            init = _receive(process.stdout)["result"]
            assert init["protocolVersion"] == "2025-11-25"
            assert init["capabilities"] == {"experimental": {"claude/channel": {}}}
            assert "read actionable pending work" in init["instructions"]
            assert received.empty()
            _send(process.stdin, method="notifications/initialized")
            path, _, body = received.get(timeout=3)
            assert path == "/wake/channel/next" and body["binding"] == BINDING
            answers.put({"notification": {"count": 3, "text": "Review is ready", "task": "T5"}})
            assert _receive(process.stdout) == {
                "jsonrpc": "2.0", "method": "notifications/claude/channel",
                "params": {"content": "[Agent Board] 3 items waiting."},
            }
            process.stdin.close()
            assert process.wait(timeout=2) == 0
            assert process.stdout.read() == process.stderr.read() == b""
        finally:
            answers.put(None)
            if process.poll() is None:
                process.kill()
