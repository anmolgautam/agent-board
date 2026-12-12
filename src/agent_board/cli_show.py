"""board show: one event in full, as text or JSON."""
from __future__ import annotations

from datetime import UTC, datetime
import json
import re
from typing import TYPE_CHECKING
from urllib.parse import quote

from .client import InvalidResponse
from .store_attachments import MAX_FILES
from .store_common import MAX_PAGE_SIZE

if TYPE_CHECKING:
    from .client import Client

_ATTACHMENT_ID = re.compile(r"a-[1-9][0-9]{0,18}")
_BODY_KEYS = ("text", "question", "answer")


def _clean(text: str) -> str:
    """Drop control characters that could rewrite a terminal; keep newlines and tabs."""
    return "".join(char if char.isprintable() or char in "\n\t" else " " for char in text)


def _value(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def attachment_labels(event: dict[str, object]) -> list[str]:
    """Return bounded one-line names and IDs for terminal display."""
    files = event.get("attachments")
    if not isinstance(files, list):
        return []
    labels = []
    for item in files[:MAX_FILES]:
        if not isinstance(item, dict):
            continue
        identifier, filename = item.get("id"), item.get("filename")
        if isinstance(identifier, str) and _ATTACHMENT_ID.fullmatch(identifier) and isinstance(filename, str):
            name = "".join(char if char.isprintable() else " " for char in filename[:120])
            state = " (pruned)" if item.get("availability") == "pruned" else ""
            labels.append(f"{identifier} {name}{state}")
    return labels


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
    lines.extend(f"attachment: {label}" for label in attachment_labels(event))
    body = [str(data[key]) for key in _BODY_KEYS if key in data]
    if body:
        lines += ["", *body]
    return _clean("\n".join(lines))


def fetch(client: Client, event_id: str) -> tuple[dict[str, object], str]:
    """Read one event through the board API and return its JSON record and text form."""
    event = client.request("GET", f"/events/{quote(event_id, safe='')}")
    return event, render(event)


def prune_plan(result: dict[str, object], *, confirmed: bool) -> str:
    """Format a preview token, eligible references, and the next owner prune window."""
    refs, size, token = (result.get(key) for key in ("references", "logical_bytes", "token"))
    if (
        not isinstance(refs, list) or len(refs) > MAX_PAGE_SIZE
        or any(not isinstance(ref, str) or _ATTACHMENT_ID.fullmatch(ref) is None for ref in refs)
        or type(size) is not int or size < 0
        or not isinstance(token, str) or re.fullmatch(r"[a-f0-9]{64}", token) is None
    ):
        raise InvalidResponse()
    verb = "Pruned" if confirmed else "Preview"
    status = f"{verb}: {len(refs)} attachments, {size} bytes"
    lines = [status, *refs]
    if not confirmed:
        lines.append(f"Confirm with --confirm {token}")
    return "\n".join(lines)
