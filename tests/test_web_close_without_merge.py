from agent_board.store_records import Event
from agent_board.web import _system_summary


def _done(data):
    return Event(
        id="e-9", task_id="T1", type="task.done", author="lead", state="done",
        created_at=0.0, cause=None, data=data, recipients=(), subject="",
    )


def test_done_with_merge_sha_renders_as_before():
    state, html = _system_summary(_done({"merged_commit": "abc1234"}), "T1")
    assert state == "done"
    assert html.endswith("marked T1 done at <code>abc1234</code>")


def test_done_without_merge_shows_reason():
    state, html = _system_summary(_done({"merged_commit": None, "reason": "Already <resolved>"}), "T1")
    assert state == "done"
    assert "Closed without merge" in html and "Already &lt;resolved&gt;" in html
    assert "<code></code>" not in html


def test_done_without_merge_or_reason_still_says_so():
    _, html = _system_summary(_done({"merged_commit": None}), "T1")
    assert "Closed without merge" in html and "<code>" not in html
