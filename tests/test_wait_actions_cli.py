from queue import Queue
import subprocess
from time import monotonic
from unittest.mock import Mock

import pytest

from agent_board import api, cli_wait
from agent_board.cli import _Output
from agent_board.client import InvalidResponse
from agent_board.errors import InvalidInput
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import http_board  # noqa: F401
from test_cli import BOARD, cli  # noqa: F401
from waits import MUST_HAPPEN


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
    lines = cli.ok(REVIEWER, *args).splitlines()
    assert lines[0].startswith(f"{action} action ")
    assert lines[1].startswith(f"{action} clear: reply with board post")
    assert any(line.startswith(f"{info} info ") for line in lines)
    # The action was printed, so this window does not get it again until it changes.
    second = cli.call(REVIEWER, *args)
    assert (second.returncode, second.stdout.strip()) == (
        1, "timeout; 1 pending action was already shown. See it with board whoami")
    cli.ok(REVIEWER, "ack", action)
    assert cli.call(REVIEWER, *args).stdout.strip() == "timeout"


def test_an_action_is_shown_once_and_a_new_one_still_arrives(cli, http_board):
    task, _, action = populate(http_board)
    assert action in cli.ok(REVIEWER, "wait", "--timeout", "0")
    newer = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "@" + REVIEWER + " again"})["id"]
    entries = cli.data(REVIEWER, "wait", "--timeout", "0")["entries"]
    assert [entry["id"] for entry in entries] == [newer]
    assert entries[0]["clear"].startswith(f"reply with board post {task}")
    assert cli.call(REVIEWER, "wait", "--timeout", "0").returncode == 1


def test_info_is_acked_on_delivery_and_still_readable(cli, http_board):
    task, info, _ = populate(http_board)
    assert f"{info} info " in cli.ok(REVIEWER, "wait", "--timeout", "0")
    raw = cli.data(REVIEWER, "wait", "--for-me", "--timeout", "0")["entries"]
    assert info not in [entry["id"] for entry in raw]
    assert "progress" in cli.ok(REVIEWER, "show", info)


def test_own_stale_claim_does_not_hot_loop(cli, http_board):
    task, _ = http_board.start()
    http_board.drain(BUILDER)
    http_board.clock.advance(601)
    first = cli.ok(BUILDER, "wait", "--timeout", "0").splitlines()
    stale = [line for line in first if " action " in line and "state.stale" in line]
    assert stale, first
    event = stale[0].split()[0]
    assert any(line.startswith(f"{event} clear: board task claim {task} from your worktree") for line in first)
    # The stale claim cannot be acked away; the next wait blocks to its timeout instead of looping.
    started = monotonic()
    second = cli.call(BUILDER, "wait", "--timeout", "1s")
    assert (second.returncode, second.stdout.strip()) == (
        1, "timeout; 1 pending action was already shown. See it with board whoami")
    assert monotonic() - started >= 1


def test_a_second_wait_for_the_same_identity_replaces_the_first(cli, http_board, monkeypatch):
    checks = Queue()
    original = Store.classified_page

    def tracked(store, actor, **kwargs):
        if actor == REVIEWER:
            checks.put(actor)
        return original(store, actor, **kwargs)

    monkeypatch.setattr(Store, "classified_page", tracked)
    env = dict(cli.env, BOARD_AS=cli.tokens[REVIEWER].partition(".")[0])
    with subprocess.Popen([BOARD, "wait", "--timeout", "20s"], env=env, cwd=cli.worktree,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as first:
        try:
            assert checks.get(timeout=MUST_HAPPEN) == REVIEWER
            second = cli.call(REVIEWER, "wait", "--timeout", "1s")
            result = subprocess.CompletedProcess(first.args, first.wait(timeout=5), *first.communicate())
        finally:
            if first.poll() is None:
                first.kill()
    cli.check_output(result)
    assert result.returncode == 4 and result.stdout.startswith("replaced") and "stop this loop" in result.stdout
    assert (second.returncode, second.stdout.strip()) == (1, "timeout")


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
    for args in (["wait", "--for-me"], ["wait", "--for-me", "--task", task]):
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
        assert observed.wait(MUST_HAPPEN)
        assert http_board.call("POST", "/wait", as_agent=REVIEWER, body={"mode": "unknown"}).status == 400
        assert not pending.done()
        assert poll(not first_raw, 0.05) == {"timeout": True}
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


def test_whoami_lists_every_pending_action_with_its_clear_line(cli, http_board):
    task, info, action = populate(http_board)
    assert action in cli.ok(REVIEWER, "wait", "--timeout", "0")
    # Shown already, so wait hides it; whoami still lists it.
    lines = cli.ok(REVIEWER, "whoami").splitlines()
    assert lines[0].startswith(f"{REVIEWER}@")
    assert lines[1].startswith(f"{action} action {task} ")
    assert lines[2] == f'{action} clear: reply with board post {task} "..." --cause {action}, or board ack {action}'
    assert len(lines) == 3 and info not in "\n".join(lines)
    data = cli.data(REVIEWER, "whoami")
    assert [(entry["id"], entry["clear"]) for entry in data["pending"]] == [(action, lines[2].split(" clear: ")[1])]
    assert data["saved_claims"] == {}
    cli.ok(REVIEWER, "ack", action)
    assert cli.ok(REVIEWER, "whoami").splitlines()[1:] == ["no pending actions"]


def test_whoami_does_not_replace_a_running_wait(cli, http_board, monkeypatch):
    checks = Queue()
    original = Store.classified_page

    def tracked(store, actor, **kwargs):
        if actor == REVIEWER:
            checks.put(actor)
        return original(store, actor, **kwargs)

    monkeypatch.setattr(Store, "classified_page", tracked)
    env = dict(cli.env, BOARD_AS=cli.tokens[REVIEWER].partition(".")[0])
    with subprocess.Popen([BOARD, "wait", "--timeout", "2s"], env=env, cwd=cli.worktree,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as first:
        try:
            assert checks.get(timeout=MUST_HAPPEN) == REVIEWER
            assert cli.call(REVIEWER, "whoami").returncode == 0
            result = subprocess.CompletedProcess(first.args, first.wait(timeout=5), *first.communicate())
        finally:
            if first.poll() is None:
                first.kill()
    assert (result.returncode, result.stdout.strip()) == (1, "timeout")


def test_more_actions_than_one_page_are_each_shown_once(cli, http_board):
    task = http_board.create()["task_id"]
    http_board.drain(REVIEWER)
    posts = [http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": f"@{REVIEWER} item {n}"})["id"]
             for n in range(51)]
    first = [entry["id"] for entry in cli.data(REVIEWER, "wait", "--timeout", "0")["entries"]]
    second = [entry["id"] for entry in cli.data(REVIEWER, "wait", "--timeout", "0")["entries"]]
    assert first + second == posts
    for _ in range(3):
        again = cli.call(REVIEWER, "wait", "--timeout", "0")
        assert (again.returncode, again.stdout.strip()) == (
            1, "timeout; 51 pending actions were already shown. See them with board whoami")


def test_a_server_older_than_the_cli_asks_for_a_restart(cli, http_board, monkeypatch):
    # The classified wait body check from before show_once: any extra field is invalid input.
    def wait_options(values):
        mode, timeout = values.get("mode"), values.get("timeout", 30)
        if values.keys() - {"mode", "timeout"} or mode not in {"all", "needs_me"}:
            raise InvalidInput()
        return mode, float(min(timeout, 30))

    monkeypatch.setattr(api, "wait_options", wait_options)
    populate(http_board)
    result = cli.call(REVIEWER, "wait", "--timeout", "0")
    assert (result.returncode, result.stdout) == (3, "")
    assert result.stderr == ("server_outdated: the board server is older than this CLI. "
                             "Fix: restart it with board down && board up\n")


def test_cli_roster_page(capsys):
    client = Mock()
    client.request.return_value = {"entries": [], "backlog": 0, "roster": {"builders": ["codex-builder"], "more": 2}}
    assert cli_wait.wait(client, _Output(False), total=0, mode="all") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "codex-builder joined, not assigned (board task create ... --builder codex-builder)"
    assert "2 more" in lines[1]


def test_cli_builder_timeout(capsys):
    client = Mock()
    client.request.return_value = {"timeout": True, "backlog": 1, "waiting_for": "claude-lead"}
    assert cli_wait.wait(client, _Output(False), total=0, mode="needs_me") == 1
    out = capsys.readouterr().out
    assert "1 pending action" in out
    assert "waiting on claude-lead to assign you a task" in out


@pytest.mark.parametrize("bad_name", ["-option", "codex-builder\nnext", "x;echo"])
def test_cli_rejects_invalid_names_in_roster_and_timeout(bad_name):
    with pytest.raises(InvalidResponse):
        cli_wait.render({"entries": [], "roster": {"builders": [bad_name], "more": 0}})
    with pytest.raises(InvalidResponse):
        cli_wait._timeout_line({"timeout": True, "waiting_for": bad_name})
