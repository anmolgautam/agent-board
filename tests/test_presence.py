"""Presence status uses observed windows and independent wall and monotonic times."""

import pytest

from agent_board.presence import WaitEpisode, WaitTicket, idle_without_wait, status, waiting_since


def test_ended_overrides_seen_and_waiting():
    assert status(
        live_handle=None, last_seen=1000, now=1000, monotonic_now=50, quiet_after_seconds=600,
        ticket=WaitTicket("previous", blocked_since=900), last_wait=WaitEpisode("previous", 48, 900),
    ) == "ended"


@pytest.mark.parametrize(("last_seen", "threshold", "expected"), [
    (None, 600, "not seen"),
    (400, 600, "active"),
    (399, 600, "quiet"),
    (900, 30, "quiet"),
])
def test_wall_clock_status(last_seen, threshold, expected):
    assert status(
        live_handle="current", last_seen=last_seen, now=1000, monotonic_now=50, quiet_after_seconds=threshold,
    ) == expected


@pytest.mark.parametrize("last_seen", [None, 1000, 0])
def test_blocked_live_ticket_overrides_seen_status(last_seen):
    assert status(
        live_handle="current", last_seen=last_seen, now=1000, monotonic_now=50, quiet_after_seconds=600,
        ticket=WaitTicket("current", blocked_since=0),
    ) == "waiting"


@pytest.mark.parametrize("ticket", [None, WaitTicket("current")], ids=["poll", "first-check-answer"])
def test_wait_that_did_not_block_does_not_count(ticket):
    assert status(
        live_handle="current", last_seen=1000, now=1000, monotonic_now=50, quiet_after_seconds=600, ticket=ticket,
    ) == "active"


@pytest.mark.parametrize(("monotonic_now", "expected"), [(50, "waiting"), (51, "not seen")])
def test_recent_wait_gap_uses_monotonic_clock(monotonic_now, expected):
    assert status(
        live_handle="current", last_seen=None, now=100_000, monotonic_now=monotonic_now, quiet_after_seconds=600,
        last_wait=WaitEpisode("current", 40, 1000),
    ) == expected


def test_prior_window_waits_do_not_count_after_resume():
    assert status(
        live_handle="current", last_seen=None, now=1000, monotonic_now=50, quiet_after_seconds=600,
        ticket=WaitTicket("previous", blocked_since=990), last_wait=WaitEpisode("previous", 49, 990),
    ) == "not seen"


def test_recent_episode_preserves_first_wall_time():
    assert waiting_since(
        live_handle="current", monotonic_now=50, ticket=WaitTicket("current"),
        last_wait=WaitEpisode("current", 40, 800),
    ) == 800


def test_replaced_ticket_keeps_object_identity():
    assert WaitTicket("current") != WaitTicket("current")


def test_open_wait_is_never_idle_even_before_it_blocks():
    assert idle_without_wait(
        live_handle="current", monotonic_now=5000, wall_now=5000, floor=0,
        ticket=WaitTicket("current"), last_wait=WaitEpisode("current", 1, 1),
    ) is None
    assert idle_without_wait(
        live_handle="current", monotonic_now=5000, wall_now=5000, floor=0,
        ticket=WaitTicket("current", blocked_since=10),
    ) is None


def test_idle_counts_from_the_last_wait_end_on_the_monotonic_clock():
    assert idle_without_wait(
        live_handle="current", monotonic_now=700, wall_now=9999, floor=9999,
        last_wait=WaitEpisode("current", 100, 50),
    ) == 600


def test_ticket_or_episode_of_another_window_does_not_count():
    assert idle_without_wait(
        live_handle="current", monotonic_now=700, wall_now=1000, floor=400,
        ticket=WaitTicket("previous", blocked_since=1), last_wait=WaitEpisode("previous", 699, 1),
    ) == 600


def test_no_known_wait_counts_from_the_wall_clock_floor():
    assert idle_without_wait(live_handle="current", monotonic_now=1, wall_now=1000, floor=400) == 600
    assert idle_without_wait(live_handle="current", monotonic_now=1, wall_now=1000, floor=None) is None


def test_ended_window_has_no_idle_time():
    assert idle_without_wait(live_handle=None, monotonic_now=700, wall_now=1000, floor=0) is None


def _who_reply(**changes):
    agent = {
        "name": "ada", "kind": "codex", "team": "claude", "roles": [], "helper_of": None, "session": "open",
        "ended_at": None, "last_seen_at": 990.0, "status": "active", "status_since": 990.0, "waiting_since": None,
        "claims": [], "claims_more": False, "reviews_owed": [],
        "unread": {"count": 0, "capped": False, "oldest_event": None, "oldest_at": None},
        "pickup": {"source": "w2"}, "archived": False, **changes,
    }
    return {
        "channel": "#c", "now": 1000.0, "quiet_after_seconds": 600, "server_started_at": 0.0,
        "lead": {"holder": None, "generation": 0, "status": None}, "coordinators": [],
        "agents": [agent], "next_before": None, "archived_hidden": 0,
    }


def _rendered(reply):
    from agent_board.cli_presence import project_who, render_who
    return render_who(project_who(reply), clean=str)


def test_who_shows_not_listening_with_oldest_action():
    alert = {"idle_seconds": 720, "oldest_event": "e-41", "oldest_task": "T7", "oldest_at": 100.0}
    text = _rendered(_who_reply(not_listening=alert))
    row = next(line for line in text.splitlines() if line.startswith("ada"))
    assert "not listening 12m" in row
    assert "active" not in row


def test_who_without_the_field_or_with_none_keeps_the_old_status():
    for reply in (_who_reply(), _who_reply(not_listening=None)):
        row = next(line for line in _rendered(reply).splitlines() if line.startswith("ada"))
        assert "active, seen 10s ago" in row and "not listening" not in row


def test_accepted_wait_end_counts_even_when_the_wait_never_blocked():
    assert idle_without_wait(
        live_handle="current", monotonic_now=700, wall_now=9999, floor=0,
        last_wait=WaitEpisode("current", 100, 50), listened=WaitEpisode("current", 650, 650),
    ) == 50
    assert idle_without_wait(
        live_handle="current", monotonic_now=700, wall_now=9999, floor=0, listened=WaitEpisode("current", 650, 650),
    ) == 50


def test_accepted_wait_of_another_window_is_ignored():
    assert idle_without_wait(
        live_handle="current", monotonic_now=700, wall_now=1000, floor=400,
        listened=WaitEpisode("previous", 699, 699),
    ) == 600


def test_who_marks_an_inbox_backlog_alert():
    alert = {"idle_seconds": 720, "oldest_event": "e-41", "oldest_task": None, "oldest_at": 100.0,
             "reason": "inbox_backlog"}
    row = next(line for line in _rendered(_who_reply(not_listening=alert)).splitlines() if line.startswith("ada"))
    assert "not listening 12m (unread backlog)" in row


@pytest.mark.parametrize("reason", [["action"], {"a": 1}, 3, "other"])
def test_who_rejects_a_malformed_not_listening_reason(reason):
    from agent_board.cli_presence import project_who
    from agent_board.client import InvalidResponse
    alert = {"idle_seconds": 720, "oldest_event": "e-41", "oldest_task": None, "oldest_at": 100.0, "reason": reason}
    with pytest.raises(InvalidResponse):
        project_who(_who_reply(not_listening=alert))
