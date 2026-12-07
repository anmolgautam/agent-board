"""board run: run a command while renewing the task claim, and stop it when the claim ends."""
from __future__ import annotations

from contextlib import suppress
import math
import os
import signal
import subprocess
from time import monotonic, sleep, time
from typing import TYPE_CHECKING

from .client import InvalidResponse
from .errors import BoardError, ClaimLost, NotAllowed, SandboxDenied, SessionReplaced
from .store import LEASE_SECONDS

if TYPE_CHECKING:
    from .cli import _Output, _Session

_RUN_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
_CHILD_GRACE_SECONDS = 5.0
_RENEW_RETRY_SECONDS = 0.1


class _CommandFailed(BoardError):
    code = "command_failed"


class LeaseExpired(ClaimLost):
    """The last confirmed lease ran out before a renewal succeeded."""


class _RunTimeout(BoardError):
    code = "run_timeout"


class _RunSignal(Exception):
    def __init__(self, sig: signal.Signals) -> None:
        self.sig = sig


def _exit_status(returncode: int) -> int:
    return returncode if returncode >= 0 else 128 - returncode


def _stop_child(child: subprocess.Popen[bytes], sig: signal.Signals) -> None:
    deadline = monotonic() + _CHILD_GRACE_SECONDS
    try:
        os.killpg(child.pid, sig)
        child.wait(timeout=_CHILD_GRACE_SECONDS)
        # The leader may exit before the rest of its process group.
        while (remaining := deadline - monotonic()) > 0:
            os.killpg(child.pid, 0)
            sleep(min(0.05, remaining))
    except (ProcessLookupError, subprocess.TimeoutExpired):
        pass
    finally:
        # A descendant may have ignored the initial signal after the leader exited.
        with suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        with suppress(subprocess.TimeoutExpired):
            child.wait(timeout=1)


def _lease_deadline(reply: dict[str, object]) -> float:
    from .cli import _field

    deadline = _field(reply, "lease_until")
    if deadline is None:
        return monotonic() + LEASE_SECONDS
    if isinstance(deadline, bool) or not isinstance(deadline, (float, int)) or not math.isfinite(deadline):
        raise InvalidResponse()
    return monotonic() + max(0.0, deadline - time())


def wait_with_renewals(
    child: subprocess.Popen[bytes], session: _Session, task: str, claim: str, deadline: float,
    *, runtime_deadline: float = math.inf,
) -> int:
    retrying = False
    while True:
        bound = min(deadline, runtime_deadline)
        now = monotonic()
        if now >= bound:
            raise _RunTimeout() if runtime_deadline <= deadline else LeaseExpired()
        interval = _RENEW_RETRY_SECONDS if retrying else (deadline - now) / 3
        try:
            return _exit_status(child.wait(timeout=min(interval, bound - now)))
        except subprocess.TimeoutExpired:
            pass
        if monotonic() >= bound:
            raise _RunTimeout() if runtime_deadline <= deadline else LeaseExpired()
        try:
            reply = session.task_request("POST", task, "renew", claim_id=claim, deadline=bound)
            deadline = _lease_deadline(reply)
        except (ClaimLost, NotAllowed, SandboxDenied, SessionReplaced):
            raise
        except BoardError:
            retrying = True
        else:
            retrying = False


def run(session: _Session, task: str, argv: list[str], output: _Output, *, max_seconds: float) -> int:
    """Run a command in its own process group, renewing the claim until it exits."""
    from .cli import _text

    try:
        live = session.check_claim(task, action="renew")
        claim = _text(live, "id")
        deadline = _lease_deadline(live)
    except ClaimLost as error:
        output.error(error)
        return 1

    child: subprocess.Popen[bytes] | None = None
    received: signal.Signals | None = None
    stop_with: signal.Signals | None = None
    previous = {}

    def interrupted(number: int, frame: object) -> None:
        nonlocal received
        if received is None:
            received = signal.Signals(number)
            # During Popen, defer raising until the child handle is available.
            if child is not None:
                raise _RunSignal(received)

    try:
        for sig in _RUN_SIGNALS:
            previous[sig] = signal.signal(sig, interrupted)
        try:
            runtime_deadline = monotonic() + max_seconds
            child = subprocess.Popen(argv, start_new_session=True)
        except (OSError, ValueError):
            raise _CommandFailed() from None
        if received is not None:
            raise _RunSignal(received)
        return wait_with_renewals(child, session, task, claim, deadline, runtime_deadline=runtime_deadline)
    except _RunSignal as error:
        stop_with = error.sig
        return 128 + error.sig
    except _RunTimeout as error:
        stop_with = signal.SIGTERM
        output.error(error)
        return 124
    except ClaimLost as error:
        stop_with = signal.SIGTERM
        output.error(error)
        return 1
    finally:
        active, child = child, None
        try:
            if active is not None and (stop_with is not None or active.returncode is None):
                _stop_child(active, stop_with or signal.SIGTERM)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
