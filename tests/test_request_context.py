"""Who a request comes from, and the refusal names that go with it."""

from io import BytesIO
import json
from urllib.error import HTTPError
from urllib.request import OpenerDirector, Request

import pytest

from agent_board import errors
from agent_board.client import Client
from agent_board.errors import BoardError, IdentityConflict, InvalidInput, InvalidTransition, NotAllowed
from agent_board.server_errors import STATUS_BY_CODE, refusal

NEW_CODES = [
    ("MembershipUnchecked", "membership_unchecked", 503),
    ("ResyncRequired", "resync_required", 409),
    ("ReservationExpired", "reservation_expired", 409),
    ("StartCommitUnavailable", "start_commit_unavailable", 409),
]
NEW_REASONS = [
    (InvalidInput, "workspace_required", 400),
    (InvalidInput, "op_key_expired", 400),
    (InvalidInput, "cursor_invalid", 400),
    (InvalidInput, "setting_too_loose", 400),
    (IdentityConflict, "as_mismatch", 409),
    (NotAllowed, "agent_limit", 403),
    (NotAllowed, "tool_not_allowed", 403),
    (NotAllowed, "model_not_allowed", 403),
    (NotAllowed, "model_not_reported", 403),
    (NotAllowed, "fetch_required", 403),
    (NotAllowed, "approval_required", 403),
    (InvalidTransition, "approval_void", 409),
]


def _through_the_wire(monkeypatch: pytest.MonkeyPatch, error: BoardError) -> tuple[int, BoardError]:
    """Encode a refusal as the server does and return its status with what the client raises for it."""
    status, body, _ = refusal(error, "/fixture")

    def answer(_self: OpenerDirector, request: Request, *, timeout: float) -> None:
        raise HTTPError(request.full_url, status, "refused", None, BytesIO(json.dumps(body).encode()))  # type: ignore[arg-type]

    monkeypatch.setattr(OpenerDirector, "open", answer)
    with pytest.raises(BoardError) as refused:
        Client().request("GET", "/whoami")
    return status, refused.value


@pytest.mark.parametrize(("name", "code", "status"), NEW_CODES)
def test_a_new_error_has_its_status_and_fixed_text(name: str, code: str, status: int) -> None:
    error = getattr(errors, name)
    assert issubclass(error, BoardError) and error.code == code
    assert STATUS_BY_CODE[code] == status
    assert refusal(error("private text", why=code, detail="private"), "/fixture")[:2] == (status, {"error": code, "why": code})
    line = errors.why_line(code, code)
    assert line is not None and line.startswith(f"{code}: ") and " Fix: " in line


@pytest.mark.parametrize(("error", "reason", "status"), NEW_REASONS)
def test_a_new_reason_is_approved_and_reaches_the_client(
    monkeypatch: pytest.MonkeyPatch, error: type[BoardError], reason: str, status: int,
) -> None:
    found, raised = _through_the_wire(monkeypatch, error("private text", reason=reason, why=reason, detail="private"))
    assert (found, type(raised), raised.details) == (status, error, {"reason": reason, "why": reason})
    line = errors.why_line(error.code, reason)
    assert line is not None and line.startswith(f"{error.code}: ") and " Fix: " in line


@pytest.mark.parametrize("reason", ["unknown_name", "approval_void", ["agent_limit"], None])
def test_a_reason_not_approved_for_its_code_is_still_dropped(monkeypatch: pytest.MonkeyPatch, reason: object) -> None:
    status, raised = _through_the_wire(monkeypatch, NotAllowed(reason=reason, why=reason))
    assert (status, type(raised), raised.details) == (403, NotAllowed, {})
