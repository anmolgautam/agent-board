"""Task post mentions resolve roles the same way as questions, and report unmatched ones."""

import pytest

from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER

CHANNEL = "#ctx-fix"


@pytest.fixture
def setup(board):
    store = board.store
    store.team_create(COORDINATOR, CHANNEL, "other")
    store.join("other-coord", "claude", channels=[CHANNEL], team="other")
    task = board.create()
    store._db.execute("UPDATE teams SET coordinator=? WHERE channel=? AND name='claude'", (REVIEWER, CHANNEL))
    return store, task, REVIEWER


def _inbox_has(store, agent, event):
    return event.id in {e.id for e in store.inbox(agent)}


def test_lead_mention_reaches_the_channel_lead(setup):
    store, task, _ = setup
    event = store.post(BUILDER, task, "@lead please look")
    assert _inbox_has(store, COORDINATOR, event)
    assert event.data["mentions"] == [COORDINATOR]
    assert "unmatched_mentions" not in event.data


def test_coordinator_mention_reaches_the_team_coordinator(setup):
    store, task, team_coord = setup
    assert team_coord not in (BUILDER, COORDINATOR)
    event = store.post(BUILDER, task, "@coordinator ping")
    assert _inbox_has(store, team_coord, event)
    assert event.data["mentions"] == [team_coord]


def test_coordinator_mention_falls_back_to_lead_without_team_coordinator(setup):
    store, task, _ = setup
    store._db.execute("UPDATE teams SET coordinator=NULL WHERE name='claude'")
    event = store.post(BUILDER, task, "@coordinator ping")
    assert event.data["mentions"] == [COORDINATOR]


def test_team_mention_reaches_that_teams_coordinator(setup):
    store, task, _ = setup
    event = store.post(BUILDER, task, "@team:other hello")
    assert event.data["mentions"] == ["other-coord"]
    assert _inbox_has(store, "other-coord", event)


def test_unmatched_mentions_are_listed_and_not_an_error(setup):
    store, task, _ = setup
    event = store.post(BUILDER, task, "use @pytest.fixture and @nobody and @team:ghost")
    assert event.data["unmatched_mentions"] == ["nobody", "pytest", "team:ghost"]
    assert event.data["mentions"] == []


def test_named_agent_still_matches(setup):
    store, task, _ = setup
    event = store.post(BUILDER, task, f"@{REVIEWER} and @{OBSERVER}")
    assert REVIEWER in event.data["mentions"]
    assert "unmatched_mentions" not in event.data
