"""Retry policy for the Unix client pickup and wake endpoints."""

from urllib.error import URLError

import pytest

from agent_board import client
from agent_board.errors import Busy, StalePickup
from agent_board.store_identity import Session
from test_client import _failure, transport  # noqa: F401


@pytest.mark.parametrize("path", ["/events/e-107/pickup", "/wake/disable", "/wake/parent-route"])
def test_transport_retries_only_idempotent_pickup_or_wake_writes(transport, monkeypatch, path):
    calls, outcomes = transport
    monkeypatch.setattr(client, "sleep", lambda seconds: None)
    outcomes.extend((lambda request: URLError(ConnectionResetError()), {"ok": True}))
    selected = client.Client(session=Session("codex-rev", "abc", "fixture-proof"))
    assert selected.request("POST", path) == {"ok": True}
    assert [request.selector for request in calls] == [path, path]


@pytest.mark.parametrize("path", ["/wake/enable", "/wake/approve", "/wake/confirm", "/events/arbitrary/pickup"])
def test_transport_marks_other_writes_ambiguous_without_replaying(transport, path):
    calls, outcomes = transport
    outcomes.extend((lambda request: URLError(ConnectionResetError()), {"ok": True}))
    selected = client.Client(session=Session("codex-rev", "abc", "fixture-proof"))
    with pytest.raises(Busy) as refused:
        selected.request("POST", path)
    assert refused.value.details["ambiguous_write"] is True
    assert [request.selector for request in calls] == [path]


def test_stale_pickup_code_maps_to_typed_client_error(transport):
    _, outcomes = transport
    outcomes.append(lambda request: _failure(request, 409, error="stale_pickup"))
    selected = client.Client(session=Session("codex-rev", "abc", "fixture-proof"))
    with pytest.raises(StalePickup):
        selected.request("POST", "/events/e-107/pickup")
