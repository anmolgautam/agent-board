"""Bounded spawned workers for tests that share a disposable SQLite file."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from multiprocessing import get_context
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess


SPAWN = get_context("spawn")
PROCESS_TIMEOUT = 10.0


@dataclass
class ChildProcess:
    """Message and process handles for one spawned test worker."""

    process: BaseProcess
    connection: Connection

    def receive(self) -> object:
        """Read one message or report a child failure outside contract assertions."""
        if not self.connection.poll(PROCESS_TIMEOUT):
            raise ChildProcessError("SQLite test worker sent no result before the deadline")
        try:
            return self.connection.recv()
        except EOFError as exc:
            raise ChildProcessError("SQLite test worker exited without a result") from exc

    def wait(self) -> None:
        """Require the worker to exit normally and within its deadline."""
        self.process.join(PROCESS_TIMEOUT)
        if self.process.exitcode != 0:
            raise ChildProcessError(f"SQLite test worker exit code: {self.process.exitcode}")

    def kill(self) -> None:
        """Kill and reap a child started by this test."""
        if self.process.is_alive():
            self.process.kill()
        self.process.join(PROCESS_TIMEOUT)
        if self.process.is_alive():
            raise ChildProcessError("SQLite test worker did not exit after kill")


@contextmanager
def spawn_worker(target: Callable[..., None], *args: object) -> Iterator[ChildProcess]:
    """Start a worker with its end of a private pipe, then reap it even on failure."""
    parent, child = SPAWN.Pipe()
    process = SPAWN.Process(target=target, args=(child, *args))
    with parent, child:
        process.start()
        worker = ChildProcess(process, parent)
        try:
            child.close()
            yield worker
        finally:
            worker.kill()
            process.close()
