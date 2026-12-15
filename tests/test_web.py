from base64 import b64encode
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
from http.client import HTTPConnection
import re
from urllib.parse import urlencode, urlsplit

import pytest

from agent_board.server import BoardService
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OWNER, REVIEWER
import helpers_server
from helpers_server import CHANNEL, http_board  # noqa: F401


class PageTags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)

    def attributes(self, tag):
        return [attrs for name, attrs in self.tags if name == tag]

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def request(board, path, *, headers=None, form=None):
    send_headers = dict(headers or {})
    body = None
    if form is not None:
        send_headers["Content-Type"] = "application/x-www-form-urlencoded"
        body = urlencode(form).encode("ascii")
    address = urlsplit(board.origin)
    with closing(HTTPConnection(address.hostname, address.port, timeout=5)) as connection:
        connection.request("GET" if form is None else "POST", path, body, send_headers)
        response = connection.getresponse()
        return response.status, response.headers, response.read().decode("utf-8")


def legacy_request(board, path, *, headers=None, form=None):
    if form is None and (path == "/" or path.startswith(("/?", "/tasks/", "/rooms/"))):
        path = "/legacy" if path == "/" else "/legacy" + path
    return request(board, path, headers=headers, form=form)


@pytest.fixture
def docs_board(request, monkeypatch):
    def bootstrap_owner_without_memberships(store, *, channels=()):
        return bootstrap_owner(store)

    bootstrap_owner = Store.bootstrap_owner
    monkeypatch.setattr(Store, "bootstrap_owner", bootstrap_owner_without_memberships)
    monkeypatch.setattr(helpers_server, "CHANNEL", "docs")
    return request.getfixturevalue("http_board")


def test_login_lands_on_owner_inbox(http_board):
    login = http_board.login()
    assert (login.status, login.headers["Location"]) == (303, "/")
    cookie = login.headers["Set-Cookie"].split(";", 1)[0]
    status, headers, html = legacy_request(http_board, login.headers["Location"], headers={"Cookie": cookie})
    assert status == 200
    assert headers["Content-Type"] == "text/html; charset=utf-8"
    assert "<h1>Overview</h1>" in html


def test_empty_inbox_explains_what_will_appear(http_board):
    _, _, html = legacy_request(http_board, "/", headers=http_board.owner_headers())
    assert "Open decisions will appear here." in html


def test_inbox_lists_decisions_after_owner_delivery_page_fills(http_board):
    task, claim = http_board.start()
    path = f"/tasks/{task}"
    owner = http_board.owner_headers()
    for i in range(50):
        http_board.ok("POST", path + "/post", as_agent=BUILDER, body={"text": f"Update {i} @owner"})
    ask = http_board.question(task, claim)
    assert ask not in http_board.owner_store("inbox")

    _, _, html = legacy_request(http_board, "/", headers=owner)
    assert "per tool or overall?" in html and "<form" not in html
    assert "Open decisions will appear here." not in html


def test_answered_only_inbox_does_not_show_the_empty_state(http_board):
    task, claim = http_board.start()
    decision = http_board.question(task, claim)["data"]["decision_id"]
    owner = http_board.owner_headers()
    http_board.relay(decision, "overall")
    _, _, html = legacy_request(http_board, "/", headers=owner)
    assert "Answered" in html and "per tool or overall?" in html
    assert "Open decisions will appear here." not in html


def test_inbox_reads_open_and_answered_decisions_without_handoffs(http_board, monkeypatch):
    task, claim = http_board.start()
    http_board.question(task, claim)
    handoffs = []
    statuses = []
    original_handoff, original_decisions = Store.handoff, Store.owner_decisions

    def track_handoff(store, actor, task_id, **kwargs):
        handoffs.append(task_id)
        return original_handoff(store, actor, task_id, **kwargs)

    def track_decisions(store, actor, *, answered=False, **kwargs):
        statuses.append(answered)
        return original_decisions(store, actor, answered=answered, **kwargs)

    monkeypatch.setattr(Store, "handoff", track_handoff)
    monkeypatch.setattr(Store, "owner_decisions", track_decisions)
    owner = http_board.owner_headers()
    for _ in range(2):
        assert legacy_request(http_board, "/", headers=owner)[0] == 200
    assert handoffs == []
    assert statuses == [False, True, False, True]


def test_docs_only_inbox_links_to_task_by_title(docs_board):
    task, claim = docs_board.start()
    decision = docs_board.question(task, claim)["data"]["decision_id"]
    owner = docs_board.owner_headers()
    task_link = f'<a href="/legacy/tasks/{task}">Clear old tool results</a>'
    _, _, html = legacy_request(docs_board, "/", headers=owner)
    assert task_link in html
    docs_board.relay(decision, "overall")
    _, _, html = legacy_request(docs_board, "/", headers=owner)
    assert task_link in html


def _sidebar(html):
    return html.split('id="board-navigation"', 1)[1].split("</nav>", 1)[0]


def _task_list(html):
    return html.split('id="tasks"', 1)[1].split("</section>", 1)[0]


def _channel_names(sidebar):
    channels = sidebar.split('id="channels"', 1)[1]
    return re.findall(r'<span class="nm">(.*?)</span>', channels.split('id="agents"', 1)[0])


def test_docs_only_sidebar_lists_inbox_and_task(docs_board):
    task = docs_board.create()["task_id"]
    owner = docs_board.owner_headers()
    for path in ("/", f"/tasks/{task}"):
        _, _, html = legacy_request(docs_board, path, headers=owner)
        sidebar = _sidebar(html)
        assert _channel_names(sidebar) == ["docs"]
        assert sidebar.index(">Overview</a>") < sidebar.index('<span class="nm">docs</span>')
        tasks = _task_list(html)
        assert f'href="/legacy/tasks/{task}"' in tasks and "Clear old tool results" in tasks


def test_inbox_decisions_newest_first_and_answer_unblocks_task(http_board):
    older_task, older_claim = http_board.start()
    http_board.question(older_task, older_claim)
    task, claim = http_board.start()
    ask = http_board.question(task, claim)
    decision = ask["data"]["decision_id"]
    route = f"/decisions/{decision}/answer"
    owner = http_board.owner_headers()

    status, _, html = legacy_request(http_board, "/", headers=owner)
    assert status == 200
    assert html.index(f'Blocks <a href="/legacy/tasks/{task}"') < html.index(f'Blocks <a href="/legacy/tasks/{older_task}"')
    assert "per tool or overall?" in html
    assert "Recommendation" in html and "overall" in html
    assert BUILDER in html and f'href="/legacy/tasks/{task}"' in html
    tags = PageTags(html)
    assert tags.attributes("form") == []
    assert '<span class="opt">per tool</span><span class="opt">overall</span>' in html
    for _ in range(2):
        assert legacy_request(http_board, route, headers=owner, form={"answer": "overall"})[0] == 403
        http_board.relay(decision, "overall")
    _, _, html = legacy_request(http_board, "/", headers=owner)
    assert "Answered" in html and "per tool or overall?" in html and route not in html
    assert f'Blocks <a href="/legacy/tasks/{older_task}"' in html
    handoff = http_board.ok("GET", f"/tasks/{task}/handoff", as_agent=BUILDER)
    assert handoff["state"] == "building"
    events = http_board.ok("GET", f"/tasks/{task}/thread", as_agent=BUILDER)["events"]
    answers = [event for event in events if event["type"] == "decision.answer"]
    assert [(event["author"], event["cause"], event["data"]["answer"]) for event in answers] == [
        (COORDINATOR, ask["id"], "overall"),
    ]
    _, _, thread = legacy_request(http_board, f"/tasks/{task}", headers=owner)
    assert thread.count(f'id="{answers[0]["id"]}"') == 1
    assert ask not in http_board.owner_store("inbox")
    assert answers[0] in http_board.ok("GET", "/wait?timeout=0", as_agent=BUILDER)["entries"]


def test_sample_thread_handoff_at_e_1008(http_board):
    task, claim = http_board.start()
    commit = http_board.make_commit("Initial change")
    path = f"/tasks/{task}"
    http_board.ok("POST", path + "/post", as_agent=BUILDER, body={"text": "Red test written, fails as expected."})
    ask = http_board.question(task, claim)
    owner = http_board.owner_headers()
    answer = http_board.relay(ask["data"]["decision_id"], "overall")
    review = http_board.ok("POST", path + "/review/request", as_agent=BUILDER,
                          body={"claim_id": claim, "commit": commit, "cause": answer["id"]})
    finding = "P1 clear.py:88 cancel mid-clear leaves half a note"
    verdict = http_board.ok("POST", path + "/review/verdict", as_agent=REVIEWER,
                            body={"commit": commit, "cause": review["id"], "result": "findings", "text": finding})
    assert verdict["id"] == "e-8"

    status, _, html = legacy_request(http_board, path, headers=owner)
    assert status == 200
    handoff = html.split('id="handoff"', 1)[1].split('id="thread"', 1)[0]
    assert "Clear old tool results" in html and ">Fixing<" in html
    for field in ("Next to act", BUILDER, commit, "ctx-t2", "Open findings", finding,
                  "Decisions", "1 answered", "Owns files", "context/clear.py", "tests/unit/context/test_clear.py"):
        assert field in handoff
    assert REVIEWER in html and "review needed" not in html
    ids = [attrs.get("id") for attrs in PageTags(html).attributes("article")]
    assert ids == [f"e-{n}" for n in range(1, 9)]


@pytest.mark.parametrize("http_board", [("#other",)], indirect=True)
def test_thread_sidebar_lists_channel_before_tasks_with_short_titles(http_board):
    task = http_board.create()["task_id"]
    long_title = "A" * 100
    second_task = http_board.ok("POST", "/tasks", as_agent=COORDINATOR, body=dict(
        http_board.task_body(), brief=long_title + "\nA different second line",
    ))["task_id"]
    http_board.take_coordinator("#other")
    other_task = http_board.ok("POST", "/tasks", as_agent=COORDINATOR, body=dict(
        http_board.task_body(), channel="#other", brief="Outside this channel",
    ))["task_id"]
    owner = http_board.owner_headers()
    for path in ("/", f"/tasks/{task}"):
        _, _, html = legacy_request(http_board, path, headers=owner)
        sidebar = _sidebar(html)
        assert ">Overview</a>" in sidebar and sidebar.index(">Overview</a>") < sidebar.index(CHANNEL)
        assert _channel_names(sidebar) == [CHANNEL, "#other"]
        tasks = _task_list(html)
        assert f'href="/legacy/tasks/{task}"' in tasks and "Clear old tool results" in tasks
        assert f'href="/legacy/tasks/{second_task}"' in tasks
        assert "A" * 79 + "…" in tasks and long_title not in html
        # The overview lists every channel; a task page lists its own channel.
        assert (f'href="/legacy/tasks/{other_task}"' in tasks) == (path == "/")


@pytest.mark.parametrize("http_board", [("docs",)], indirect=True)
def test_inbox_titles_include_decisions_from_both_channels(http_board):
    first_task, first_claim = http_board.start()
    http_board.question(first_task, first_claim)
    http_board.take_coordinator("docs")
    other_task = http_board.ok("POST", "/tasks", as_agent=COORDINATOR, body=dict(
        http_board.task_body(), channel="docs", brief="Publish the guide",
    ))["task_id"]
    other_claim = http_board.ok("POST", "/claim", as_agent=BUILDER, body=http_board.claim_body(other_task))
    http_board.question(other_task, other_claim["id"])

    _, _, html = legacy_request(http_board, "/", headers=http_board.owner_headers())
    assert f'<a href="/legacy/tasks/{other_task}">Publish the guide</a>' in html
    assert f'<a href="/legacy/tasks/{first_task}">Clear old tool results</a>' in html


@pytest.mark.parametrize("http_board", [("docs",)], indirect=True)
def test_sidebar_task_summaries_refresh_at_most_every_fifteen_seconds(http_board, monkeypatch):
    task = http_board.create()["task_id"]
    http_board.take_coordinator("docs")
    http_board.ok("POST", "/tasks", as_agent=COORDINATOR, body=dict(
        http_board.task_body(), channel="docs", brief="Publish the guide",
    ))
    calls = []
    original = Store.sidebar_tasks

    def track_list_tasks(store, channels):
        calls.append(tuple(channels))
        return original(store, channels)

    monkeypatch.setattr(Store, "sidebar_tasks", track_list_tasks)
    owner = http_board.owner_headers()
    assert legacy_request(http_board, "/", headers=owner)[0] == 200
    assert calls == [(CHANNEL, "docs")]
    new_task = http_board.create()["task_id"]
    http_board.clock.advance(14)
    for path in ("/", f"/tasks/{task}"):
        _, _, html = legacy_request(http_board, path, headers=owner)
        assert f'href="/legacy/tasks/{new_task}"' not in html
    assert calls == [(CHANNEL, "docs")]
    http_board.clock.advance(1)
    _, _, html = legacy_request(http_board, f"/tasks/{task}", headers=owner)
    assert f'href="/legacy/tasks/{new_task}"' in html
    assert calls == [(CHANNEL, "docs"), (CHANNEL, "docs")]


def test_pilot_agents_have_distinct_avatar_initials(http_board):
    task, claim = http_board.start()
    http_board.question(task, claim)
    owner = http_board.owner_headers()
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=REVIEWER, body={"text": "Reviewer note"})
    _, _, html = legacy_request(http_board, f"/tasks/{task}", headers=owner)
    initials = dict(re.findall(
        r'<i class="av lg ac ac-\d+" aria-hidden="true">([^<]+)</i><div><div class="mh"><span class="nm ac ac-\d+">([^<]+)</span>',
        html,
    ))
    assert {initials.get("CL"), initials.get("CB"), initials.get("CR")} == {COORDINATOR, BUILDER, REVIEWER}


def test_refresh_shows_review_needed_when_a_new_request_supersedes_a_verdict(http_board):
    task, claim = http_board.start()
    commit = http_board.make_commit("Initial change")
    fixed_commit = http_board.make_commit("Fix the finding", parent=commit)
    path = f"/tasks/{task}"
    owner = http_board.owner_headers()
    review = http_board.ok("POST", path + "/review/request", as_agent=BUILDER,
                          body={"claim_id": claim, "commit": commit})
    verdict = http_board.ok("POST", path + "/review/verdict", as_agent=REVIEWER, body={
        "commit": commit, "cause": review["id"], "result": "findings", "text": "Previous finding",
    })
    http_board.ok("POST", path + "/review/request", as_agent=BUILDER, body={
        "claim_id": claim, "commit": fixed_commit, "cause": verdict["id"],
    })
    status, _, html = legacy_request(http_board, path, headers=owner)
    assert status == 200
    handoff = html.split('id="handoff"', 1)[1].split('id="thread"', 1)[0]
    assert "review needed" in html and ">In review<" in html and fixed_commit in handoff
    assert "Previous finding" not in handoff
    assert 'fetch(window.location.href' in html and "3000" in html


def test_thread_latest_twenty_and_bounded_full_thread(http_board):
    task = http_board.create()["task_id"]
    path = f"/tasks/{task}"
    for i in range(52):
        http_board.ok("POST", path + "/post", as_agent=BUILDER, body={"text": f"Update {i}"})
    owner = http_board.owner_headers()
    _, _, recent = legacy_request(http_board, path, headers=owner)
    tags = PageTags(recent)
    assert [attrs.get("id") for attrs in tags.attributes("article")] == [f"e-{n}" for n in range(34, 54)]
    full_path = next(attrs["href"] for attrs in tags.attributes("a") if "full=1" in attrs.get("href", ""))
    _, _, full = legacy_request(http_board, full_path, headers=owner)
    tags = PageTags(full)
    assert [attrs.get("id") for attrs in tags.attributes("article")] == [f"e-{n}" for n in range(4, 54)]
    older_path = next(attrs["href"] for attrs in tags.attributes("a") if "before=" in attrs.get("href", ""))
    _, _, older = legacy_request(http_board, older_path, headers=owner)
    assert [attrs.get("id") for attrs in PageTags(older).attributes("article")] == ["e-1", "e-2", "e-3"]


def test_thread_refuses_owner_reply(http_board):
    task = http_board.create()["task_id"]
    path = f"/tasks/{task}"
    owner = http_board.owner_headers()
    _, _, html = legacy_request(http_board, path, headers=owner)
    assert PageTags(html).attributes("form") == []
    assert legacy_request(http_board, path + "/post", headers=owner, form={"text": "Owner reply"})[0] == 403
    events = http_board.ok("GET", path + "/thread", as_agent=BUILDER)["events"]
    assert len(events) == 1 and events[0]["type"] == "task.create"
    _, _, html = legacy_request(http_board, path, headers=owner)
    assert "Owner reply" not in html


def test_owner_pages_have_no_write_forms_or_submit_handler(http_board):
    task, claim = http_board.start()
    http_board.question(task, claim)
    owner = http_board.owner_headers()
    for path in (f"/tasks/{task}", "/"):
        _, headers, html = legacy_request(http_board, path, headers=owner)
        assert headers["Referrer-Policy"] == "no-referrer"
        assert not PageTags(html).attributes("form")
        assert "data-owner-write" not in html


_WEB_TEST_SCRIPT = "<script>window.injected = true</script>"
_WEB_TEST_ATTRIBUTE = '\"><img onerror=alert(1)>'
_WEB_TEST_PAYLOAD = f"{_WEB_TEST_SCRIPT} {_WEB_TEST_ATTRIBUTE}"
_WEB_TEST_CHANNEL = f"Channel {_WEB_TEST_PAYLOAD}"


@pytest.mark.parametrize("http_board", [(_WEB_TEST_CHANNEL,)], indirect=True)
def test_inbox_and_thread_escape_posts_briefs_options_and_agent_names(http_board, monkeypatch):
    script = _WEB_TEST_SCRIPT
    attribute = _WEB_TEST_ATTRIBUTE
    payload = _WEB_TEST_PAYLOAD
    owned_file = f"file {payload}"
    brief = f"Brief {payload}"
    option = f"Option {payload}"
    post_text = f"Post {payload}"
    open_question = f"Question {payload}"
    recommendation = f"Recommendation {payload}"
    agent_name = f"Agent {payload}"
    ask_author = f"Asker {payload}"
    channel = _WEB_TEST_CHANNEL
    http_board.take_coordinator(channel)
    worktree = f"/tmp/Worktree {payload}"
    finding = f"P1 Finding {payload}"
    task = http_board.ok("POST", "/tasks", as_agent=COORDINATOR, body=dict(
        http_board.task_body(), channel=channel, brief=brief, owned_files=[owned_file],
    ))["task_id"]
    path = f"/tasks/{task}"
    claim = http_board.ok("POST", "/claim", as_agent=BUILDER, body=http_board.claim_body(task))
    post = http_board.ok("POST", path + "/post", as_agent=BUILDER, body={"text": post_text})
    ask = http_board.ok("POST", path + "/decision/ask", as_agent=COORDINATOR, body={
        "question": open_question, "recommendation": recommendation, "options": [option, "Other"],
        "cause": post["id"], "claim_id": claim["id"],
    })
    owner = http_board.owner_headers()

    # Agent registration rejects these names. Exercise the rendering boundary directly.
    get_handoff, read_thread = Store.handoff, Store.read_thread
    get_decisions, list_tasks = Store.owner_decisions, Store.sidebar_tasks

    def unsafe_handoff(store, *args, **kwargs):
        return replace(get_handoff(store, *args, **kwargs), builder=agent_name, worktree=worktree)

    def unsafe_thread(store, *args, **kwargs):
        return [replace(event, author=agent_name) if event.id == post["id"] else event
                for event in read_thread(store, *args, **kwargs)]

    def unsafe_decisions(store, *args, **kwargs):
        return [replace(event, author=ask_author) if event.id == ask["id"] else event
                for event in get_decisions(store, *args, **kwargs)]

    def unsafe_task_list(store, *args, **kwargs):
        return {
            channel: [replace(summary, builder=agent_name) if summary.id == task else summary for summary in summaries]
            for channel, summaries in list_tasks(store, *args, **kwargs).items()
        }

    monkeypatch.setattr(Store, "handoff", unsafe_handoff)
    monkeypatch.setattr(Store, "read_thread", unsafe_thread)
    monkeypatch.setattr(Store, "owner_decisions", unsafe_decisions)
    monkeypatch.setattr(Store, "sidebar_tasks", unsafe_task_list)
    _, _, inbox = legacy_request(http_board, "/", headers=owner)
    _, _, thread = legacy_request(http_board, path, headers=owner)
    assert f'<span class="nm">{escape(channel)}</span>' in _sidebar(inbox)
    for html, values in ((inbox, (agent_name, option, open_question, recommendation, ask_author)),
                         (thread, (agent_name, post_text, brief, owned_file, channel))):
        assert script not in html and attribute not in html
        assert not PageTags(html).attributes("img")
        for value in values:
            assert escape(value) in html
    assert f'title="{escape(worktree)}"' in thread

    status, _, _ = legacy_request(http_board, f'/decisions/{ask["data"]["decision_id"]}/answer',
                           headers=owner, form={"answer": option})
    assert status == 403
    http_board.relay(ask["data"]["decision_id"], option)
    commit = http_board.make_commit("Change in the other channel")
    review = http_board.ok("POST", path + "/review/request", as_agent=BUILDER, body={
        "claim_id": claim["id"], "commit": commit,
    })
    http_board.ok("POST", path + "/review/verdict", as_agent=REVIEWER, body={
        "commit": commit, "cause": review["id"], "result": "findings", "text": finding,
    })
    _, _, thread = legacy_request(http_board, path, headers=owner)
    assert escape(option) in thread and script not in thread and attribute not in thread
    assert escape(finding) in thread.split('id="thread"', 1)[1]


def test_owner_pages_send_security_headers(http_board):
    task = http_board.create()["task_id"]
    owner = http_board.owner_headers()
    _, _, inbox = legacy_request(http_board, "/", headers=owner)
    script = inbox.split("<script>", 1)[1].split("</script>", 1)[0]
    digest = b64encode(sha256(script.encode("utf-8")).digest()).decode("ascii")
    for path in ("/", f"/tasks/{task}", f"/tasks/{task}?full=1", "/login-required"):
        _, headers, html = legacy_request(http_board, path, headers=owner)
        csp = {directive.strip() for directive in headers.get("Content-Security-Policy", "").split(";")}
        assert csp >= {
            "default-src 'none'", "style-src 'unsafe-inline'",
            "connect-src 'self'", "form-action 'self'", "frame-ancestors 'none'",
        }
        assert {directive for directive in csp if directive.startswith("script-src ")} == {
            f"script-src 'sha256-{digest}'",
        }
        assert (re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
                == ([] if path == "/login-required" else [script]))
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert headers["Cache-Control"] == "no-store"


def test_live_owner_page_reads_do_not_notify_waiters(http_board, monkeypatch):
    task = http_board.create()["task_id"]
    owner = http_board.owner_headers()
    calls = []

    def track_notification(server):
        calls.append(True)

    monkeypatch.setattr(BoardService, "notify_waiters", track_notification)
    for path in ("/", f"/tasks/{task}", f"/tasks/{task}?full=1"):
        assert legacy_request(http_board, path, headers=owner)[0] == 200
    assert calls == []
    assert legacy_request(http_board, f"/tasks/{task}/post", headers=owner, form={"text": "Reply"})[0] == 403
    assert calls == []


def test_refresh_has_a_notice_for_expired_owner_session(http_board):
    owner = http_board.owner_headers()
    _, _, html = legacy_request(http_board, "/", headers=owner)
    assert "Session ended. Run board open in your terminal." in html
    status, headers, _ = legacy_request(http_board, "/", headers={"Cookie": owner["Cookie"] + "expired"})
    assert (status, headers["Location"]) == (303, "/login-required")


@pytest.mark.parametrize(("task_id", "status", "heading"), [
    ("T999", 404, "Task not found"),
    ("T0", 400, "Invalid task request"),
])
def test_bad_task_id_has_an_authenticated_html_error_page(http_board, task_id, status, heading):
    owner = http_board.owner_headers()
    path = f"/tasks/{task_id}"
    assert legacy_request(http_board, path)[0] == 303
    result, headers, html = legacy_request(http_board, path, headers=owner)
    assert result == status
    assert headers["Content-Type"] == "text/html; charset=utf-8"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert f"<h1>{heading}</h1>" in html and 'href="/legacy"' in html


def test_owner_pages_redirect_without_owner_cookie_including_for_bearer(http_board):
    task = http_board.create()["task_id"]
    for path in ("/", f"/tasks/{task}", f"/tasks/{task}?full=1"):
        for headers in ({}, {"Authorization": "Bearer " + http_board.tokens[OWNER]}):
            status, response_headers, _ = legacy_request(http_board, path, headers=headers)
            assert status == 303
            help_status, _, html = legacy_request(http_board, response_headers["Location"])
            assert help_status == 200
            assert "Run <code>board open</code> in your terminal." in html
            assert "Clear old tool results" not in html


def test_owner_form_posts_are_refused_for_every_origin(http_board):
    task, claim = http_board.start()
    ask = http_board.question(task, claim)
    routes = [(f'/decisions/{ask["data"]["decision_id"]}/answer', {"answer": "overall"}),
              (f"/tasks/{task}/post", {"text": "Owner reply"})]
    owner = http_board.owner_headers()
    for route, form in routes:
        assert legacy_request(http_board, route, headers=dict(owner, Origin="https://other.example"), form=form)[0] == 403
        assert legacy_request(http_board, route, headers=dict(owner, Origin="null"), form=form)[0] == 403
        assert legacy_request(http_board, route, headers={"Cookie": owner["Cookie"]}, form=form)[0] == 403
        assert legacy_request(http_board, route, headers={"Origin": http_board.origin}, form=form)[0] == 403
    events = http_board.ok("GET", f"/tasks/{task}/thread", as_agent=BUILDER)["events"]
    assert all(event["author"] != OWNER for event in events)
    for route, form in routes:
        assert legacy_request(http_board, route, headers=owner, form=form)[0] == 403


def test_browser_reads_show_expiry_without_writing_events(http_board):
    import sqlite3

    task, _ = http_board.start()
    http_board.clock.advance(601)
    owner = http_board.owner_headers()
    with closing(sqlite3.connect(http_board.database)) as db:
        before = db.execute("SELECT count(*) FROM events").fetchone()
        assert legacy_request(http_board, "/", headers=owner)[0] == 200
        status, _, html = legacy_request(http_board, f"/tasks/{task}", headers=owner)
        assert status == 200 and ">Stale<" in html
        assert db.execute("SELECT count(*) FROM events").fetchone() == before
        assert db.execute("SELECT state FROM tasks").fetchone() == ("building",)


@pytest.mark.parametrize(("basis", "commit", "label"), [
    ("merge_verified", "abcdef1234567890", "merge checked in git · merged at abcdef1"),
    ("lead_recorded", "abcdef1234567890", "recorded by lead · merged at abcdef1"),
    ("owner_signoff", "abcdef1234567890", f"owner sign-off, recorded by {COORDINATOR} · merged at abcdef1"),
    ("closed_unmerged", None, "Closed without merge"),
])
def test_done_header_names_close_basis(board, basis, commit, label):
    from agent_board.web import _now_line

    task = board.create()
    card = replace(board.store.handoff(OWNER, task), state="done", merged_commit=commit, close_basis=basis,
                   signoff_recorded_by=COORDINATOR if basis == "owner_signoff" else None)
    assert _now_line(card) == (None, f"Done · {label}")
