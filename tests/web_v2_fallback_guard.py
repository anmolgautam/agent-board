"""Surface unexpected degradation of typed event payloads in web v2 tests."""

import pytest


@pytest.fixture
def allow_legacy_payload_fallback():
    """Opt in for a test that deliberately creates a partial historical payload."""


@pytest.fixture(autouse=True)
def check_event_payload_fallback(request):
    if not request.node.path.name.startswith("test_web_v2_") or "allow_legacy_payload_fallback" in request.fixturenames:
        yield
        return

    capture = request.getfixturevalue("caplog")
    yield
    unexpected = [
        record.getMessage()
        for phase in ("setup", "call", "teardown")
        for record in capture.get_records(phase)
        if record.name == "agent_board.web_api.tasks" and record.getMessage().startswith("event_payload_invalid ")
    ]
    assert not unexpected, unexpected
