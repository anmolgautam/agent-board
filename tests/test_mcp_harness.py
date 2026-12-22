"""Self-tests for the ``board mcp`` black-box harness: its leak scan and its bounded writes."""

from pathlib import Path
import json
import os
import sys
from threading import Thread
from time import monotonic

import pytest

from mcp_harness import McpProcess, without_join_handles


SECRET = "f" * 64
HANDLE = "h4ndle0042"


def _frame(request_id: object, payload: dict[str, object]) -> str:
    text = json.dumps(payload, ensure_ascii=False)
    result = {"isError": payload.get("ok") is not True, "content": [{"type": "text", "text": text}]}
    return json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}, separators=(",", ":"))


def _joined(request_id: object, resume: dict[str, object], **data: object) -> str:
    body = {"as": "ada", "kind": "codex", "role": "builder", "channels": ["ctx-fix"], "team": None, "resume": resume}
    return _frame(request_id, {"ok": True, "data": body | data, "board_text": [], "waiting": "Nothing waiting."})


def _resume(**override: object) -> dict[str, object]:
    return {"name": "ada", "handle": HANDLE, "kind": "codex"} | override


def test_only_the_handle_of_a_matched_join_reply_is_left_out() -> None:
    text = without_join_handles(_joined(1, _resume()), {1})
    assert HANDLE not in text
    payload = json.loads(json.loads(text.splitlines()[0])["result"]["content"][0]["text"])
    assert payload["data"]["resume"]["name"] == "ada"
    assert payload["data"]["resume"]["kind"] == "codex"
    assert payload["data"]["channels"] == ["ctx-fix"]


def test_a_value_elsewhere_in_a_join_reply_is_still_scanned() -> None:
    text = without_join_handles(_joined(1, _resume(), team=SECRET), {1})
    assert SECRET in text


@pytest.mark.parametrize("resume", [
    _resume(secret=SECRET),
    {"name": "ada", "kind": "codex"},
    _resume(name="someone-else"),
    _resume(kind="claude"),
    _resume(handle=["not", "a", "handle"]),
    _resume(handle="Not/A/Handle"),
], ids=["extra-key", "missing-handle", "other-name", "other-kind", "non-string-handle", "bad-handle-shape"])
def test_a_join_reply_with_an_unexpected_resume_is_refused(resume: dict[str, object]) -> None:
    with pytest.raises(AssertionError, match="resume"):
        without_join_handles(_joined(1, resume), {1})


def test_a_resume_field_in_any_other_reply_is_scanned() -> None:
    # Same shape as a join reply, but the id was never a board_join call.
    text = without_join_handles(_joined(7, _resume(handle=SECRET[:32])), {1})
    assert SECRET[:32] in text
    leaked = _frame(8, {"ok": True, "data": {"events": [], "resume": {"secret": SECRET}}, "board_text": []})
    assert SECRET in without_join_handles(leaked, {1})


def test_a_refused_join_reply_is_scanned_whole() -> None:
    refused = _frame(1, {"ok": False, "error": "invalid_input", "reason": None, "fix": f"try {SECRET}",
                         "data": {"resume": {"handle": HANDLE}}})
    text = without_join_handles(refused, {1})
    assert SECRET in text
    assert HANDLE in text


def test_non_ascii_text_is_scanned_unescaped() -> None:
    path = "/Users/zoë/.agent-board"
    line = _frame(3, {"ok": True, "data": {"note": path}, "board_text": []})
    assert path not in line  # The wire escapes it twice over.
    assert path in without_join_handles(line, set())


def test_a_write_to_a_child_that_stops_reading_fails_and_reaps_it(tmp_path: Path) -> None:
    """A child that never reads stdin must fail the write at its deadline, not hang the suite."""
    child = McpProcess(tmp_path, dict(os.environ), tmp_path / "stuck.stderr",
                       argv=(sys.executable, "-c", "import time; time.sleep(600)"))
    outcome: list[BaseException | None] = []

    def write() -> None:
        try:
            child.write_raw(b"x" * (4 * 1024 * 1024) + b"\n", timeout=2)
        except BaseException as exc:  # noqa: BLE001 -- recorded for the assertion below
            outcome.append(exc)
        else:
            outcome.append(None)

    writer = Thread(target=write, daemon=True)
    started = monotonic()
    try:
        writer.start()
        writer.join(30)
        assert not writer.is_alive(), "write_raw was still blocked after 30 s"
        assert monotonic() - started < 30
        [error] = outcome
        assert isinstance(error, AssertionError) and "within 2s" in str(error), error
        assert child.proc.poll() is not None, "the stuck child was not reaped"
    finally:
        child.kill()
