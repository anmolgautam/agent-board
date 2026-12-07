import pytest

from agent_board import api
from agent_board.errors import InvalidInput
from conftest import BUILDER, REVIEWER
from helpers_server import http_board  # noqa: F401
from test_cli import cli  # noqa: F401


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"mode": "raw"},
        {"mode": []},
        {"mode": "all", "timeout": True},
        {"mode": "all", "timeout": -1},
        {"mode": "needs_me", "type": "post"},
        {"mode": "all", "timeout": float("nan")},
    ],
)
def test_invalid_options(bad):
    with pytest.raises(InvalidInput):
        api.wait_options(bad)


def test_options_are_bounded():
    assert api.wait_options({"mode": "needs_me"}) == ("needs_me", 30)
    assert api.wait_options({"mode": "all", "timeout": 1.5}) == ("all", 1.5)
    assert api.wait_options({"mode": "all", "timeout": 10**500}) == ("all", 30)


def populate(h):
    task, _ = h.start()

    def post(text):
        return h.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": text})["id"]

    return task, post("progress"), post("@" + REVIEWER)


def test_modes_and_labels(cli, http_board):
    _, info, action = populate(http_board)
    args = ["wait", "--timeout", "0s"]
    needs = cli.data(REVIEWER, *args, "--needs-me")["entries"]
    assert [(e["id"], e["delivery"]) for e in needs] == [(action, "action")]
    lines = cli.ok(REVIEWER, *args).splitlines()
    assert lines[0].startswith("action ") and action in lines[0]
    assert any(line.startswith("info ") and info in line for line in lines)
    assert cli.data(REVIEWER, *args)["entries"] == needs
    cli.ok(REVIEWER, "ack", action)
    assert cli.call(REVIEWER, *args).stdout.strip() == "timeout"


def test_lost_response_retains_duties_and_thread(cli, http_board):
    task, info, action = populate(http_board)

    def receive():
        return http_board.ok("POST", "/wait", as_agent=REVIEWER, body=dict(mode="all", timeout=0))["entries"]

    first = receive()
    assert first[0]["id"] == action and first[0]["delivery"] == "action"
    assert any(e["id"] == info and e["delivery"] == "info" for e in first)
    assert receive() == first[:1]
    assert info in cli.ok(REVIEWER, "read", task)


def test_existing_raw_paths_are_repeatable(cli, http_board):
    task, info, action = populate(http_board)
    raw = http_board.ok("GET", "/wait?timeout=0", as_agent=REVIEWER)
    assert all("delivery" not in e for e in raw["entries"])
    for args in (["wait", "--for-me"], ["listen"], ["wait", "--for-me", "--task", task]):
        assert cli.data(REVIEWER, *args, "--timeout", "0") == raw
    selected = cli.data(REVIEWER, "wait", "--for-me", "--type", "post", "--timeout", "0")
    assert [e["id"] for e in selected["entries"]] == [info, action]
    assert http_board.ok("GET", "/wait?timeout=0", as_agent=REVIEWER) == raw
    cli.ok(REVIEWER, "ack", info)
    assert info not in [e["id"] for e in cli.data(REVIEWER, "wait", "--for-me", "--timeout", "0")["entries"]]


@pytest.mark.parametrize("flags", [["--for-me"], ["--type", "post"], ["--task", "T1"]])
def test_modes_are_exclusive(cli, flags):
    assert cli.call(REVIEWER, "wait", "--needs-me", *flags, "--timeout", "0").returncode != 0


@pytest.mark.parametrize("first_raw", [True, False])
def test_same_wait_ticket_across_modes_and_invalid_body_preserves_it(http_board, monkeypatch, first_raw):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from agent_board.store import Store

    observed = Event()
    attr = "inbox" if first_raw else "wait_page"
    original = getattr(Store, attr)

    def track(store, actor, **kwargs):
        result = original(store, actor, **kwargs)
        if actor == REVIEWER:
            observed.set()
        return result

    def poll(raw, timeout):
        if raw:
            return http_board.ok("GET", f"/wait?timeout={timeout}", as_agent=REVIEWER)
        return http_board.ok("POST", "/wait", as_agent=REVIEWER, body={"timeout": timeout, "mode": "needs_me"})

    monkeypatch.setattr(Store, attr, track)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(poll, first_raw, 3)
        assert observed.wait(1)
        assert http_board.call("POST", "/wait", as_agent=REVIEWER, body={"mode": "unknown"}).status == 400
        assert not pending.done()
        assert poll(not first_raw, 0) == {"timeout": True}
        assert pending.result(timeout=2) == {"replaced": True}


def test_socket_disconnect_after_commit_keeps_duties_and_thread(http_board, cli, monkeypatch):
    from http.client import RemoteDisconnected

    from agent_board.server import _Handler

    task, info, action = populate(http_board)
    original = _Handler._send

    def drop(handler, status, payload=None, **headers):
        if handler.path == "/wait" and status == 200:
            handler.close_connection = True
            return
        original(handler, status, payload, **headers)

    with monkeypatch.context() as patch:
        patch.setattr(_Handler, "_send", drop)
        with pytest.raises(RemoteDisconnected):
            http_board.call("POST", "/wait", as_agent=REVIEWER, body={"mode": "all", "timeout": 0})
    entries = cli.data(REVIEWER, "wait", "--timeout", "0")["entries"]
    assert [(entry["id"], entry["delivery"]) for entry in entries] == [(action, "action")]
    assert info in cli.ok(REVIEWER, "read", task)
