"""Run one command group until it exits or its wrapper closes the control pipe."""

from contextlib import suppress
import os
import selectors
import signal
import subprocess
import sys
from time import monotonic, sleep


REAP_SECONDS = 5.0


def _stop_group(job: subprocess.Popen[bytes]) -> int | None:
    deadline = monotonic() + REAP_SECONDS
    with suppress(ProcessLookupError):
        os.killpg(job.pid, signal.SIGKILL)
    try:
        code = job.wait(timeout=REAP_SECONDS)
    except subprocess.TimeoutExpired:
        return None
    # waitpid covers the direct child. Its same-group descendants may still be exiting.
    while True:
        try:
            os.killpg(job.pid, 0)
        except ProcessLookupError:
            return code if code >= 0 else 128 - code
        remaining = deadline - monotonic()
        if remaining <= 0:
            return None
        # Catch a descendant forked concurrently with the initial group kill.
        with suppress(ProcessLookupError):
            os.killpg(job.pid, signal.SIGKILL)
        sleep(min(0.02, remaining))


def _run(control: int, argv: list[str]) -> int | None:
    with selectors.DefaultSelector() as ready:
        ready.register(control, selectors.EVENT_READ)
        if ready.select(0):
            # Cancellation or wrapper death before exec.
            notice = os.read(control, 1)
            return 128 + (notice[0] if notice else signal.SIGKILL)
        try:
            job = subprocess.Popen(argv, process_group=0)  # noqa: S603 - argv is the caller's command
        except FileNotFoundError:
            return 127
        except (OSError, ValueError):
            return 126
        try:
            while job.poll() is None:
                if ready.select(0.05):
                    notice = os.read(control, 1)
                    if not notice:
                        break
                    with suppress(ProcessLookupError):
                        os.killpg(job.pid, notice[0])
        finally:
            status = _stop_group(job)
        return status


def main() -> int:
    """Acknowledge cleanup on a private fd, leaving the command's stdio intact."""
    control, result = map(int, sys.argv[1:3])
    status = _run(control, sys.argv[3:])
    if status is None:
        return 1
    # On wrapper death the read end is gone. Cleanup is already complete.
    with suppress(BrokenPipeError):
        os.write(result, bytes([status]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
