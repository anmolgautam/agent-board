"""Who a request comes from, and the refusal names that go with it."""

from dataclasses import FrozenInstanceError, fields
from io import BytesIO
import json
from urllib.error import HTTPError
from urllib.request import OpenerDirector, Request

import pytest

from agent_board import errors
from agent_board.client import Client, InvalidResponse
from agent_board.errors import BoardError, IdentityConflict, InvalidInput, InvalidTransition, NotAllowed
from agent_board.request_context import LOCAL_DEVICE, LOCAL_PERSON, RequestContext
from agent_board.server_errors import STATUS_BY_CODE, refusal
from agent_board.store_tx import LOCAL_SCOPE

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


@pytest.mark.parametrize(("name", "code", "status"), NEW_CODES)
def test_a_new_error_reaches_the_client_as_its_own_class(
    monkeypatch: pytest.MonkeyPatch, name: str, code: str, status: int,
) -> None:
    error = getattr(errors, name)
    found, raised = _through_the_wire(monkeypatch, error("private text", why=code, detail="private"))
    assert (found, type(raised), raised.code, raised.details) == (status, error, code, {"why": code})


def test_an_unknown_error_is_still_an_invalid_response(monkeypatch: pytest.MonkeyPatch) -> None:
    class Unlisted(BoardError):
        code = "not_a_listed_code"

    status, raised = _through_the_wire(monkeypatch, Unlisted("private text", why="membership_unchecked"))
    assert (status, type(raised), raised.details) == (500, InvalidResponse, {})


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


AGENT: dict[str, object] = {
    "workspace_id": "w-1", "principal_kind": "agent", "principal_id": "a-1", "person_id": "u-1", "device_id": "d-1",
    "agent": "builder-1", "role": "member", "board": None, "project_id": None, "via": "cli", "connection_id": None,
    "tool_kind": None, "declared_model": None, "op_key": None,
}
HELPER = AGENT | {"principal_kind": "helper"}
PERSON = AGENT | {"principal_kind": "person", "principal_id": "u-1", "device_id": None, "agent": None, "via": "web"}
DEVICE = AGENT | {"principal_kind": "device", "principal_id": "d-1", "agent": None}
SYSTEM = AGENT | {"principal_kind": "system", "principal_id": "system", "person_id": None, "device_id": None,
                  "agent": None, "role": "none", "via": "system"}
MCP = AGENT | {"via": "mcp", "connection_id": "c-0123456789ab"}
LIMITS = {name: {"tool_kind": 40, "declared_model": 64}.get(name, 128) for name in AGENT}


def _context(values: dict[str, object]) -> RequestContext:
    return RequestContext(**values)  # type: ignore[arg-type]


def test_the_fields_are_the_agreed_ones_in_order() -> None:
    assert [field.name for field in fields(RequestContext)] == list(AGENT)


@pytest.mark.parametrize("name", AGENT)
def test_no_field_has_a_default(name: str) -> None:
    with pytest.raises(TypeError, match=name):
        _context({key: value for key, value in AGENT.items() if key != name})


def test_fields_are_given_by_name() -> None:
    with pytest.raises(TypeError):
        RequestContext(*AGENT.values())  # type: ignore[call-arg]


def test_a_context_cannot_be_changed() -> None:
    context = _context(AGENT)
    with pytest.raises(FrozenInstanceError):
        context.role = "admin"  # type: ignore[misc]
    assert not hasattr(context, "__dict__")


def test_the_local_board_has_one_person_and_one_device() -> None:
    assert (LOCAL_PERSON, LOCAL_DEVICE) == ("u-local", "d-local")
    local = AGENT | {"workspace_id": LOCAL_SCOPE.workspace_id, "person_id": LOCAL_PERSON, "device_id": LOCAL_DEVICE}
    assert _context(local).workspace_id == "w-local"


@pytest.mark.parametrize("values", [
    AGENT, HELPER, PERSON, SYSTEM, MCP,
    PERSON | {"role": "admin"},
    PERSON | {"principal_id": "owner", "device_id": "d-local", "role": "admin", "via": "cli"},
    MCP | {"connection_id": None},
    AGENT | {"via": "unknown"},
    AGENT | {"board": "main", "project_id": "p-1", "tool_kind": "codex", "declared_model": "model-x"},
    AGENT | {"op_key": "Aa0._-xx"},
    AGENT | {"op_key": "k" * 48},
])
def test_an_agreed_context_is_accepted(values: dict[str, object]) -> None:
    context = _context(values)
    assert {name: getattr(context, name) for name in AGENT} == values


@pytest.mark.parametrize("workspace", ["", "  ", None, 7])
def test_a_context_needs_a_workspace(workspace: object) -> None:
    with pytest.raises(InvalidInput) as refused:
        _context(AGENT | {"workspace_id": workspace})
    assert refused.value.details == {"reason": "workspace_required", "why": "workspace_required"}


@pytest.mark.parametrize("values", [
    AGENT | {"principal_kind": "owner"}, AGENT | {"principal_kind": None}, AGENT | {"principal_kind": ["agent"]},
    AGENT | {"role": "owner"}, AGENT | {"role": None},
    AGENT | {"via": "browser"}, AGENT | {"via": None},
    AGENT | {"principal_id": None}, AGENT | {"principal_id": " "},
    AGENT | {"person_id": None}, HELPER | {"person_id": None}, PERSON | {"person_id": None},
    AGENT | {"agent": None}, HELPER | {"agent": None}, PERSON | {"agent": "builder-1"}, SYSTEM | {"agent": "builder-1"},
    AGENT | {"device_id": None}, HELPER | {"device_id": None}, SYSTEM | {"device_id": "d-1"},
    AGENT | {"role": "admin"}, HELPER | {"role": "admin"}, SYSTEM | {"role": "admin"},
    AGENT | {"role": "none"}, HELPER | {"role": "none"}, PERSON | {"role": "none"}, SYSTEM | {"role": "member"},
    AGENT | {"connection_id": "c-0123456789ab"}, MCP | {"connection_id": "c-0123456789AB"},
    MCP | {"connection_id": "c-0123456789ab\n"}, MCP | {"connection_id": "c-1"},
    AGENT | {"op_key": "k" * 7}, AGENT | {"op_key": "k" * 49}, AGENT | {"op_key": "with space"},
    AGENT | {"op_key": "newline-1\n"}, AGENT | {"op_key": ""}, AGENT | {"op_key": 12345678},
    AGENT | {"board": 7}, AGENT | {"board": ""}, AGENT | {"tool_kind": " "},
])
def test_a_context_outside_the_rules_is_refused(values: dict[str, object]) -> None:
    with pytest.raises(InvalidInput) as refused:
        _context(values)
    assert refused.value.details == {}


@pytest.mark.parametrize("values", [
    PERSON,
    PERSON | {"device_id": "d-1", "via": "cli"},
    PERSON | {"device_id": "d-local", "via": "unknown"},
    AGENT | {"via": "unknown"},
    HELPER | {"via": "mcp"},
    SYSTEM,
])
def test_a_device_is_named_away_from_the_page_and_the_system(values: dict[str, object]) -> None:
    assert _context(values).device_id == values["device_id"]


@pytest.mark.parametrize("values", [
    PERSON | {"device_id": "d-1"},
    PERSON | {"via": "cli"}, PERSON | {"via": "unknown"},
    AGENT | {"via": "web"}, HELPER | {"via": "web"},
    AGENT | {"via": "web", "device_id": None}, HELPER | {"via": "web", "device_id": None},
    AGENT | {"via": "mcp", "device_id": None},
    SYSTEM | {"device_id": "d-1"}, SYSTEM | {"via": "web", "device_id": "d-1"},
])
def test_a_missing_or_surplus_device_is_refused(values: dict[str, object]) -> None:
    with pytest.raises(InvalidInput) as refused:
        _context(values)
    assert refused.value.details == {}


@pytest.mark.parametrize("values", [DEVICE, DEVICE | {"op_key": "retry-01", "tool_kind": "codex", "declared_model": "model-x"}])
def test_a_device_login_acts_as_itself(values: dict[str, object]) -> None:
    context = _context(values)
    assert (context.principal_kind, context.principal_id, context.device_id, context.person_id) == ("device", "d-1", "d-1", "u-1")


@pytest.mark.parametrize("change", [
    {"role": "admin"}, {"role": "none"},
    {"agent": "builder-1"},
    {"via": "web"}, {"via": "web", "device_id": None},
    {"principal_id": "d-2"}, {"principal_id": "u-1"},
    {"person_id": None},
])
def test_a_device_login_is_only_a_member_with_its_own_id_and_person(change: dict[str, object]) -> None:
    with pytest.raises(InvalidInput) as refused:
        _context(DEVICE | change)
    assert refused.value.details == {}


@pytest.mark.parametrize("name", ["workspace_id", "principal_id", "person_id", "device_id", "agent", "board",
                                  "project_id", "tool_kind", "declared_model"])
def test_text_has_a_length_limit(name: str) -> None:
    longest = "x" * LIMITS[name]
    assert getattr(_context(AGENT | {name: longest}), name) == longest
    with pytest.raises(InvalidInput):
        _context(AGENT | {name: longest + "x"})
