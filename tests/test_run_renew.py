"""`board run` stops renewing at once when the board refuses the renewal outright."""

import subprocess

import pytest

from agent_board import cli_run
from agent_board.errors import Busy, ClaimLost, NotAllowed


class _RunningChild:
    def wait(self, *, timeout):
        raise subprocess.TimeoutExpired("child", timeout)


class _Refusing:
    def __init__(self, error):
        self.error = error
        self.calls = 0

    def task_request(self, *args, **kwargs):
        self.calls += 1
        raise self.error


@pytest.mark.parametrize("error", [NotAllowed(), ClaimLost()])
def test_renewal_refusal_stops_the_wait_after_one_attempt(monkeypatch, error):
    clock = iter(float(tick) for tick in range(1000))
    monkeypatch.setattr(cli_run, "monotonic", lambda: next(clock))
    session = _Refusing(error)
    with pytest.raises(type(error)):
        cli_run.wait_with_renewals(_RunningChild(), session, "T1", "c-1", 50.0)
    assert session.calls == 1


def test_a_busy_board_is_still_retried(monkeypatch):
    clock = iter(float(tick) for tick in range(1000))
    monkeypatch.setattr(cli_run, "monotonic", lambda: next(clock))
    session = _Refusing(Busy())
    with pytest.raises(cli_run.LeaseExpired):
        cli_run.wait_with_renewals(_RunningChild(), session, "T1", "c-1", 5.0)
    assert session.calls > 1
