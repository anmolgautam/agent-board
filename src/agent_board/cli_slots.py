"""Acquire a job slot without holding open a server worker while queued."""

import argparse
from contextlib import ExitStack, suppress
import os
import signal
import subprocess
import sys
from types import FrameType
from typing import BinaryIO
from uuid import uuid4
from time import monotonic, sleep

from . import slot_supervisor
from .client import Client, InvalidResponse
from .errors import BoardError, InvalidInput, SlotLost
from .store_slots import DEFAULT_WAIT, MAX_TTL, MAX_WAIT


class SlotReapFailed(BoardError):
    """The supervisor could not confirm that the job group stopped."""

    code = "slot_reap_failed"


def _pipe(resources: ExitStack) -> tuple[BinaryIO, BinaryIO]:
    read_fd, write_fd = os.pipe()
    return (resources.enter_context(os.fdopen(read_fd, "rb", buffering=0)),
            resources.enter_context(os.fdopen(write_fd, "wb", buffering=0)))


def _line(row: dict[str, object]) -> str:
    name, status, agent = row.get("name"), row.get("status"), row.get("agent")
    ticket, expiry = row.get("ticket"), row.get("expires_at")
    if (not isinstance(name, str) or not name.isprintable() or status not in ("held", "waiting")
            or not isinstance(agent, str) or not agent.isprintable()
            or type(ticket) is not int or type(expiry) not in (int, float)):
        raise InvalidResponse()
    return f"{name} {status} {agent} until {expiry} (ticket {ticket})"


def who(args: argparse.Namespace, client: Client) -> dict[str, object]:
    """Fetch one slot page using the caller's authenticated client."""
    return client.request("GET", "/slots/who", after=args.after, limit=args.limit)


def render_page(page: dict[str, object]) -> str:
    """Render the scoped page or the host's board-wide page."""
    rows = page.get("slots")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise InvalidResponse()
    lines = [_line(row) for row in rows]
    if page.get("next_after") is not None:
        lines.append(f"Continue with board slot who --after {page['next_after']}")
    return "\n".join(lines) or "No active slots."


class _Invocation:
    def __init__(self, name: str, client: Client) -> None:
        self.name = name
        self.client = client
        self.attempt = uuid4().hex
        self.control: BinaryIO | None = None
        self.can_withdraw = True
        self.forwarded = False
        self.received = 0
        self.stop_at = 0.0
        self.sleeping = False

    def interrupt(self, number: int, frame: FrameType | None) -> None:
        if self.received:
            return
        self.received = number
        self.stop_at = monotonic() + 5
        if self.control is not None:
            self.forward_signal()
        elif self.sleeping:
            raise KeyboardInterrupt

    def forward_signal(self) -> None:
        if self.control is not None and self.received and not self.forwarded:
            self.forwarded = True
            with suppress(BrokenPipeError):
                self.control.write(bytes([self.received]))

    def request(self, action: str, *, deadline: float | None = None, **fields: object) -> dict[str, object]:
        return self.client.request("POST", "/slots/" + action, name=self.name, attempt=self.attempt, deadline=deadline, **fields)

    def acquire(self, args: argparse.Namespace, wait: int) -> dict[str, object]:
        deadline = monotonic() + wait
        result = self.request("take", ttl=args.ttl, wait=wait, deadline=deadline if wait else None)
        while result.get("status") == "waiting" and not self.received:
            ticket, interval = result.get("ticket"), result.get("poll_after")
            if type(ticket) is not int or type(interval) is not int or not 1 <= interval <= 5:
                raise InvalidResponse()
            self.sleeping = True
            try:
                if not self.received:
                    sleep(min(interval, wait / 4, max(0.0, deadline - monotonic())))
            finally:
                self.sleeping = False
            if monotonic() >= deadline or self.received:
                return {"status": "timeout"}
            result = self.request("poll", ticket=ticket, deadline=deadline)
        return result

    def run(self, argv: list[str], ticket: int, ttl: int) -> int:
        # The send time is a conservative lower bound on the server's renewal time.
        # Reserve time to stop the process group before a failed renewal's lease lapses.
        def heartbeat(deadline: float) -> float:
            sent = monotonic()
            reply = self.request("renew", ticket=ticket, deadline=deadline)
            if reply.get("status") != "held" or reply.get("ticket") != ticket or reply.get("ttl") != ttl:
                raise InvalidResponse()
            if monotonic() >= sent + ttl * 2 / 3:
                raise SlotLost()
            return sent

        confirmed = heartbeat(monotonic() + ttl * 2 / 3)
        if self.received:
            return 128 + self.received
        with ExitStack() as resources:
            control_in, control_out = _pipe(resources)
            result_in, result_out = _pipe(resources)
            os.set_blocking(result_in.fileno(), False)
            command = [sys.executable, "-I", "-S", slot_supervisor.__file__,
                       str(control_in.fileno()), str(result_out.fileno()), *argv]
            supervisor = subprocess.Popen(  # noqa: S603 - fixed interpreter and supervisor, argv passed verbatim
                command, pass_fds=(control_in.fileno(), result_out.fileno()), start_new_session=True,
            )
            # Only this process owns control_out. EOF survives SIGKILL as well as orderly shutdown.
            self.can_withdraw = False
            control_in.close()
            result_out.close()
            self.control = control_out
            try:
                self.forward_signal()  # Includes a signal received during spawn.
                while True:
                    now = monotonic()
                    if self.received and now >= self.stop_at:
                        break
                    delay = confirmed + ttl / 3 - now
                    if delay <= 0:
                        if now >= confirmed + ttl * 2 / 3:
                            raise SlotLost()
                        confirmed = heartbeat(confirmed + ttl * 2 / 3)
                        continue
                    try:
                        supervisor.wait(timeout=min(delay, 1))
                    except subprocess.TimeoutExpired:
                        continue
                    break
            except BoardError as error:
                print(f"Slot renewal failed ({error.code}). Stopping the command.", file=sys.stderr)
            finally:
                self.control = None
                control_out.close()
                try:
                    exitcode = supervisor.wait(timeout=slot_supervisor.REAP_SECONDS + 1)
                    receipt = result_in.read(1)
                except (OSError, subprocess.TimeoutExpired):
                    raise SlotReapFailed() from None
                if exitcode != 0 or not receipt:
                    raise SlotReapFailed()
                self.can_withdraw = True
            return receipt[0]


def execute(args: argparse.Namespace, client: Client) -> tuple[dict[str, object], str, int]:
    """Acquire, run under, release or inspect a named job slot."""
    if args.action == "who":
        page = who(args, client)
        return page, render_page(page), 0
    if args.action == "release":
        result = client.request("POST", "/slots/release", name=args.name)
        return result, f"Released {args.name}.", 0

    wait = args.wait if args.wait is not None else DEFAULT_WAIT
    if not 0 <= wait <= MAX_WAIT:
        raise InvalidInput()
    invocation = _Invocation(args.name, client)
    previous = {}
    keep = False
    try:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            previous[sig] = signal.signal(sig, invocation.interrupt)
        result = invocation.acquire(args, wait)
        if invocation.received:
            return {}, "", 128 + invocation.received
        if result.get("status") == "timeout":
            return result, f"Timed out waiting for {args.name}.", 1
        if result.get("status") != "held" or result.get("name") != args.name:
            raise InvalidResponse()
        line = _line(result)
        if args.action == "take":
            keep = True
            return result, line, 0
        ttl, ticket = result.get("ttl"), result.get("ticket")
        if type(ticket) is not int or type(ttl) is not int or not 1 <= ttl <= MAX_TTL:
            raise InvalidResponse()
        return {}, "", invocation.run(args.argv, ticket, ttl)
    except KeyboardInterrupt:
        return {}, "", 128 + (invocation.received or signal.SIGINT)
    finally:
        try:
            if not keep and invocation.can_withdraw:
                try:
                    invocation.request("withdraw")
                except BoardError as error:
                    # Preserve the child's exit code or the original error on an unreachable board.
                    print(f"Slot cleanup failed ({error.code}). The ticket will expire.", file=sys.stderr)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
