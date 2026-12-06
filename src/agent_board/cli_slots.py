"""Acquire a job slot without holding open a server worker while queued."""

import argparse
from time import monotonic, sleep

from .client import Client, InvalidResponse
from .errors import InvalidInput
from .store_slots import DEFAULT_WAIT, MAX_WAIT


def _line(row: dict[str, object]) -> str:
    name, status, agent = row.get("name"), row.get("status"), row.get("agent")
    ticket, expiry = row.get("ticket"), row.get("expires_at")
    if (not isinstance(name, str) or not name.isprintable() or status not in ("held", "waiting")
            or not isinstance(agent, str) or not agent.isprintable()
            or type(ticket) is not int or type(expiry) not in (int, float)):
        raise InvalidResponse()
    return f"{name} {status} {agent} until {expiry} (ticket {ticket})"


def execute(args: argparse.Namespace, client: Client) -> tuple[dict[str, object], str, int]:
    """Run an authenticated slot command, returning success only for a confirmed take."""
    if args.action == "who":
        page = client.request("GET", "/slots/who", after=args.after, limit=args.limit)
        rows = page.get("slots")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise InvalidResponse()
        lines = [_line(row) for row in rows]
        if page.get("next_after") is not None:
            lines.append(f"Continue with board slot who --after {page['next_after']}")
        return page, "\n".join(lines) or "No active slots.", 0
    if args.action == "release":
        result = client.request("POST", "/slots/release", name=args.name)
        return result, f"Released {args.name}.", 0

    wait = args.wait if args.wait is not None else DEFAULT_WAIT
    if not 0 <= wait <= MAX_WAIT:
        raise InvalidInput()
    deadline = monotonic() + wait
    result = client.request("POST", "/slots/take", name=args.name, ttl=args.ttl, wait=wait,
                            deadline=deadline if wait > 0 else None)
    interval = min(1.0, wait / 4)
    while result.get("status") == "waiting":
        ticket = result.get("ticket")
        if type(ticket) is not int:
            raise InvalidResponse()
        sleep(min(interval, max(0.0, deadline - monotonic())))
        if monotonic() >= deadline:
            result = {"status": "timeout"}
            break
        result = client.request("POST", "/slots/poll", name=args.name, ticket=ticket, deadline=deadline)
    if result.get("status") == "timeout":
        return result, f"Timed out waiting for {args.name}.", 1
    if result.get("status") != "held" or result.get("name") != args.name:
        raise InvalidResponse()
    return result, _line(result), 0
