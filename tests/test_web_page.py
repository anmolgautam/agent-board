"""C1: the workspace page (sidebar, task list over activity, task page) on today's data."""

from contextlib import closing
from html import escape, unescape
from html.parser import HTMLParser
from http.client import HTTPConnection
import re
from urllib.parse import urlsplit

import pytest

from agent_board import web
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import http_board  # noqa: F401


SCRIPT = "<script>window.injected = true</script>"
ATTRIBUTE = '"><img onerror=alert(1)>'
HOSTILE = f"{SCRIPT} {ATTRIBUTE}"
CHANNEL = "#ctx-fix"
REVIEW_COMMIT = "a1b2c30" + "0" * 33


class Tags(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_startendtag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def named(self, tag):
        return [attrs for name, attrs in self.tags if name == tag]


def element(html: str, element_id: str) -> str:
    """Return the raw HTML of the element carrying ``id``, including nested same-name tags."""
    start = html.rindex("<", 0, html.index(f'id="{element_id}"'))
    tag = re.match(r"<(\w+)", html[start:]).group(1)
    depth = 0
    for match in re.finditer(rf"<(/?){tag}\b[^>]*?(/?)>", html[start:]):
        if match.group(1):
            depth -= 1
        elif not match.group(2):
            depth += 1
        if depth == 0:
            return html[start:start + match.end()]
    raise AssertionError(f"unclosed {element_id}")


def overview(store: Store, lists: web.TaskLists | None = None) -> str:
    return web.inbox(store, lists or web.TaskLists(store), (CHANNEL,))


def task_page(store: Store, task: str, lists: web.TaskLists | None = None) -> str:
    return web.thread(store, task, lists or web.TaskLists(store))


def review(board, task, claim, *, result, text, commit=REVIEW_COMMIT):
    request = board.store.review_request(BUILDER, task, claim.id, commit)
    return board.store.verdict(REVIEWER, task, commit, result, text, cause=request.id)


@pytest.fixture
def states(board):
    """One task in each of the main states, created oldest first."""
    ready = board.create("Ready task")
    building, _ = board.start()
    in_review, claim = board.start()
    board.store.review_request(BUILDER, in_review, claim.id, REVIEW_COMMIT)
    fixing, claim = board.start()
    review(board, fixing, claim, result="findings", text="- P1 a.py:1 broken")
    blocked, claim = board.start()
    board.question(blocked, claim)
    passed, claim = board.start()
    verdict = review(board, passed, claim, result="pass", text="Looks good")
    done, claim = board.start()
    verdict = review(board, done, claim, result="pass", text="Looks good")
    board.store.mark_done(COORDINATOR, done, merged="d0" * 20, cause=verdict.id)
    return {"ready": ready, "building": building, "in_review": in_review, "fixing": fixing,
            "blocked_owner": blocked, "passed_review": passed, "done": done}


# --- layout ------------------------------------------------------------------------------------


def test_page_has_three_live_panes_and_a_phone_switcher(board):
    task = board.create()
    for html, default in ((overview(board.store), "tasks"), (task_page(board.store, task), "task")):
        tags = Tags(html)
        panes = {attrs.get("id"): (name, attrs) for name, attrs in tags.tags if "pane" in (attrs.get("class") or "").split()}
        assert [panes[key][0] for key in ("board-navigation", "pane-channel", "pane-detail")] == ["nav", "main", "aside"]
        live = {attrs.get("id") for _, attrs in tags.tags if "data-live" in attrs}
        assert {"board-navigation", "ch-head", "tasks", "feed", "pane-detail"} <= live
        assert f'data-default-tab="{default}"' in html
        switcher = element(html, "tabbar")
        assert re.findall(r'data-tab="(\w+)"', switcher) == ["board", "tasks", "feed", "task"]
        assert "max-width: 759px" in web._STYLE


def test_task_list_sits_above_the_activity_feed(board):
    task = board.create()
    centre = element(task_page(board.store, task), "pane-channel")
    assert centre.index('id="tasks"') < centre.index('id="feed"')


def test_task_list_groups_by_state_in_urgency_order(board, states):
    html = overview(board.store)
    tasks = element(html, "tasks")
    groups = re.findall(r'<details class="grp" id="grp-(\w+)"', tasks)
    assert groups == ["blocked_owner", "fixing", "in_review", "building", "ready", "passed_review", "done"]
    labels = re.findall(r'<span class="grp-label">([^<]+)</span><span class="n">(\d+)</span>', tasks)
    assert labels[:3] == [("Needs owner", "1"), ("Fixing", "1"), ("In review", "1")]
    for state, task in states.items():
        group = element(tasks, f"grp-{state}")
        assert f'href="/tasks/{task}"' in group and f'href="#i-{state}"' in group
    assert "open" not in re.match(r"<details[^>]*>", element(tasks, "grp-done")).group(0)
    assert " open" in re.match(r"<details[^>]*>", element(tasks, "grp-fixing")).group(0)


def test_rows_show_builder_to_reviewer_avatars_and_mark_the_open_task(board):
    first = board.create()
    second = board.store.create_task(COORDINATOR, CHANNEL, "Nobody builds this", reviewer=REVIEWER).task_id
    html = task_page(board.store, first)
    tasks = element(html, "tasks")
    rows = dict(re.findall(r'href="/tasks/(T\d+)"([^>]*)>', tasks))
    assert 'aria-current="page"' in rows[first] and "aria-current" not in rows[second]
    first_row = tasks.split(f'href="/tasks/{first}"', 1)[1].split("</a>", 1)[0]
    assert re.findall(r'<i class="av ac ac-\d+"[^>]*>(\w+)</i>', first_row) == ["CB", "CR"]
    assert f"{BUILDER} builds, {REVIEWER} reviews" in first_row
    second_row = tasks.split(f'href="/tasks/{second}"', 1)[1].split("</a>", 1)[0]
    assert '<span class="av none"' in second_row and "unassigned builds" in second_row


def test_sidebar_has_needs_you_channels_and_agents(board, states):
    html = overview(board.store)
    side = element(html, "board-navigation")
    needs = element(side, "needs-you")
    blocked = states["blocked_owner"]
    assert "per tool or overall?" in needs and f'href="/tasks/{blocked}?full=1&amp;before=e-' in needs
    assert f"answer in {COORDINATOR}" in needs
    channels = element(side, "channels")
    assert f'href="/#channel={CHANNEL.replace("#", "%23")}"' in channels and f">{CHANNEL}<" in channels
    agents = element(side, "agents")
    names = re.findall(r'<span class="nm ac ac-\d+">([^<]+)</span>', agents)
    assert names[0] == COORDINATOR and {BUILDER, REVIEWER} <= set(names)
    assert 'aria-label="coordinator"' in agents.split(BUILDER, 1)[0]


def test_sidebar_folds_each_channels_open_questions_and_decisions(board):
    task, claim = board.start()
    asked = board.store.ask(BUILDER, task, f"@{REVIEWER}", "Which **lock** order?")
    decision = board.question(task, claim)
    channels = element(element(overview(board.store), "board-navigation"), "channels")
    fold = element(channels, "pend-0")
    assert fold.startswith('<details class="pend"') and " open" not in fold.split(">", 1)[0]
    assert "1 question · 1 decision open" in fold
    for event in (asked, decision):
        assert f'href="{escape(web._event_url(task, event.id))}"' in fold
    assert "Which <strong>lock</strong> order?" in fold


def _replace_lead(board, successor):
    """Replace the channel lead with a compare-and-swap on the current holder and generation."""
    current = board.store.lead_take(COORDINATOR, CHANNEL)
    board.store.coordinator_take(successor, CHANNEL, replace=True, expect=f"{current.holder}:{current.generation}")


def test_owner_answers_go_through_the_current_coordinator(board):
    task, claim = board.start()
    ask = board.question(task, claim)
    _replace_lead(board, OBSERVER)
    lists = web.TaskLists(board.store)
    assert f"answer in {OBSERVER}" in element(overview(board.store, lists), "needs-you")
    assert f"Answer in {OBSERVER}" in element(overview(board.store, lists), "inbox")
    card = element(element(task_page(board.store, task, lists), "thread"), ask.id)
    assert f"answer in {OBSERVER}" in card and f"answer in {COORDINATOR}" not in card


def test_relay_after_handover_survives_an_older_blocked_task(board):
    """Review C1 P1-2: the blocked task is off the 50-task list; the pending decision still names the channel."""
    task, claim = board.start()
    ask = board.question(task, claim)
    for n in range(50):
        board.create(f"Newer task {n}")
    _replace_lead(board, OBSERVER)
    lists = web.TaskLists(board.store)
    html = overview(board.store, lists)
    assert f'href="/tasks/{task}"' not in element(html, "tasks")
    for region in ("needs-you", "inbox"):
        text = element(html, region)
        shown = re.sub(rf"from <b[^>]*>{re.escape(COORDINATOR)}</b>", "", text)
        assert f"nswer in {OBSERVER}" in text and COORDINATOR not in shown
    assert ask.id


def test_relay_unknown_when_the_lookup_is_truncated_links_to_the_handoff(board):
    task, claim = board.start()
    ask = board.question(task, claim)
    unknown = web._Board({}, {}, {}, [ask])
    side = web._needs_you(unknown)
    assert "answer in" not in side and COORDINATOR not in side
    assert "via its coordinator" in side
    card = web._decision_card(ask, None, unknown.relay(ask), is_open=True)
    assert f'href="/tasks/{task}#handoff"' in card and f"Answer in {COORDINATOR}" not in card


def _other_channel_decisions(board, count):
    board.store.join("other-lead", "claude", channels=["#other"])
    board.store.coordinator_take("other-lead", "#other")
    for n in range(count):
        task = board.store.create_task("other-lead", "#other", f"Other {n}").task_id
        cause = board.store.post("other-lead", task, "decide")
        board.store.decision_ask("other-lead", task, f"Other decision {n}", "yes", ["yes", "no"], cause=cause.id)


def test_feed_never_calls_an_open_decision_answered(board):
    """Review C1 P1-1: an open decision outside the newest 50 board-wide must not read as answered."""
    task, claim = board.start()
    ask = board.question(task, claim)
    _other_channel_decisions(board, 50)
    page = task_page(board.store, task)
    assert "Waiting on you" in element(element(page, "thread"), ask.id)
    feed = element(page, "feed")
    card = feed.split(f'href="/tasks/{task}#{ask.id}"', 1)[1].split('class="msg"', 1)[0]
    assert "Answered" not in card and "Waiting on you" in card


def test_feed_decision_with_unknown_status_links_to_the_task(board):
    task, claim = board.start()
    ask = board.question(task, claim)
    feed = web._feed([ask], web._Board({}, {}, {}, []))
    assert "Answered" not in feed and "Waiting on you" not in feed
    assert f'href="/tasks/{task}#handoff"' in feed


def _get(http, path, headers):
    address = urlsplit(http.origin)
    with closing(HTTPConnection(address.hostname, address.port, timeout=5)) as connection:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8")


def test_every_generated_event_link_lands_on_a_page_with_its_target(http_board):
    """Review C1 P1-3: follow each link to an event and find the event's id in the response."""
    task, claim = http_board.start()
    commit = http_board.make_commit("Change with review findings")
    path = f"/tasks/{task}"
    question = http_board.ok("POST", path + "/ask", as_agent=BUILDER,
                             body={"target": f"@{REVIEWER}", "text": "Which lock order?"})
    review = http_board.ok("POST", path + "/review/request", as_agent=BUILDER,
                           body={"claim_id": claim, "commit": commit})
    verdict = http_board.ok("POST", path + "/review/verdict", as_agent=REVIEWER, body={
        "commit": commit, "cause": review["id"], "result": "findings", "text": "- P1 a.py:1 broken"})
    ask = http_board.question(task, claim)
    for n in range(55):
        http_board.ok("POST", path + "/post", as_agent=BUILDER, body={"text": f"Update {n}"})
    owner = http_board.owner_headers()
    links = set()
    for page in ("/legacy", "/legacy" + path):
        status, html = _get(http_board, page, owner)
        assert status == 200
        links |= {(page, unescape(href)) for href in re.findall(r'href="([^"]*#e-\d+)"', html)}
    targets = {href.rsplit("#", 1)[1] for _, href in links}
    assert {question["id"], verdict["id"], ask["id"]} <= targets
    for page, href in links:
        url, target = href.rsplit("#", 1)
        status, html = _get(http_board, url or page, owner)
        assert status == 200 and f'id="{target}"' in html, href


def test_needs_you_is_quiet_when_nothing_waits(board):
    board.create()
    side = element(overview(board.store), "board-navigation")
    assert 'id="needs-you"' not in side and "Nothing needs you" in side


# --- task page -----------------------------------------------------------------------------------


def test_task_page_has_a_now_strip_and_short_properties(board):
    task, _ = board.start()
    head = element(task_page(board.store, task), "handoff")
    now = element(head, "now")
    assert f"{BUILDER} is building" in now and f"Next to act · {BUILDER}" in now
    props = re.findall(r"<dt>([^<]+)</dt>", head.split('class="more-props"', 1)[0])
    assert props == ["Builder", "Reviewer", "Commit"]
    more = element(head, "more-props")
    assert more.startswith("<details") and " open" not in more.split(">", 1)[0]
    for label in ("Coordinator", "Worktree", "Owns files", "Decisions", "Open questions"):
        assert f"<dt>{label}</dt>" in more


def test_initials_follow_the_first_two_name_parts(board):
    assert [web._initials(name) for name in ("lead-1", "codex-rev-1", "codex-1", "opus", "claude-coord")] == [
        "L1", "CR", "C1", "OP", "CC",
    ]


def test_stale_task_asks_for_a_replacement_builder(board):
    """Review C1 P1-4: the coordinator may not be eligible to take over (kind and worktree rules)."""
    task, _ = board.start()
    board.clock.advance(601)
    now = element(element(task_page(board.store, task), "handoff"), "now").replace("&#x27;", "'")
    assert f"{BUILDER}'s editing lease ended" in now
    assert f"Next to act · a replacement builder; {COORDINATOR} can arrange the takeover" in now
    assert "by takeover" not in now


def test_brief_and_posts_render_markdown(board):
    task = board.store.create_task(
        COORDINATOR, CHANNEL, "Fix `wait` exit codes\n\n## Done means\n- **red** test first\n- `make ci`",
        builder=BUILDER, reviewer=REVIEWER,
    ).task_id
    post = board.store.post(BUILDER, task, "Use `wait` **now**\n\n1. one\n2. two")
    thread = element(task_page(board.store, task), "thread")
    brief = element(thread, "e-1")
    assert "<h2>Done means</h2>" in brief and "<li><strong>red</strong> test first</li>" in brief
    assert '<details class="brief"' in brief
    body = element(thread, post.id)
    assert "<code>wait</code> <strong>now</strong>" in body and "<ol><li>one</li><li>two</li></ol>" in body
    title = element(task_page(board.store, task), "handoff")
    assert "<h1 class=\"d-title\">Fix <code>wait</code> exit codes</h1>" in title


def test_questions_show_with_their_answers(board):
    task, _ = board.start()
    asked = board.store.ask(BUILDER, task, f"@{REVIEWER}", "Per tool or **overall**?")
    answered = board.store.answer(REVIEWER, asked.data["question_id"], "Overall, see `clear.py`.")
    later = board.store.ask(BUILDER, task, "@coordinator", "Who reviews?")
    thread = element(task_page(board.store, task), "thread")
    card = element(thread, asked.id)
    assert "Per tool or <strong>overall</strong>?" in card
    assert element(card, answered.id).startswith('<article class="reply"')
    assert "Overall, see <code>clear.py</code>." in element(card, answered.id)
    assert thread.count(f'id="{answered.id}"') == 1
    open_card = element(thread, later.id)
    assert "Waiting for" in open_card and "coordinator" in open_card


def test_decisions_show_recommendation_and_answer(board):
    task, claim = board.start()
    ask = board.question(task, claim)
    page = task_page(board.store, task)
    card = element(element(page, "thread"), ask.id)
    assert "Recommendation" in card and "overall" in card and f"answer in {COORDINATOR}" in card
    answer = board.store.decision_answer(COORDINATOR, ask.data["decision_id"], "overall")
    card = element(element(task_page(board.store, task), "thread"), ask.id)
    reply = element(card, answer.id)
    assert "owner" in reply and f"relayed by {COORDINATOR}" in reply and "Waiting on you" not in card


LONG_VERDICT = "Three findings at a1b2c30.\n- P1 a.py:1 first broken thing\n- P2 b.py:2 second\n- P2 c.py:3 third\n" + "".join(
    f"Detail line {n} that explains the problem at length.\n" for n in range(300)
)


def test_verdict_folds_to_one_line_with_a_count(board):
    task, claim = board.start()
    verdict = review(board, task, claim, result="findings", text=LONG_VERDICT)
    thread = element(task_page(board.store, task), "thread")
    card = element(thread, verdict.id)
    fold = element(card, f"fold-{verdict.id}")
    assert fold.startswith('<details class="verdict"') and " open" not in fold.split(">", 1)[0]
    summary = fold.split("<summary", 1)[1].split("</summary>", 1)[0]
    assert "3 findings" in summary and "P1" in summary and "P2 ×2" in summary
    assert "Three findings at a1b2c30." in summary and "Detail line" not in summary
    assert "Detail line 299" in fold


def test_open_findings_cell_shows_an_excerpt_and_links_to_the_verdict(board):
    """BK-25: a long verdict no longer makes the summary hundreds of lines tall."""
    task, claim = board.start()
    verdict = review(board, task, claim, result="findings", text=LONG_VERDICT)
    head = element(task_page(board.store, task), "handoff")
    assert "Detail line" not in head and len(head) < 6000
    assert "Three findings at a1b2c30." in head and f'href="#{verdict.id}"' in head
    assert "3 findings" in head


def test_pass_verdict_folds_too(board):
    task, claim = board.start()
    verdict = review(board, task, claim, result="pass", text="All good.\n\nChecked the race twice.")
    fold = element(element(task_page(board.store, task), "thread"), f"fold-{verdict.id}")
    assert "Passed" in fold.split("</summary>", 1)[0] and "Checked the race twice." in fold


# --- activity feed -------------------------------------------------------------------------------


def test_feed_shows_recent_channel_events_without_duplicate_ids(board):
    task, _ = board.start()
    post = board.store.post(BUILDER, task, "Red test written, **fails** as expected.")
    html = task_page(board.store, task)
    feed = element(html, "feed")
    assert "<strong>fails</strong>" in feed and f'href="/tasks/{task}#{post.id}"' in feed
    assert "<article" not in feed and f'id="{post.id}"' not in feed
    assert html.count(f'id="{post.id}"') == 1


def test_feed_is_bounded_and_newest_tasks_first(board):
    clock = board.clock
    tasks = [board.create(f"Task number {n}") for n in range(10)]
    for task in tasks:
        board.store.post(COORDINATOR, task, f"note on {task}")
    feed = element(overview(board.store, web.TaskLists(board.store, now=clock.now)), "feed")
    shown = set(re.findall(r'href="/tasks/(T\d+)#', feed))
    assert shown == set(tasks[-8:])
    assert len(re.findall(r'class="(?:msg|sys)"', feed)) <= 30
    times = [float(value) for value in re.findall(r'data-at="([\d.]+)"', feed)]
    assert times == sorted(times)


def test_feed_reads_are_shared_for_five_seconds(board, monkeypatch):
    task = board.create()
    calls = []
    original = Store.read_thread

    def track(store, actor, task_id, **kwargs):
        calls.append(task_id)
        return original(store, actor, task_id, **kwargs)

    monkeypatch.setattr(Store, "read_thread", track)
    lists = web.TaskLists(board.store, now=board.clock.now)
    overview(board.store, lists)
    first = len(calls)
    assert first == 1
    board.clock.advance(4)
    overview(board.store, lists)
    assert len(calls) == first
    board.clock.advance(1)
    overview(board.store, lists)
    assert len(calls) == 2 * first
    assert task in calls


# --- safety ----------------------------------------------------------------------------------------


def test_hostile_text_is_escaped_in_every_pane(board):
    task = board.store.create_task(
        COORDINATOR, CHANNEL, f"Title {HOSTILE}\n\nBrief {HOSTILE}", builder=BUILDER, reviewer=REVIEWER,
    ).task_id
    claim = board.store.claim(BUILDER, task, worktree=board.worktree)
    board.store.post(BUILDER, task, f"Post {HOSTILE}")
    asked = board.store.ask(BUILDER, task, f"@{REVIEWER}", f"Question {HOSTILE}")
    board.store.answer(REVIEWER, asked.data["question_id"], f"Answer {HOSTILE}")
    cause = board.store.post(BUILDER, task, "@coordinator decide")
    ask = board.store.decision_ask(COORDINATOR, task, f"Decide {HOSTILE}", f"Rec {HOSTILE}",
                                   [f"Option {HOSTILE}", "Other"], cause=cause.id, claim_id=claim.id)
    board.store.decision_answer(COORDINATOR, ask.data["decision_id"], f"Owner {HOSTILE}")
    review(board, task, claim, result="findings", text=f"- P1 Finding {HOSTILE}")
    for html in (overview(board.store), task_page(board.store, task)):
        assert SCRIPT not in html and ATTRIBUTE not in html and "<img" not in html
        assert not Tags(html).named("img")
    page = task_page(board.store, task)
    for value in ("Brief", "Post", "Question", "Answer", "Decide", "Rec", "Option", "Owner", "P1 Finding"):
        assert f"{value} &lt;script&gt;window.injected = true&lt;/script&gt; &quot;&gt;&lt;img onerror=alert(1)&gt;" in page, value
    assert "Title &lt;script&gt;" in element(overview(board.store), "tasks")


@pytest.mark.parametrize("which", ["overview", "task", "full"])
def test_pages_are_strictly_read_only(board, which):
    task, claim = board.start()
    board.question(task, claim)
    html = {
        "overview": lambda: overview(board.store),
        "task": lambda: task_page(board.store, task),
        "full": lambda: web.thread(board.store, task, web.TaskLists(board.store), full=True),
    }[which]()
    tags = Tags(html)
    for tag in ("form", "input", "textarea", "select"):
        assert not tags.named(tag), tag
    assert all(attrs.get("type") == "button" for attrs in tags.named("button"))
    assert "contenteditable" not in html and "method=" not in html.lower()
    hrefs = [attrs.get("href") or "" for attrs in tags.named("a")]
    assert not [href for href in hrefs if re.search(r"/(post|answer|claim|review|decisions|join|login)\b", href)]


# --- theme, focus and keys ----------------------------------------------------------------------


def test_theme_follows_the_system_live_and_has_a_manual_toggle(board):
    style = web._STYLE
    assert '@media (prefers-color-scheme: dark) { :root:not([data-theme="light"])' in style
    assert ':root[data-theme="dark"]' in style and "color-scheme: dark" in style
    html = overview(board.store)
    button = [attrs for attrs in Tags(html).named("button") if attrs.get("id") == "theme-btn"]
    assert button and button[0].get("aria-label", "").startswith("Theme")
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    assert '"ab-theme"' in script and 'setAttribute("data-theme"' in script


def test_keyboard_focus_is_always_visible():
    style = web._STYLE
    assert re.search(r":focus-visible\s*\{[^}]*outline: 2px solid var\(--accent\)", style)
    assert "outline: none" not in style and "outline: 0" not in style


def test_one_accent_colour_for_interaction(board):
    style = web._STYLE
    light = style.split(":root {", 1)[1].split("}", 1)[0]
    assert len(re.findall(r"--accent:", light)) == 1


# --- review C1 round 1: P2 fixes ------------------------------------------------------------------


def test_pending_counts_at_the_page_cap_read_as_lower_bounds(board):
    tasks = [board.create(f"Busy {n}") for n in range(3)]
    for task in tasks:
        for n in range(17):
            board.store.ask(BUILDER, task, f"@{REVIEWER}", f"Question {task} {n}")
    html = overview(board.store)
    channels = element(element(html, "board-navigation"), "channels")
    assert '<span class="count" title="50 or more open questions or decisions">50+</span>' in channels
    assert "50+ questions open" in channels
    rows = element(html, "tasks")
    assert re.search(r'title="\d+ or more open questions">.*?\d+\+</span>', rows)


def test_collapsed_verdict_summary_is_one_row(board):
    task, claim = board.start()
    verdict = review(board, task, claim, result="findings", text="- P1 a.py:1 broken")
    fold = element(element(task_page(board.store, task), "thread"), f"fold-{verdict.id}")
    summary = fold.split("<summary", 1)[1].split("</summary>", 1)[0]
    assert summary.index('class="meta"') < summary.index('class="v-ex"') < summary.index("tog")
    rule = re.search(r"details\.verdict > summary, details\.brief > summary \{([^}]*)\}", web._STYLE).group(1)
    assert "display: flex" in rule and "display: grid" not in rule


def test_page_lists_channels_once_per_request(board, monkeypatch):
    """The feed reuses the request's channel snapshot instead of listing channels again."""
    task = board.create()
    calls = []
    original = Store.list_channels

    def track(store, actor, **kwargs):
        calls.append(actor)
        return original(store, actor, **kwargs)

    monkeypatch.setattr(Store, "list_channels", track)
    lists = web.TaskLists(board.store, now=board.clock.now)
    overview(board.store, lists)
    task_page(board.store, task, lists)
    assert len(calls) == 2


def test_channel_click_shows_the_tasks_and_closes_the_overlay():
    script = web._REFRESH
    handler = script.split("function onChannelChange", 1)[1].split("\n    }\n", 1)[0]
    assert "setSide(false)" in handler and 'setTab("tasks")' in handler
    assert 'addEventListener("hashchange", onChannelChange)' in script
    assert 'getElementById("ch-count")' in script


def test_refresh_restores_focus_on_a_disclosure_summary():
    script = web._REFRESH
    assert 'closest("details[id]")' in script and 'summary' in script.split("function refocus", 1)[1]


def test_only_overview_channel_hashes_switch_the_phone_tab():
    """Review C1 round 2: a local #e-N link on a task page must keep the task pane on screen."""
    script = web._REFRESH
    handler = script.split("function onChannelChange", 1)[1].split("\n    }\n", 1)[0]
    guard = handler.index('if (body.dataset.view !== "overview" || selectedChannel() === null) return;')
    assert guard < handler.index("setSide(false)") and guard < handler.index('setTab("tasks")')


def test_verdict_keeps_full_commit_in_compact_and_expanded_summary(board):
    task, claim = board.start()
    sha = "c086eba0190c2d1ab7e8ec83d05be98cef91e26c"
    verdict = review(board, task, claim, result="findings", text="- P1 a.py:1 broken", commit=sha)
    fold = element(element(task_page(board.store, task), "thread"), f"fold-{verdict.id}")
    assert f'<span class="meta" title="{sha}">{sha}</span>' in fold
    compact = re.search(r"\.v-top \.meta \{([^}]*)\}", web._STYLE).group(1)
    assert "max-width:" in compact and "text-overflow: ellipsis" in compact
    expanded = re.search(r"details\.verdict\[open\] \.meta \{([^}]*)\}", web._STYLE).group(1)
    assert "overflow-wrap: anywhere" in expanded and "white-space: normal" in expanded
