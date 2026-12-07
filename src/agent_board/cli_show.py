"""board show: one event in full, as text or JSON."""
from __future__ import annotations

from datetime import UTC, datetime
import json
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from .client import Client

_BODY_KEYS = ("text", "question", "answer")


def _clean(text: str) -> str:
    """Drop control characters that could rewrite a terminal; keep newlines and tabs."""
    return "".join(char if char.isprintable() or char in "\n\t" else " " for char in text)


def _value(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def render(event: dict[str, object]) -> str:
    """Format every field of an event; the body is never shortened."""
    raw = event.get("data")
    data = raw if isinstance(raw, dict) else {}
    recipients = event.get("recipients")
    created = event.get("created_at")
    stamp = (
        datetime.fromtimestamp(created, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        if isinstance(created, (int, float)) and not isinstance(created, bool) else "-"
    )
    head = [f"{event.get('id')} {event.get('type')} by {event.get('author') or 'system'}"]
    if event.get("task_id"):
        head.append(f"task {event['task_id']}")
    elif event.get("subject"):
        head.append(f"in {event['subject']}")
    if event.get("state"):
        head.append(f"state {event['state']}")
    if event.get("cause"):
        head.append(f"cause {event['cause']}")
    names = ", ".join(str(name) for name in recipients) if isinstance(recipients, list) else ""
    lines = [" | ".join(head), f"at {stamp} | to {names or '-'}"]
    lines += [f"{key}: {_value(data[key])}" for key in sorted(data) if key not in _BODY_KEYS]
    body = [str(data[key]) for key in _BODY_KEYS if key in data]
    if body:
        lines += ["", *body]
    return _clean("\n".join(lines))


def fetch(client: Client, event_id: str) -> tuple[dict[str, object], str]:
    """Read one event through the board API and return its JSON record and text form."""
    event = client.request("GET", f"/events/{quote(event_id, safe='')}")
    return event, render(event)
