import sys

import pytest

from agent_board import cli, client
from agent_board.clock import FakeClock
from agent_board.errors import SessionReplaced
from agent_board.store_identity import Session


TIMEOUT = {"timeout": True}
ENTRIES = {"entries": [{"id": "e-1", "task_id": "T1", "type": "post",
                       "author": "observer", "data": {"text": "Ready for review"}}]}


@pytest.fixture
def inbox(monkeypatch, capsys):
    clock = FakeClock()
    monkeypatch.setattr(cli, "monotonic", clock.now)
    monkeypatch.setattr(cli, "sleep", clock.advance)
    monkeypatch.setattr(cli.Paths, "read_session", lambda *args: Session("worker", "abc", "unused"))

    def run(args, replies, *, early_timeout=False):
        calls = []
        responses = iter(replies)

        def request(client, method, path, *, timeout, deadline=None):
            assert (method, path) == ("GET", "/wait")
            calls.append(timeout)
            reply = next(responses)
            if isinstance(reply, Exception):
                raise reply
            if reply == TIMEOUT and not early_timeout:
                clock.advance(timeout)
            return reply

        monkeypatch.setattr(cli.Client, "request", request)
        monkeypatch.setattr(sys, "argv", ["board", "--as", "worker@abc", *args])
        status = cli.main()
        return status, capsys.readouterr(), calls

    return run


@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_listen_delivers_only_entries_in_wait_format(inbox, flags):
    _, expected, _ = inbox(["wait", "--for-me", *flags], [ENTRIES])
    status, output, calls = inbox(["listen", *flags], [TIMEOUT, TIMEOUT, ENTRIES])
    assert (status, output, calls) == (0, expected, [30, 30, 30])


@pytest.mark.parametrize("reply", [ENTRIES, TIMEOUT], ids=["entries", "empty"])
def test_zero_duration_polls_once_like_wait(inbox, reply):
    expected_status, expected_output, _ = inbox(["wait", "--for-me", "--timeout", "0"], [reply])
    status, output, calls = inbox(["listen", "--timeout", "0"], [reply])
    assert (status, output, calls) == (expected_status, expected_output, [0])


def test_replaced_ends_listen_immediately(inbox):
    status, output, calls = inbox(["listen"], [{"replaced": True}])
    assert (status, output.out, calls) == (1, "replaced\n", [30])


@pytest.mark.parametrize(("args", "expected"), [
    ([], [30] * 20),
    (["--timeout", "65s"], [30, 30, 5]),
    (["--timeout", "60m"], [30] * 120),
])
def test_empty_waits_consume_overall_budget(inbox, args, expected):
    status, output, calls = inbox(["listen", *args], [TIMEOUT] * len(expected))
    assert (status, output.out, calls) == (1, "timeout\n", expected)


def test_early_timeout_pads_the_final_poll(inbox, monkeypatch):
    sleeps = []
    advance = cli.sleep

    def record_sleep(seconds):
        sleeps.append(seconds)
        advance(seconds)

    monkeypatch.setattr(cli, "sleep", record_sleep)
    status, output, calls = inbox(["listen", "--timeout", "5s"], [TIMEOUT, ENTRIES], early_timeout=True)
    assert (status, output.out, calls, sleeps) == (1, "timeout\n", [5], [5])


def test_overlong_duration_is_usage_error(inbox):
    with pytest.raises(SystemExit) as error:
        inbox(["listen", "--timeout", "61m"], [])
    assert error.value.code == 2


def test_session_error_ends_listen(inbox):
    status, output, calls = inbox(["listen"], [TIMEOUT, SessionReplaced()])
    assert (status, output.out, calls) == (3, "", [30, 30])
    assert output.err.startswith("session_replaced ")


def test_deadline_passes_before_client_sends_final_poll(monkeypatch, capsys):
    clock = FakeClock()
    monkeypatch.setattr(cli, "monotonic", clock.now)
    monkeypatch.setattr(cli.Paths, "read_session", lambda *args: Session("worker", "abc", "unused"))
    monkeypatch.setattr(sys, "argv", ["board", "--as", "worker@abc", "listen", "--timeout", "0.000001s"])

    def time_before_send():
        clock.advance(0.000002)
        return clock.now()

    monkeypatch.setattr(client, "monotonic", time_before_send)
    monkeypatch.setattr(client.Client, "_send", lambda *args, **kwargs: TIMEOUT)

    status = cli.main()
    output = capsys.readouterr()
    assert (status, output.out, output.err) == (1, "timeout\n", "")


@pytest.mark.parametrize(("duration", "status"), [("5s", 1), ("1m", 3)])
def test_socket_timeout_is_terminal_only_at_overall_deadline(monkeypatch, capsys, duration, status):
    clock = FakeClock()
    monkeypatch.setattr(cli, "monotonic", clock.now)
    monkeypatch.setattr(client, "monotonic", clock.now)
    monkeypatch.setattr(cli.Paths, "read_session", lambda *args: Session("worker", "abc", "unused"))
    monkeypatch.setattr(sys, "argv", ["board", "--as", "worker@abc", "listen", "--timeout", duration])

    def socket_timeout(self, request, *, timeout):
        clock.advance(timeout)
        raise TimeoutError()

    monkeypatch.setattr(client.Client, "_send", socket_timeout)
    assert cli.main() == status
    output = capsys.readouterr()
    if status == 1:
        assert output.out == "timeout\n"
    else:
        assert output.err.startswith("unreachable ")
