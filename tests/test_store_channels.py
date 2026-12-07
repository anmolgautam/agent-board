import pytest

from agent_board.errors import InvalidInput, NotFound
from agent_board.store import Store
from conftest import legacy_channels, BUILDER, OWNER, REVIEWER


def test_owner_channels_include_task_and_membership_channels(tmp_path):
    store = Store(tmp_path / "board.sqlite")
    try:
        store.bootstrap_owner()
        assert store.list_channels(OWNER) == []
        store.join(BUILDER, "codex", channels=["ops"])
        store.join(REVIEWER, "claude", channels=["archive"])
        legacy_channels(store, REVIEWER, ["archive", "docs"])
        legacy_channels(store, BUILDER, ["ops", "archive", "docs"], team="claude")
        store.coordinator_take(REVIEWER, "archive")
        store.coordinator_take(REVIEWER, "docs")
        store.create_task(REVIEWER, "archive", "Retain a task", builder=BUILDER, reviewer=REVIEWER)
        store.create_task(REVIEWER, "docs", "Write a guide", builder=BUILDER, reviewer=REVIEWER)

        assert store.list_channels(OWNER) == ["archive", "docs", "ops"]
    finally:
        store.close()


def test_agent_channels_are_limited_to_its_memberships(board):
    store = board.store
    store.join("writer", "claude", channels=["ops"])
    legacy_channels(store, "writer", ["ops", "docs", "ops"])
    store.join("guest", "claude")
    legacy_channels(store, "guest", [])

    assert store.list_channels("writer") == ["docs", "ops"]
    assert store.list_channels("writer", limit=1) == ["docs"]
    assert store.list_channels("guest") == []
    with pytest.raises(NotFound):
        store.list_channels("unknown")


def test_owner_channel_list_clamps_to_page_size(board):
    channels = [f"group-{i:02}" for i in range(50)]
    for i, channel in enumerate(reversed(channels)):
        board.store.join(f"member-{i}", "claude", channels=[channel])
    expected = ["#ctx-fix", *channels[:49]]

    assert board.store.list_channels(OWNER) == expected
    assert board.store.list_channels(OWNER, limit=100) == expected
    assert board.store.list_channels(OWNER, limit=2) == expected[:2]
    with pytest.raises(InvalidInput):
        board.store.list_channels(OWNER, limit=0)
