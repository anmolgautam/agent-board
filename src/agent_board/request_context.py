"""Who one request comes from, fixed once after login."""

from dataclasses import dataclass, fields
import re
from typing import Literal, get_args

from .errors import InvalidInput
from .store_records import _CONNECTION_ID

PrincipalKind = Literal["person", "device", "agent", "helper", "system"]
Role = Literal["member", "admin", "none"]
Via = Literal["cli", "mcp", "web", "system", "unknown"]

# A board on this computer has one person and one device. Its workspace is ``LOCAL_SCOPE``.
LOCAL_PERSON = "u-local"
LOCAL_DEVICE = "d-local"

_OP_KEY = re.compile(r"[A-Za-z0-9._-]{8,48}")
_MAX_TEXT = 128
_TEXT_LIMITS = {"tool_kind": 40, "declared_model": 64}


@dataclass(frozen=True, slots=True, kw_only=True)
class RequestContext:
    """The one source of identity for a request. No field has a default: a missing one is an error, not a guess.

    It does not know whether the request writes, so it cannot require an ``op_key``.
    """

    workspace_id: str
    principal_kind: PrincipalKind
    principal_id: str
    person_id: str | None
    device_id: str | None
    agent: str | None
    role: Role
    board: str | None
    project_id: str | None
    via: Via
    connection_id: str | None
    tool_kind: str | None
    declared_model: str | None
    op_key: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.workspace_id, str) or not self.workspace_id.strip():
            raise InvalidInput(reason="workspace_required", why="workspace_required")
        for field in fields(self):
            value = getattr(self, field.name)
            if value is not None and not _is_text(value, _TEXT_LIMITS.get(field.name, _MAX_TEXT)):
                raise InvalidInput()
        kind = self.principal_kind
        by_agent = kind in {"agent", "helper"}
        if not (
            kind in get_args(PrincipalKind) and self.role in get_args(Role) and self.via in get_args(Via)
            and self.principal_id is not None
            and (self.person_id is not None or kind == "system")
            and (self.agent is not None) == by_agent
            and (self.device_id is None) == (self.via == "web" or kind == "system")
            and (self.device_id is not None or not by_agent)
            and (kind != "device" or self.principal_id == self.device_id)
            and (self.role != "admin" or kind == "person")
            and (self.role == "none") == (kind == "system")
            and (self.connection_id is None or (self.via == "mcp" and _CONNECTION_ID.fullmatch(self.connection_id)))
            and (self.op_key is None or _OP_KEY.fullmatch(self.op_key))
        ):
            raise InvalidInput()


def _is_text(value: object, limit: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit
