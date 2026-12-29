"""A post that mentions an agent which is not listening says so, and names the command that asks properly."""

from contextlib import closing
from threading import Thread
from time import monotonic, sleep
from urllib.parse import quote

from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401 -- fixture
from mcp_harness import mcp_board  # noqa: F401 -- fixture
from test_cli import cli  # noqa: F401 -- fixture

QUIET = 601


def _line(names, task):
    verb = "is" if "," not in names else "are"
    each = names if verb == "is" else "NAME"
    return f"{names} {verb} not listening now. A post does not wake a chat; for a tracked request use: board ask {task} @{each} \"QUESTION\""


def _task(http_board, *quiet):
    task = http_board.create()["task_id"]
    for name in (REVIEWER, OBSERVER, COORDINATOR):
        http_board.ok("GET", "/whoami", as_agent=name)
    http_board.clock.advance(QUIET)
    for name in {REVIEWER, OBSERVER, COORDINATOR} - set(quiet):
        http_board.ok("GET", "/whoami", as_agent=name)
    return task


def _until_waiting(http_board, name):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        page = http_board.ok("GET", f"/who?channel={quote(CHANNEL)}", as_agent=BUILDER)
        if any(member["name"] == name and member["status"] == "waiting" for member in page["agents"]):
            return
        sleep(0.02)
    raise AssertionError("the wait never started")


def test_a_quiet_agent_is_named_with_the_command_that_asks(cli, http_board):
    task = _task(http_board, REVIEWER)
    lines = cli.ok(BUILDER, "post", task, f"Please look @{REVIEWER}").splitlines()
    assert lines[-1] == _line(REVIEWER, task)
    reply = cli.data(BUILDER, "post", task, f"Please look again @{REVIEWER}")
    assert reply["not_listening"] == [REVIEWER]


def test_several_quiet_agents_share_one_line(cli, http_board):
    task = _task(http_board, REVIEWER, OBSERVER)
    lines = cli.ok(BUILDER, "post", task, f"@{REVIEWER} @{OBSERVER} @{COORDINATOR} news").splitlines()
    assert lines[-1] == _line(", ".join(sorted((REVIEWER, OBSERVER))), task)


def test_an_active_agent_and_a_plain_post_get_no_notice(cli, http_board):
    task = _task(http_board)
    assert "not listening" not in cli.ok(BUILDER, "post", task, f"Please look @{REVIEWER}")
    http_board.clock.advance(QUIET)
    assert "not_listening" not in cli.data(BUILDER, "post", task, "Progress")


def test_the_owner_is_a_person_and_gets_no_notice(cli, http_board):
    task = _task(http_board, REVIEWER)
    assert "not_listening" not in cli.data(BUILDER, "post", task, "@owner this is ready")
    assert cli.data(BUILDER, "post", task, f"@owner @{REVIEWER} this is ready")["not_listening"] == [REVIEWER]


def test_a_listening_agent_gets_no_notice_even_when_this_post_ends_its_wait(cli, http_board):
    task = _task(http_board, REVIEWER)
    entries = {}
    waiter = Thread(target=lambda: entries.update(http_board.ok("GET", f"/wait?timeout=20&task={task}&type=post", as_agent=REVIEWER)))
    waiter.start()
    try:
        _until_waiting(http_board, REVIEWER)
        http_board.clock.advance(QUIET)
        reply = cli.data(BUILDER, "post", task, f"Please look @{REVIEWER}")
    finally:
        waiter.join(20)
    assert "not_listening" not in reply
    assert [entry["id"] for entry in entries["entries"]] == [reply["id"]]


def test_an_agent_whose_window_ended_is_named(cli, http_board):
    task = _task(http_board, REVIEWER)
    with closing(Store(http_board.database, clock=http_board.clock)) as store, store._write() as now:
        store._db.execute("UPDATE sessions SET ended_at=? WHERE name=?", (now, REVIEWER))
    assert cli.data(BUILDER, "post", task, f"@{REVIEWER}?")["not_listening"] == [REVIEWER]


def test_mcp_post_says_the_same(mcp_board):
    http = mcp_board.http
    task = _task(http, REVIEWER)
    child = mcp_board.spawn()
    name = str(child.join()["as"])
    reply = child.call("board_post", {"as": name, "task": task, "text": f"Please look @{REVIEWER}"})
    assert reply.ok and reply.data["not_listening"] == [REVIEWER]
    assert reply.payload["next"] == (f"{REVIEWER} is not listening now. A post does not wake a chat; for a tracked request "
                                     f"use board_ask with task {task} and target {REVIEWER}.")
    calm = child.call("board_post", {"as": name, "task": task, "text": "Progress"})
    assert calm.ok and "next" not in calm.payload and "not_listening" not in calm.data
