"""Owner-side presence cache and rendered page integration."""

from dataclasses import replace
from html.parser import HTMLParser

from agent_board import web
from agent_board.store_presence import AgentPresence, LeadPresence, UnreadPresence, WhoPage
from agent_board.web_cache import TaskLists


def _page(channel, *, now=1000):
    agent = AgentPresence(
        "sample-agent", "codex", "delivery", ("lead",), None, "open", None, 100,
        "quiet", 700, None, (), False, (), UnreadPresence(0, False, None, None),
    )
    return WhoPage(channel, now, 600, LeadPresence(agent.name, 1, "quiet"), (), (agent,), None)


class _Disclosures(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.ids = []
        self.feed(html)

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "details" and attrs.get("class") == "bp-details":
            self.ids.append(attrs.get("id"))


def test_owner_pages_share_snapshot_and_keep_disclosure_ids(board, monkeypatch):
    task = board.create("Presence page")
    channel = board.store.handoff("owner", task, snapshot=True).channel
    reads = []

    def reader(channels):
        reads.append(tuple(channels))
        return {item: _page(item) for item in channels}

    monkeypatch.setattr(board.store, "control_lead", lambda: (channel, "sample-agent"))
    lists = TaskLists(board.store, now=board.clock.now, presence=reader)
    original_changes = board.store._db.total_changes
    overview = web.inbox(board.store, lists, (channel,))
    thread = web.thread(board.store, task, lists)
    for html in (overview, thread):
        assert "Who’s here" in html and "sample-agent" in html
        assert 'id="board-navigation" aria-label="Board" data-live' in html
        assert "lead stays protected" in html
        assert ".board-presence {" in html
    assert _Disclosures(overview).ids == _Disclosures(thread).ids
    assert all(_Disclosures(overview).ids)
    assert reads == [(channel,)]
    assert board.store._db.total_changes == original_changes


def test_presence_cache_expires_at_fifteen_seconds_and_prunes_channels(board):
    tick = [20.0]
    reads = []

    def reader(channels):
        reads.append(tuple(channels))
        return {channel: _page(channel, now=tick[0]) for channel in channels}

    lists = TaskLists(board.store, now=lambda: tick[0], presence=reader)
    assert lists.presence_by_channel({"board": (), "docs": ()})["board"].now == 20
    tick[0] = 34.999
    assert lists.presence_by_channel({"board": ()})["board"].now == 20
    assert lists.presence_by_channel({"board": (), "docs": ()})["docs"].now == 34.999
    tick[0] = 35
    assert lists.presence_by_channel({"board": (), "docs": ()})["board"].now == 35
    assert reads == [("board", "docs"), ("docs",), ("board",)]


def test_cache_filters_extra_and_inconsistent_projections_and_bounds_presence(board):
    names = [f"channel-{index}" for index in range(55)]
    reads = []

    def reader(channels):
        reads.append(tuple(channels))
        page = _page(channels[0])
        return {
            channels[0]: replace(page, agents=page.agents * 31),
            channels[1]: page,
            "unrequested-channel": _page("unrequested-channel"),
        }

    lists = TaskLists(board.store, presence=reader)
    listed = {name: () for name in names}
    result = lists.presence_by_channel(listed)
    assert tuple(result) == (names[0],)
    assert len(result[names[0]].agents) == 30
    assert result[names[0]].next_before is not None
    assert lists.presence_by_channel(listed) == result
    assert reads == [tuple(names[:50])]


def test_optional_reader_keeps_legacy_sidebar_and_styles(board):
    html = web.inbox(board.store, TaskLists(board.store), ())
    assert 'id="agents"' in html
    assert "Who’s here" not in html
    assert ".board-presence {" not in html


def test_disclosure_is_distinct_per_channel_and_stale_control_lead_cannot_claim_protection(board, monkeypatch):
    board.store.join("sample-extra", "codex", channels=["docs"])
    channels = tuple(board.store.list_channels("owner"))
    assert len(channels) == 2
    monkeypatch.setattr(board.store, "control_lead", lambda: (channels[0], "different-lead"))
    lists = TaskLists(board.store, presence=lambda selected: {channel: _page(channel) for channel in selected})
    html = web.inbox(board.store, lists, channels)
    ids = _Disclosures(html).ids
    assert len(ids) == len(set(ids)) == 2
    assert all(ids)
    assert html.count("Lead quiet 5 min: session open.") == 2
    assert "lead stays protected" not in html
