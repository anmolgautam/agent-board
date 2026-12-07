"""Presence status uses observed windows and independent wall and monotonic times."""

import pytest

from agent_board.presence import WaitEpisode, WaitTicket, status, waiting_since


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
