"""Validate and render the agent-facing channel presence projection."""

from collections.abc import Callable
from sys import float_info
from typing import Any, cast

from .agent_kinds import kind_label
from .client import InvalidResponse

type _Field = type | tuple[type, ...] | dict[str, _Field] | list[_Field]
_Object = dict[str, Any]
_Time = (int, float)
_OptionalTime = (int, float, type(None))
_OptionalText = (str, type(None))
_Position: dict[str, _Field] = {"holder": _OptionalText, "generation": int}
_CLAIM: dict[str, _Field] = {"claim": str, "task": str, "title": str, "state": str, "lease_until": _OptionalTime}
_REVIEW: dict[str, _Field] = {"task": str, "request_event": str, "picked_up": (bool, type(None))}
_AGENT: dict[str, _Field] = {
    "name": str, "kind": str, "team": str, "roles": [str], "helper_of": _OptionalText, "session": str,
    "ended_at": _OptionalTime, "last_seen_at": _OptionalTime, "status": str, "status_since": _OptionalTime,
    "waiting_since": _OptionalTime, "claims": [_CLAIM], "claims_more": bool, "reviews_owed": [_REVIEW],
    "unread": {"count": int, "capped": bool, "oldest_event": _OptionalText, "oldest_at": _OptionalTime},
    "pickup": {"source": str}, "archived": bool,
}
_NOT_LISTENING: dict[str, _Field] = {"idle_seconds": int, "oldest_event": str, "oldest_task": _OptionalText, "oldest_at": _Time}
_NOT_LISTENING_REASONS = frozenset({"action", "inbox_backlog"})
_PAGE: dict[str, _Field] = {
    "channel": str, "now": _Time, "quiet_after_seconds": int, "server_started_at": _Time,
    "lead": {**_Position, "status": _OptionalText}, "coordinators": [{**_Position, "team": str}],
    "agents": [_AGENT], "next_before": _OptionalText, "archived_hidden": int,
}
_COLUMNS = ("NAME", "KIND", "TEAM / ROLE", "STATUS", "CLAIM / REVIEW", "UNREAD", "PICKUP")


def _project(value: object, field: _Field) -> object:
    if isinstance(field, dict):
        if not isinstance(value, dict) or not field.keys() <= value.keys():
            raise InvalidResponse()
        return {name: _project(value[name], shape) for name, shape in field.items()}
    if isinstance(field, list):
        if not isinstance(value, list):
            raise InvalidResponse()
        return [_project(item, field[0]) for item in value]
    types = field if isinstance(field, tuple) else (field,)
    if type(value) not in types:
        raise InvalidResponse()
    if float in types and isinstance(value, (int, float)):
        # Relative times subtract two timestamps. Keep their difference finite.
        if not -float_info.max / 2 <= value <= float_info.max / 2:
            raise InvalidResponse()
    return value


def project_who(reply: dict[str, object]) -> dict[str, object]:
    """Validate required types and retain only approved presence fields."""
    page = cast(_Object, _project(reply, _PAGE))
    for raw, row in zip(cast(list[_Object], reply["agents"]), page["agents"], strict=True):
        if raw.get("tool_name") is not None:
            row["tool_name"] = _project(raw["tool_name"], str)
        if raw.get("not_listening") is not None:
            alert = cast(_Object, _project(raw["not_listening"], _NOT_LISTENING))
            reason = cast(_Object, raw["not_listening"]).get("reason", "action")
            if not isinstance(reason, str) or reason not in _NOT_LISTENING_REASONS:
                raise InvalidResponse()
            row["not_listening"] = {**alert, "reason": reason}
    return page


def _duration(seconds: float) -> str:
    minute, second = divmod(max(0, int(seconds)), 60)
    hour, minute = divmod(minute, 60)
    if hour:
        return f"{hour}h{minute}m" if minute else f"{hour}h"
    return f"{minute}m" if minute else f"{second}s"


def _status(row: _Object, now: float) -> str:
    status = str(row["status"])
    if row.get("not_listening") is not None:
        backlog = " (unread backlog)" if row["not_listening"].get("reason") == "inbox_backlog" else ""
        return f"not listening {_duration(row['not_listening']['idle_seconds'])}{backlog}"
    if row["archived"]:
        return f"archived, {_duration(now - row['last_seen_at'])} idle" if row["last_seen_at"] is not None else "archived"
    if status == "active" and row["last_seen_at"] is not None:
        return f"active, seen {_duration(now - row['last_seen_at'])} ago"
    since = row["waiting_since"] if status == "waiting" else row["status_since"]
    if status in {"waiting", "quiet"} and since is not None:
        return f"{status} {_duration(now - since)}"
    return status


def _row(row: _Object, now: float) -> tuple[str, ...]:
    roles = [f"helper of {row['helper_of']}" if role == "helper" and row["helper_of"] else role for role in row["roles"]]
    team = " · ".join([row["team"], *roles])
    claims = row["claims"]
    work = [f"{claim['claim']} {claim['task']} {claim['state']}" for claim in claims[:2]]
    if row["claims_more"] or len(claims) > 2:
        work.append("+ more claims")
    work.extend(f"review {review['task']}" for review in row["reviews_owed"])
    unread = row["unread"]
    unread_text = f"{unread['count']}{'+' if unread['capped'] else ''}"
    if unread["oldest_at"] is not None:
        unread_text += f" (oldest {_duration(now - unread['oldest_at'])})"
    return row["name"], kind_label(row["kind"], row.get("tool_name")), team, _status(row, now), ", ".join(work) or "-", unread_text, row["pickup"]["source"]


def _lead(lead: _Object, agents: list[_Object], now: float) -> str:
    holder = lead["holder"]
    if holder is None:
        return "no lead"
    member = next((row for row in agents if row["name"] == holder), None)
    kind = f" ({kind_label(member['kind'], member.get('tool_name'))})" if member is not None else ""
    status = _status(member, now) if member is not None else lead["status"]
    suffix = f": {status}" if status is not None else ""
    return f"lead {holder}{kind} gen {lead['generation']}{suffix}"


def render_who(page: dict[str, object], *, clean: Callable[[str], str]) -> str:
    """Format a validated page as a readable table with relative times."""
    data = cast(_Object, page)
    agents = data["agents"]
    now = data["now"]
    count = len(agents)
    rows = [_COLUMNS, *(tuple(map(clean, _row(agent, now))) for agent in agents)]
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    output = [
        clean(f"channel {data['channel']} · {_lead(data['lead'], agents, now)}"
              f" · server up {_duration(now - data['server_started_at'])} · {count} {'agent' if count == 1 else 'agents'}"),
        *("  ".join(item.ljust(width) for item, width in zip(row, widths, strict=True)).rstrip() for row in rows),
    ]
    quiet = data["quiet_after_seconds"]
    threshold = f"{quiet // 60} min" if quiet % 60 == 0 else f"{quiet} s"
    output.append(f"Quiet means no board request for over {threshold}. Presence does not change authority.")
    hidden = data["archived_hidden"]
    if hidden:
        output.append(f"{hidden} archived {'helper' if hidden == 1 else 'helpers'} hidden. Use --all to show them.")
    if data["next_before"] is not None:
        output.append(clean(f"More agents. Continue with --before {data['next_before']}."))
    return "\n".join(output)
