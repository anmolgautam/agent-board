"""``board mcp`` across many processes and through wire faults.

These tests start real children (up to 20 at once) and a ``board listen``. They are heavy,
so the whole module runs serially: select it with ``pytest tests/test_mcp_procs.py`` or skip it
with ``--deselect tests/test_mcp_procs.py``; never under parallel workers. Wall-clock limits
only bound a hung test and are generous for slow CI runners; no assertion measures speed.
Sync points use the proxy's counters and the board's wait table, never sleeps.
"""

from concurrent.futures import ThreadPoolExecutor
from collections import Counter
import json
import subprocess
import sys

import pytest

from conftest import COORDINATOR
from helpers_server import http_board
from mcp_harness import (
    CALL_SECONDS, EXIT_SECONDS, McpBoard, McpProcess, RpcError, ToolReply, UnixProxy, child_env, mcp_board, proxy, wait_until,
)


PROCESSES = 20
POSTS_EACH = 5


def _post(child: McpProcess, name: str, task: str, text: str, key: str | None = None) -> ToolReply:
    args: dict[str, object] = {"as": name, "task": task, "text": text}
    if key is not None:
        args["op_key"] = key
    return child.call("board_post", args)


# 20 concurrent processes ---------------------------------------------------------------------


def test_twenty_processes_post_and_read_with_no_lost_or_doubled_posts(mcp_board: McpBoard) -> None:
    task = mcp_board.task()
    children = [mcp_board.spawn(initialize=False) for _ in range(PROCESSES)]

    def session(index: int) -> tuple[str, list[str], set[str]]:
        child = children[index]
        child.initialize()
        name = str(child.join()["as"])
        ids = []
        for n in range(POSTS_EACH):
            reply = _post(child, name, task, f"swarm: p{index:02d} n{n}", key=f"swarm-{index:02d}-{n}")
            assert reply.ok, reply.payload
            ids.append(str(reply.data["id"]))
        # Page back through the whole thread with the `before` cursor while the others keep writing.
        seen: set[str] = set()
        cursor: object = None
        for _ in range(PROCESSES * POSTS_EACH // 50 + 4):
            args: dict[str, object] = {"as": name, "target": task, "limit": 50}
            if cursor is not None:
                args["before"] = cursor
            read = child.call("board_read", args)
            assert read.ok, read.payload
            seen |= {str(item["text"]) for item in read.payload["board_text"]}
            cursor = read.data["next_before"]
            if cursor is None:
                break
        return name, ids, seen

    with ThreadPoolExecutor(PROCESSES) as pool:
        outcomes = list(pool.map(session, range(PROCESSES), timeout=CALL_SECONDS * 4))

    names = [name for name, _, _ in outcomes]
    assert len(set(names)) == PROCESSES
    returned = [event for _, ids, _ in outcomes for event in ids]
    assert len(returned) == len(set(returned)) == PROCESSES * POSTS_EACH

    rows = mcp_board.posts(prefix="swarm: ")
    texts = Counter(row["text"] for row in rows)
    expected = {f"swarm: p{i:02d} n{n}" for i in range(PROCESSES) for n in range(POSTS_EACH)}
    assert set(texts) == expected, "a post was lost"
    assert max(texts.values()) == 1, "a post was doubled"
    assert sorted(f"e-{row['id']}" for row in rows) == sorted(returned)
    # Every post is attributed to its own agent, through MCP, on that process's own connection.
    by_author = {row["author"]: set() for row in rows}
    for row in rows:
        assert row["via"] == "mcp"
        by_author[row["author"]].add(row["connection"])
    assert set(by_author) == set(names)
    assert all(len(connections) == 1 for connections in by_author.values())
    assert len({next(iter(c)) for c in by_author.values()}) == PROCESSES

    # Read your own writes: each process's paged read, started after its posts, saw all of them.
    for index, (_, _, seen) in enumerate(outcomes):
        own = {f"swarm: p{index:02d} n{n}" for n in range(POSTS_EACH)}
        assert own <= seen, index

    assert all(child.close() == 0 for child in children)
    wait_until(lambda: mcp_board.live_connections() == 0, what="all connections to close")


# Slow reads and backpressure ----------------------------------------------------------------


def test_a_slow_read_does_not_block_a_write(mcp_board: McpBoard, proxy) -> None:
    """S6: a read held on the wire occupies one worker; a post on the same connection still lands."""
    task = mcp_board.task()
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state)
    name = child.join()["as"]
    gate = wire.hold("GET", f"/tasks/{task}/thread")

    slow = child.start_call("board_read", {"as": name, "target": task})
    wire.wait_held(1)
    write = _post(child, name, task, "slow-read: post lands")
    assert write.ok, write.payload
    assert not child.has_reply(slow), "the read finished while its reply was still held"
    assert len(mcp_board.posts(prefix="slow-read:")) == 1

    gate.set()
    read = child.finish_call(slow)
    assert read.ok, read.payload


def test_a_full_queue_answers_busy_and_the_child_recovers(mcp_board: McpBoard, proxy) -> None:
    """S6: 4 workers and a queue of 32. Beyond that a call is refused ``busy``, never dropped silently."""
    task = mcp_board.task()
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state)
    name = child.join()["as"]
    wire.hold("GET", f"/tasks/{task}/thread")

    held = [child.start_call("board_read", {"as": name, "target": task}) for _ in range(4)]
    wire.wait_held(4)
    queued = [child.start_call("board_read", {"as": name, "target": task}) for _ in range(32)]
    extra = [child.start_call("board_read", {"as": name, "target": task}) for _ in range(4)]
    refused = [child.reply(request_id) for request_id in extra]
    assert all("error" in message for message in refused), refused
    assert all("busy" in json.dumps(message["error"]).lower() for message in refused), refused
    # The reader still answers while the queue is full (a ping may itself be refused busy).
    ping = child.reply(child.send("ping"))
    assert ping.get("result") == {} or "busy" in json.dumps(ping.get("error")).lower(), ping

    wire.release_all()
    for request_id in held + queued:
        reply = child.finish_call(request_id)
        assert reply.ok, reply.payload
    assert _post(child, name, task, "after-busy: serving again").ok


# Lost replies and operation keys ------------------------------------------------------------


def test_a_lost_post_reply_then_a_retry_with_the_key_is_one_event_and_one_result(mcp_board: McpBoard, proxy) -> None:
    task = mcp_board.task()
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state)
    name = child.join()["as"]
    wire.drop("POST", f"/tasks/{task}/post")

    first = _post(child, name, task, "lost-reply: once", key="lost-reply-key-1")
    assert wire.dropped, "the proxy never cut a reply"
    assert first.ok, first.payload
    again = _post(child, name, task, "lost-reply: once", key="lost-reply-key-1")
    assert again.ok, again.payload
    assert again.data == first.data

    [row] = mcp_board.posts(prefix="lost-reply:")
    assert f"e-{row['id']}" == first.data["id"]


def test_an_app_retry_with_the_same_op_key_returns_the_first_result(mcp_board: McpBoard) -> None:
    task = mcp_board.task()
    child = mcp_board.spawn()
    name = child.join()["as"]

    post = _post(child, name, task, "app-retry: post", key="app-retry-post")
    assert post.ok, post.payload
    assert _post(child, name, task, "app-retry: post", key="app-retry-post").data == post.data
    ask_args = {"as": name, "task": task, "target": COORDINATOR, "text": "app-retry: ask?", "op_key": "app-retry-ask"}
    ask = child.call("board_ask", ask_args)
    assert ask.ok, ask.payload
    assert child.call("board_ask", ask_args).data == ask.data

    # Same key, different payload: refused, nothing written.
    changed = _post(child, name, task, "app-retry: changed", key="app-retry-post")
    assert (changed.error, changed.reason) == ("invalid_input", "op_key_reused"), changed.payload
    assert [row["text"] for row in mcp_board.posts(prefix="app-retry:")] == ["app-retry: post"]
    assert len(mcp_board.questions(prefix="app-retry:")) == 1


def test_a_lost_join_reply_reports_join_reply_lost_and_no_silent_twin(mcp_board: McpBoard, proxy) -> None:
    """S8: the board committed the join, the process never saw it; the retry names the idle agent."""
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state)
    wire.drop("POST", "/join")
    with mcp_board.db() as db:
        before = {row[0] for row in db.execute("SELECT name FROM agents")}

    lost = child.call("board_join", {"mode": "new", "kind": "codex", "role": "builder", "channel": "#ctx-fix",
                                     "op_key": "lost-join-key-1"})
    assert wire.dropped
    assert lost.is_error, lost.payload
    assert (lost.error, lost.reason) == ("identity_conflict", "join_reply_lost"), lost.payload
    with mcp_board.db() as db:
        created = {row[0] for row in db.execute("SELECT name FROM agents")} - before
    assert len(created) == 1, "the board must hold exactly the first agent, no silent twin"
    [first] = created
    assert first in str(lost.payload["fix"])
    assert "secret" not in json.dumps(lost.payload).lower()
    assert child.call("board_status", {}).data == {"bound": []}

    fresh = child.join(op_key="lost-join-key-2")
    assert fresh["as"] != first
    assert mcp_board.agent_exists(first)


# Reconnect and resume ------------------------------------------------------------------------


def test_reconnect_then_resume_restores_the_selector_and_refuses_the_stale_one(mcp_board: McpBoard) -> None:
    task = mcp_board.task()
    first = mcp_board.spawn()
    joined = first.join()
    name, resume = joined["as"], joined["resume"]
    assert _post(first, name, task, "resume: before").ok

    # The app restarts: a new process starts empty.
    second = mcp_board.spawn()
    assert second.call("board_status", {}).data == {"bound": []}
    assert second.call("board_post", {"as": name, "task": task, "text": "resume: unbound"}).reason == "not_bound_here"

    resumed = second.call("board_join", {"mode": "resume", **resume})
    assert resumed.ok, resumed.payload
    assert resumed.data["as"] == name
    new_handle = resumed.data["resume"]["handle"]
    assert new_handle != resume["handle"], "resume must rotate the handle"
    assert _post(second, name, task, "resume: after").ok
    assert second.call("board_status", {}).data["bound"][0]["as"] == name

    # The old process still believes it holds the agent: the board refuses its stale session.
    stale = _post(first, name, task, "resume: stale write")
    assert stale.is_error, stale.payload
    assert stale.error in {"session_replaced", "no_session"}, stale.payload
    # A third process resuming with the old handle is refused as well.
    third = mcp_board.spawn()
    old = third.call("board_join", {"mode": "resume", **resume})
    assert old.is_error, old.payload
    assert third.call("board_status", {}).data == {"bound": []}

    assert [row["author"] for row in mcp_board.posts(prefix="resume: ")] == [name, name]
    assert [row["text"] for row in mcp_board.posts(prefix="resume: ")] == ["resume: before", "resume: after"]


# Inbox beside a live listener ----------------------------------------------------------------


def _listen(board: McpBoard, name: str, handle: str) -> subprocess.Popen[bytes]:
    """A real ``board listen --directed``: plain thread mail stays unread and does not wake it."""
    return subprocess.Popen(
        [sys.executable, "-m", "agent_board.cli", "--as", f"{name}@{handle}", "listen", "--directed", "--timeout", "10m"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=board.repo, env=child_env(),
    )


def test_board_inbox_beside_a_live_listen_neither_displaces_nor_acks(mcp_board: McpBoard) -> None:
    """S5: ``board_inbox`` registers no wait and acks nothing, so a parked listener keeps its place."""
    task = mcp_board.task()
    child = mcp_board.spawn()
    joined = child.join()
    name, handle = joined["as"], joined["resume"]["handle"]
    lead = mcp_board.client(COORDINATOR)
    # Posting makes the agent a thread member, so the lead's plain post is delivered to it (unread mail).
    assert _post(child, name, task, "inbox-listen: joining the thread").ok
    mail = lead.request("POST", f"/tasks/{task}/post", text="inbox-listen: plain mail")
    mail_number = int(str(mail["id"]).removeprefix("e-"))
    assert mail_number in mcp_board.unacked(name)

    listen = _listen(mcp_board, name, handle)
    try:
        wait_until(lambda: mcp_board.listening(name) or listen.poll() is not None, what="the listener to park")
        assert listen.poll() is None, listen.communicate(timeout=EXIT_SECONDS)
        unacked = mcp_board.unacked(name)
        for _ in range(3):
            inbox = child.call("board_inbox", {"as": name})
            assert inbox.ok, inbox.payload
            assert mail["id"] in [row["id"] for row in inbox.data["entries"]]
            assert {"event": mail["id"], "author": COORDINATOR, "text": "inbox-listen: plain mail"} in inbox.payload["board_text"]
        assert mcp_board.listening(name), "board_inbox displaced the live listener"
        assert listen.poll() is None, "board_inbox woke or replaced the live listener"
        assert mcp_board.unacked(name) == unacked, "board_inbox acked a delivery"

        # The same listener is still the one parked: it, not a replacement, gets the next direct mention.
        mention = lead.request("POST", f"/tasks/{task}/post", text=f"@{name} inbox-listen: mention")
        out, err = listen.communicate(timeout=CALL_SECONDS)
        assert listen.returncode == 0, err.decode()
        assert str(mention["id"]) in out.decode()
    finally:
        if listen.poll() is None:
            listen.kill()
            listen.communicate(timeout=EXIT_SECONDS)
    assert mail_number in mcp_board.unacked(name)
