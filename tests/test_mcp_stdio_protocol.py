from collections.abc import Callable
from io import BytesIO
import json
from threading import Event, Lock, Thread
from typing import cast

import pytest

from agent_board import mcp_stdio, mcp_tools
from agent_board.mcp_context import Binding, ToolContext
from agent_board.store_identity import Session
from waits import MUST_HAPPEN


_CONTEXT = cast(ToolContext, object())
_INPUT_CAP = 64 * 1024
_OUTPUT_CAP = 256 * 1024


def _frame(method: str, request_id: str | int, params: object = None) -> bytes:
    data = {"jsonrpc": "2.0", "method": method, "id": request_id}
    if params is not None:
        data["params"] = params
    return json.dumps(data).encode() + b"\n"


def _initialize(version: str = "2025-03-26") -> bytes:
    return _frame("initialize", "init", {
        "protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "fixture", "version": "1"},
    })


def _call(request_id: str | int, arguments: object = None) -> bytes:
    params = {"name": "board_status"}
    if arguments is not None:
        params["arguments"] = arguments
    return _frame("tools/call", request_id, params)


def _serve(
    frames: bytes, open_connection: Callable[[], ToolContext] = lambda: _CONTEXT,
    close_connection: Callable[[ToolContext], None] = lambda _: None,
) -> bytes:
    output = BytesIO()
    mcp_stdio.serve_stdio(BytesIO(frames), output, open_connection=open_connection, close_connection=close_connection)
    return output.getvalue()


def _replies(output: bytes) -> dict[str | int | None, dict]:
    messages = [json.loads(line) for line in output.splitlines()]
    assert all(message["jsonrpc"] == "2.0" for message in messages)
    assert len({message["id"] for message in messages}) == len(messages)
    return {message["id"]: message for message in messages}


@pytest.mark.parametrize(("version", "negotiated"), [("2025-03-26", "2025-03-26"), ("unknown", "2025-11-25")])
def test_initialize_opens_once_and_eof_closes_after_dispatch(monkeypatch, version, negotiated):
    lifecycle = []
    descriptors = [{"name": "board_status", "inputSchema": {"type": "object"}}]

    def open_connection():
        lifecycle.append("open")
        return _CONTEXT

    def run_tool(context, name, arguments, **_limits):
        assert context is _CONTEXT
        lifecycle.append((name, arguments))
        return {"content": [{"type": "text", "text": "ok"}]}

    def close_connection(context):
        assert context is _CONTEXT
        lifecycle.append("close")

    monkeypatch.setattr(mcp_tools, "tool_descriptors", lambda: descriptors, raising=False)
    monkeypatch.setattr(mcp_tools, "call_tool", run_tool)
    replies = _replies(_serve(
        _initialize(version) + _frame("tools/list", 1) + _call(2) + _frame("ping", 3) + _frame("initialize", 4),
        open_connection, close_connection,
    ))
    assert replies["init"]["result"]["protocolVersion"] == negotiated
    assert replies["init"]["result"]["serverInfo"]["name"] == "agent-board"
    assert replies["init"]["result"]["capabilities"] == {"tools": {}}
    assert replies[1]["result"] == {"tools": descriptors}
    assert replies[2]["result"] == {"content": [{"type": "text", "text": "ok"}]}
    assert replies[3]["result"] == {}
    assert replies[4]["error"]["code"] == -32600
    assert lifecycle == ["open", ("board_status", {}), "close"]


def test_notifications_do_not_open_a_connection_or_call_a_tool(monkeypatch):
    def unexpected(*_, **_limits):
        raise AssertionError("notification ran")

    monkeypatch.setattr(mcp_tools, "call_tool", unexpected)
    assert _serve(
        b'{"jsonrpc":"2.0","method":"initialize","params":{"protocolVersion":"2025-03-26"}}\n'
        b'{"jsonrpc":"2.0","method":"ping"}\n', unexpected, unexpected,
    ) == b""
    replies = _replies(_serve(
        _initialize() + b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
        b'{"jsonrpc":"2.0","method":"tools/call","params":{"name":"board_status"}}\n'
        + _frame("ping", "ping"),
    ))
    assert set(replies) == {"init", "ping"}


@pytest.mark.parametrize(("frame", "request_id", "code"), [
    (b'{oops\n', None, -32700),
    (b'{"jsonrpc":"2.0","method":"ping","id":"\xff"}\n', None, -32700),
    (b'{"jsonrpc":"2.0","method":"ping","id":1,"params":{"number":NaN}}\n', None, -32700),
    (b'[{"jsonrpc":"2.0","method":"ping","id":0}]\n', None, -32600),
    (b'{"jsonrpc":"2.0","method":"ping","id":true}\n', None, -32600),
    (b'{"jsonrpc":"2.0","method":"ping","id":null}\n', None, -32600),
    (b'{"jsonrpc":"2.0","id":7}\n', None, -32600),
    (_frame("unknown/method", 8), 8, -32601),
    (_frame("initialize", 9, {"protocolVersion": 1}), 9, -32602),
    (_frame("tools/list", 10), 10, -32000),
    (_frame("ping", 11, ["positional"]), 11, -32602),
])
def test_bad_request_is_refused_without_poisoning_next_frame(frame, request_id, code):
    def not_opened():
        raise AssertionError("bad request opened a connection")

    replies = _replies(_serve(frame + _frame("ping", "next"), not_opened))
    assert replies[request_id]["error"]["code"] == code
    assert replies["next"]["result"] == {}


@pytest.mark.parametrize("params", [{}, {"name": 4}, {"name": "board_status", "arguments": ["positional"]}])
def test_invalid_tool_call_params_are_rejected_before_dispatch(monkeypatch, params):
    def unexpected(*_, **_limits):
        raise AssertionError("invalid tool request was dispatched")

    monkeypatch.setattr(mcp_tools, "call_tool", unexpected)
    replies = _replies(_serve(_initialize() + _frame("tools/call", 42, params)))
    assert replies[42]["error"]["code"] == -32602


@pytest.mark.parametrize("multiple_chunks", [False, True], ids=["one-extra-byte", "multiple-chunks"])
def test_oversized_frame_is_discarded_and_next_frame_is_served(multiple_chunks):
    class BoundedInput(BytesIO):
        def readline(self, size: int = -1) -> bytes:
            assert 1 <= size <= _INPUT_CAP + 1
            return super().readline(size)

    frame = _frame("ping", "at-cap").rstrip(b"\n")
    frame += b" " * (_INPUT_CAP - len(frame) - 1) + b"\n"
    if multiple_chunks:
        # The final chunk looks like a request but belongs to the oversized frame.
        oversized = b"x" * (2 * (_INPUT_CAP + 1)) + _frame("ping", "discarded-tail")
    else:
        oversized = b" " + frame
    stdin = BoundedInput(_initialize() + frame + oversized + _frame("ping", "after-limit"))
    stdout = BytesIO()
    mcp_stdio.serve_stdio(stdin, stdout, open_connection=lambda: _CONTEXT, close_connection=lambda _: None)
    replies = _replies(stdout.getvalue())
    assert replies["at-cap"]["result"] == {}
    assert replies[None]["error"]["code"] == -32700
    assert "discarded-tail" not in replies
    assert replies["after-limit"]["result"] == {}


def test_missing_final_newline_is_a_parse_error():
    replies = _replies(_serve(_frame("ping", 0).rstrip(b"\n")))
    assert replies[None]["error"]["code"] == -32700


def test_output_cap_includes_escaped_payload_and_request_id(monkeypatch):
    monkeypatch.setattr(mcp_tools, "call_tool", lambda *_, **_limits: {"content": "\n" * (_OUTPUT_CAP // 2 - 512)})
    long_id = "x" * 4096
    output = _serve(_initialize() + _call(1) + _call(long_id) + _frame("ping", 2))
    replies = _replies(output)
    assert all(len(line) <= _OUTPUT_CAP for line in output.splitlines(keepends=True))
    assert "result" in replies[1]
    assert replies[long_id]["error"]["message"] == "too_large"
    assert replies[2]["result"] == {}


def test_long_request_id_preserves_read_pagination_within_output_cap():
    class PagedBoard:
        def request(self, _session, _method, path, _fields):
            if path == "/pending":
                return {"entries": []}
            assert path == "/tasks/T3/thread"
            return {"events": [{"id": f"e-{number}", "data": {"text": "x" * 16000}} for number in range(1, 31)]}

    context = ToolContext(PagedBoard(), "/project", "/project", "/project/.git", "codex")
    session = Session("reader", "123456789abc", "fake-proof")
    context.bindings["reader"] = Binding(session, "codex", "builder", ("demo",), None)
    request_id = "r" * 32000
    output = _serve(
        _initialize() + _frame("tools/call", request_id, {
            "name": "board_read", "arguments": {"as": "reader", "target": "T3", "limit": 30},
        }),
        lambda: context,
    )
    assert all(len(line) <= _OUTPUT_CAP for line in output.splitlines(keepends=True))
    tool_result = _replies(output)[request_id]["result"]
    body = json.loads(tool_result["content"][0]["text"])
    events = body["data"]["events"]
    assert body["ok"] and 1 < len(events) < 30
    assert events[-1]["id"] == "e-30"
    assert body["data"]["next_before"] == events[0]["id"]
    assert [note["event"] for note in body["board_text"]] == [event["id"] for event in events]


def test_unknown_tool_exception_returns_only_internal_and_workers_keep_serving(monkeypatch, capsys):
    detail = "private exception message"

    def run_tool(_, name, arguments, **_limits):
        assert name == "board_status"
        if arguments:
            raise ArithmeticError(detail)
        return {"content": []}

    monkeypatch.setattr(mcp_tools, "call_tool", run_tool)
    output = _serve(_initialize() + _call("fail", {"as": "example"}) + _call("next"))
    replies = _replies(output)
    assert replies["fail"]["error"] == {"code": -32603, "message": "internal"}
    assert replies["next"]["result"] == {"content": []}
    captured = capsys.readouterr()
    assert detail not in output.decode() + captured.out + captured.err


def test_full_queue_returns_busy_but_ping_still_answers_without_waiting(monkeypatch):
    workers_ready, release_workers, ping_written = Event(), Event(), Event()
    worker_lock = Lock()
    started: list[int] = []
    first = _initialize() + b"".join(_call(number, {"number": number}) for number in range(4))
    frames = first + b"".join(_call(number, {"number": number}) for number in range(4, 37)) + _frame("ping", "health")

    class GatedInput(BytesIO):
        def readline(self, size: int = -1) -> bytes:
            if self.tell() == len(first):
                workers_ready.wait(MUST_HAPPEN)
            return super().readline(size)

    class ObservedOutput(BytesIO):
        def write(self, data) -> int:
            written = super().write(data)
            if json.loads(bytes(data))["id"] == "health":
                ping_written.set()
            return written

    def run_tool(_, _name, arguments, **_limits):
        with worker_lock:
            started.append(arguments["number"])
            if len(started) == 4:
                workers_ready.set()
        if not release_workers.wait(MUST_HAPPEN):
            raise TimeoutError()
        return {"content": []}

    monkeypatch.setattr(mcp_tools, "call_tool", run_tool)
    output = ObservedOutput()
    closed = Event()
    service = Thread(
        target=mcp_stdio.serve_stdio, args=(GatedInput(frames), output),
        kwargs={"open_connection": lambda: _CONTEXT, "close_connection": lambda _: closed.set()},
        daemon=True,
    )
    service.start()
    try:
        assert workers_ready.wait(MUST_HAPPEN)
        assert ping_written.wait(MUST_HAPPEN)
        assert sorted(started) == list(range(4))
        assert not closed.is_set()
    finally:
        release_workers.set()
        service.join(5)
    assert not service.is_alive() and closed.is_set()
    replies = _replies(output.getvalue())
    assert replies[36]["error"]["message"] == "busy"
    assert replies["health"] == {"jsonrpc": "2.0", "id": "health", "result": {}}
    assert all(replies[number]["result"] == {"content": []} for number in range(36))
