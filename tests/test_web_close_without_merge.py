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


def _card(merged_commit):
    from types import SimpleNamespace

    return SimpleNamespace(
        state="done", builder="b", reviewer="r", review_commit="abc1234", current_verdict=None,
        review_request_id=None, open_decisions=(), merged_commit=merged_commit,
    )


def test_legacy_header_for_a_close_without_merge_does_not_claim_a_merge():
    from agent_board.web import _now_line

    assert _now_line(_card(None))[1] == "Done · Closed without merge"


def test_legacy_header_for_a_merged_close_names_the_commit():
    from agent_board.web import _now_line

    assert _now_line(_card("def5678"))[1] == "Done · merged at def5678"
