"""Owner-side presence rendering from fictional projections."""

from dataclasses import replace

from agent_board.store_presence import (
    AgentPresence, ClaimPresence, LeadPresence, NotListening, NotListeningAgent, ReviewOwed, UnreadPresence, WhoPage,
)
from agent_board.web_presence import PRESENCE_STYLE, render_presence


def _agent(name="member", **changes):
    base = AgentPresence(
        name, "codex", "delivery", (), None, "open", None, 1100, "active", 1100, None, (), False, (),
        UnreadPresence(0, False, None, None),
    )
    return replace(base, **changes)


def _page(*agents, lead=None, next_before=None, alerts=None, more=0):
    if alerts is None:
        alerts = tuple(NotListeningAgent(row.name, row.not_listening) for row in agents if row.not_listening is not None)
    return WhoPage("general", 1150, 900, lead or LeadPresence(None, 0, None), (), agents, next_before, 0, alerts, more)


def test_lead_then_coordinators_then_members_and_helper_context():
    page = _page(
        _agent("aaron"),
        _agent("zed", roles=("coordinator",)),
        _agent("leila", roles=("lead", "coordinator")),
        _agent("bea", helper_of="leila", roles=("helper",)),
        _agent("ciara", roles=("coordinator",)),
        lead=LeadPresence("leila", 1, "active"),
    )

    html = render_presence(page, now=1200)

    assert html.index(">leila<") < html.index(">ciara<") < html.index(">zed<") < html.index(">aaron<") < html.index(">bea<")
    assert "Helper of leila" in html
    assert "Coordinator" in html
    assert "<ul " in html and "<li " in html and "<h2" in html
    assert ">codex<" in html


def test_every_status_quiet_lead_and_configured_threshold():
    page = _page(
        _agent("lead", session="open", status="quiet", status_since=0, roles=("lead",)),
        _agent("waiting", status="waiting", waiting_since=1140),
        _agent("active"),
        _agent("ended", status="ended", session="ended", ended_at=1000),
        _agent("unseen", status="not seen", last_seen_at=None),
        lead=LeadPresence("lead", 1, "quiet"),
    )
    html = render_presence(page, now=1200)
    for label in ("Quiet · 20 min", "Waiting · 1 min", "Active", "Ended", "Not seen"):
        assert label in html
    assert "over 15 minutes" in html
    assert "Lead quiet 20 min: session open." in html
    assert "stays protected" not in html
    controlled = render_presence(page, now=1200, control_channel=True)
    assert "Lead quiet 20 min: session open, lead stays protected." in controlled
    assert "var(--blocked)" in PRESENCE_STYLE


def test_work_links_unread_cap_and_pickup_unknown():
    row = _agent(
        claims=(ClaimPresence("c-10", "T12", "Check the &lt;docs&gt;", "building", 1500),),
        claims_more=True,
        reviews_owed=(ReviewOwed("T13", "e-45"),),
        unread=UnreadPresence(50, True, "e-41", 800),
    )
    html = render_presence(_page(row), now=1200)
    assert 'href="/tasks/T12"' in html and 'href="/tasks/T13"' in html
    assert "More claims" in html
    assert '<details class="bp-details" id="bp-details-' in html
    assert '<summary><span class="bp-dot bp-active"' in html
    assert "Last board request 1 min ago" in html and "50+ unread · pickup unknown" in html
    assert "e-41" not in html and "e-45" not in html


def test_empty_and_truncated_groups():
    assert "No agents in this channel." in render_presence(_page(), now=1200)
    html = render_presence(_page(_agent(), next_before="internal-cursor"), now=1200)
    assert "More agents in this channel." in html
    assert "internal-cursor" not in html


def test_compact_agent_row_shows_status_colour_crown_and_one_task_chip():
    row = _agent(
        "leila", roles=("lead",),
        claims=(ClaimPresence("c-10", "T12", "Ship docs", "building", 1500),),
        reviews_owed=(ReviewOwed("T13", "e-45"),),
    )
    html = render_presence(_page(row), now=1200)
    summary = html.split("<summary", 1)[1].split("</summary>", 1)[0]
    assert "1 active" in html
    assert 'class="bp-dot bp-active"' in summary
    assert 'class="bp-name ac ac-' in summary
    assert "#u-crown" in summary
    assert 'href="/tasks/T12"' in html.split("</summary>", 1)[1]
    assert "T13" not in summary
    assert "delivery" in html and "Ship docs" in html


def test_inactive_group_is_closed_and_preserves_lead_and_current_work():
    old = dict(status="quiet", last_seen_at=100, status_since=100)
    html = render_presence(
        _page(
            _agent("recent", status="quiet", last_seen_at=300),
            _agent("old-idle", **old),
            _agent("old-lead", roles=("lead",), **old),
            _agent("old-builder", claims=(ClaimPresence("c-2", "T2", "Build", "fixing", None),), **old),
            _agent("unseen", status="not seen", last_seen_at=None),
            lead=LeadPresence("old-lead", 1, "quiet"),
        ), now=86_500,
    )
    open_rows, folded = html.split('<details class="bp-inactive" id="bp-inactive-', 1)
    assert "open" not in folded.split(">", 1)[0]
    assert "Inactive (1)" in folded and "old-idle" in folded
    for name in ("recent", "old-lead", "old-builder", "unseen"):
        assert name in open_rows
    assert 'class="bp-row bp-dim"' in open_rows


def test_rendered_fields_are_escaped_and_task_links_stay_local():
    row = _agent(
        name='<img src="fixture">',
        kind='a"kind',
        helper_of="<parent>",
        claims=(ClaimPresence("c-10", "../other", "<fixture>", "building", None),),
    )
    html = render_presence(replace(_page(row), channel="<channel>"), now=1200)
    for escaped in ("&lt;img", "a&quot;kind", "&lt;parent&gt;", "&lt;channel&gt;"):
        assert escaped in html
    assert "<img" not in html
    assert 'href="/tasks/../other"' not in html


def test_not_listening_agent_shows_status_and_owner_notice_with_oldest_action():
    quiet_one = NotListening(720, "e-41", "T7", 400.0)
    page = _page(_agent("ada", not_listening=quiet_one), _agent("bob"))

    html = render_presence(page, now=1200)

    assert "Not listening · 12 min" in html
    notice = html[html.index("bp-notice"):]
    assert "ada" in notice and "e-41" in notice and "13 min" in notice
    assert '<a href="/tasks/T7">T7</a>' in notice
    assert "bob" not in notice


def test_notice_names_a_roomless_action_and_caps_the_agent_list():
    flagged = [_agent(f"agent{index}", not_listening=NotListening(600, f"e-{index}", None, 100.0)) for index in range(7)]

    html = render_presence(_page(*flagged), now=1200)

    notice = html[html.index("bp-notice"):]
    assert notice.count("<li>") == 5
    assert "2 more" in notice
    assert "<a href=\"/tasks/" not in notice


def test_no_notice_without_a_not_listening_agent():
    assert "bp-notice" not in render_presence(_page(_agent("ada")), now=1200)
    assert "Not listening" not in render_presence(_page(_agent("ada")), now=1200)


def test_notice_comes_from_the_page_alert_list_not_the_rendered_roster():
    alert = NotListening(900, "e-9", "T3", 100.0)
    page = _page(_agent("ada"), alerts=(NotListeningAgent("zed", alert),), more=2)

    html = render_presence(page, now=1200)

    notice = html[html.index("bp-notice"):]
    assert "zed" in notice and "e-9" in notice
    assert "2 more not listening" in notice


def test_all_boards_presence_answers_with_large_shared_inboxes(board):
    import asyncio
    import json
    from time import perf_counter

    from agent_board.store_presence import PresenceActivity
    from agent_board.store_threads import AllBoards
    from agent_board.web_api.boards import list_presence
    from agent_board.web_api.context import ApiContext, BootstrapCache
    from agent_board.web_api.pagination import BoardPageQuery, CursorCodec
    from agent_board.web_api.reader import ReadPool
    from conftest import COORDINATOR, legacy_channels
    from helpers_server import CHANNEL

    channels = [CHANNEL, *(f"board-{i}" for i in range(39))]
    names = [f"reader-{i}" for i in range(12)]
    for name in names:
        board.store.join(name, "codex", channels=[CHANNEL], team="claude")
        legacy_channels(board.store, name, channels, team="claude")
    db = board.store._db
    with board.store._write() as now:
        room = db.execute("SELECT id FROM threads WHERE channel=? AND kind='room'", (CHANNEL,)).fetchone()[0]
        post = (room, "post", COORDINATOR, "ready", now, json.dumps({"mentions": names}))
        db.executemany(
            "INSERT INTO events(thread_id,type,author,state,created_at,data) VALUES (?,?,?,?,?,?)",
            [post] * 10_000,
        )
        db.execute(
            "INSERT INTO inbox(agent,event_id) SELECT value,e.id FROM json_each(?) CROSS JOIN events e "
            "WHERE e.thread_id=? AND e.type=?",
            (json.dumps(names), room, "post"),
        )
        oldest = db.execute("SELECT min(id) FROM events WHERE thread_id=? AND type=?", (room, "post")).fetchone()[0]
    board.clock.advance(700)
    activity = PresenceActivity({}, {}, {}, 1000.0, 0.0)
    pool = ReadPool(board.path)
    pool.start()

    async def check():
        context = ApiContext(
            AllBoards(), "test-generation", CursorCodec(b"x" * 32, "test-generation"),
            board.clock.now(), BootstrapCache().bind(b"principal"), lambda: activity, pool, lambda: None,
        )
        return await list_presence(context, BoardPageQuery(board=None, limit=50))

    start = perf_counter()
    try:
        page = asyncio.run(check())
    finally:
        elapsed = (perf_counter() - start) * 1000
        pool.close()
        pool.wait_closed()
    print(f"All boards with 12 idle agents, 40 boards and 10000 posts took {elapsed:.1f} ms")
    assert {item.name: item.not_listening.oldest_event for item in page.items if item.not_listening} == {
        name: f"e-{oldest}" for name in names
    }


def test_inbox_backlog_notice_says_the_unread_backlog_hid_the_action():
    backlog = NotListening(900, "e-9", None, 100.0, "inbox_backlog")
    page = _page(_agent("ada", not_listening=backlog))

    html = render_presence(page, now=1200)

    notice = html[html.index("bp-notice"):]
    assert "ada is not listening. Unread backlog too large to check; oldest unread: e-9" in notice
    assert "Oldest pending action" not in notice
