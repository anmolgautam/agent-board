"""The same facts in every answer of the page: the side list, the projects and the agents."""

from itertools import product
from time import monotonic, sleep

import pytest

from agent_board import health_read, store_docs
from agent_board.presence import WaitTicket
from agent_board.store_threads import AllBoards, Boards
from agent_board.store_wake_limit import LimitHold
from agent_board.web_api import boards, needs_you, task_catalog
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER
from helpers_server import http_board  # noqa: F401
from test_health import BOARD, CONNECTED, DAY, HOUR, MINUTE, _assignments, _second_project, desk  # noqa: F401
from test_web_needs_you import _task
from waits import MUST_HAPPEN


@pytest.fixture
def page(desk):  # noqa: F811
    return _Page(desk)


class _Page:
    """One open page: it asks for the side list, the projects and the agents."""

    def __init__(self, desk):  # noqa: F811
        self.desk, self.db = desk, desk.store._db

    def _live(self):
        return {"now": self.desk.clock.now(), "activity": self.desk.activity(), "wake": CONNECTED}

    def lane(self, board=BOARD, scope=None):
        live = self._live()
        return task_catalog.read_lane(self.db, scope or AllBoards(), board, live.pop("now"), 0, 1, **live)

    def projects(self, scope=None):
        rows = boards.read_boards(self.db, scope or AllBoards(), before=None, limit=50, **self._live())
        return {item.id: (item.needs_you.count, item.needs_you.capped) for _, item in rows}

    def agents(self, board=BOARD, scope=None):
        rows = boards.read_presence(self.db, scope or AllBoards(), board=board, before=None, limit=50, **self._live())
        return {row.name: row for row in rows}


def test_an_unreachable_agent_is_shown_with_its_work_and_the_next_step(page, desk):  # noqa: F811
    task = desk.board.create("## Brief: **Clear** old results\nMore words")
    desk.later(DAY)
    found = page.lane().needs_you.unreachable
    assert found.count == 1
    assert found.items[0].model_dump(mode="json") == {
        "agent": BUILDER, "app": "Codex", "board": BOARD, "state": "not_reachable", "work": "assignment",
        "subject": {"kind": "task", "id": task, "title": "**Clear** old results"},
        "since": "1970-01-01T00:01:40Z", "picked_up_at": None, "last_seen_at": found.items[0].model_dump(mode="json")["last_seen_at"],
        "helper_of": None, "more": 0, "fix": {
            "say": "Open its Codex chat and paste:", "text": "Check the board.", "kind": "paste",
            "then": f"If that chat is still in Codex, open it again. If it is gone, tell {COORDINATOR}: Give {task} to another agent.",
        },
    }


def test_a_document_and_a_room_are_named_by_their_own_title(page, desk):  # noqa: F811
    doc = store_docs.create(desk.store, BUILDER, BOARD, "# The plan " + "x" * 90, "Body", "First").data["doc_id"]
    store_docs.request_review(desk.store, BUILDER, doc, 1, REVIEWER)
    room = desk.store._db.execute("SELECT id FROM threads WHERE channel=? AND kind='room'", (BOARD,)).fetchone()[0]
    desk.store.ask(BUILDER, f"R{room}", OBSERVER, "Which folder?")
    desk.later(HOUR)
    shown = {item.agent: (item.subject.kind, item.subject.id, item.subject.title) for item in page.lane().needs_you.unreachable.items}
    assert shown == {REVIEWER: ("doc", doc, "# The plan " + "x" * 90), OBSERVER: ("room", f"R{room}", "leads")}


def test_a_wake_that_is_over_is_shown_with_its_end(page, desk):  # noqa: F811
    desk.wake(BUILDER, ends=desk.clock.now(), channel=BOARD)
    needs = page.lane().needs_you
    (wake,) = needs.wakes.items
    assert (wake.agent, wake.app, wake.board, wake.ends_at.timestamp(), wake.over) == (BUILDER, "Codex", BOARD, 100, True)
    assert (needs.count, needs.problems.count, needs.wakes.count, needs.wakes.over) == (1, 1, 1, 1)
    assert wake.fix.text == "Turn wake on again."


def _numbers(page):
    lane = page.lane().needs_you
    listed = lane.decisions.count + lane.merges.count + lane.wake_requests.count + lane.unreachable.count + lane.wakes.count
    group = next(group.count for group in page.lane().groups if group.key == "needs_you")
    rows = page.agents().values()
    assert lane.unreachable.count == sum(row.needs_you is True for row in rows)
    return {(lane.count, lane.capped), (listed, lane.capped), (group, lane.capped), page.projects()[BOARD]}


def test_every_place_shows_the_same_number(page, desk):  # noqa: F811
    for state, decision in product(
        ("ready", "backlog", "building", "blocked_owner", "in_review", "fixing", "stale", "passed_review", "done", "cancelled"),
        (None, "Which one?"),
    ):
        _task(desk.board, state, decision=decision)
    assert len(_numbers(page)) == 1
    desk.board.create()
    desk.wake(OBSERVER, "claude_channel", "pending", generation=0)
    desk.wake(REPLACEMENT, ends=desk.clock.now(), channel=BOARD)
    desk.later(HOUR)
    ((count, capped),) = _numbers(page)
    decisions = 7  # Every open state with a question, and not the backlog, done and cancelled.
    assert (count, capped) == (decisions + 1 + 1 + 1 + 1, False)
    desk.started_at = desk.clock.now()
    ((count, capped),) = _numbers(page)
    assert (count, capped) == (decisions + 1 + 1 + 1, True)


def test_all_projects_together_show_the_sum(page, desk):  # noqa: F811
    _second_project(desk)
    _assignments(desk, "#second", BUILDER, 1)
    desk.board.create()
    desk.later(HOUR)
    assert page.projects() == {BOARD: (1, False), "#second": (1, False)}
    assert page.lane(None).needs_you.count == 2
    assert [item.board for item in page.lane(None).needs_you.unreachable.items] == [BOARD, "#second"]


def test_the_lists_stop_at_ten_and_the_counts_do_not(page, desk):  # noqa: F811
    names = [f"crowd-{number:02}" for number in range(12)]
    for name in names:
        desk.write("INSERT INTO agents(name,kind,channels) VALUES (?,'codex','[]')", name)
        desk.write("INSERT INTO sessions(name,handle,secret_hash,last_seen) VALUES (?,?,?,0)", name, f"window-{name}", name)
    _second_project(desk, agents=names)
    for name in names:
        _assignments(desk, "#second", name, 1)
    desk.later(HOUR)
    needs = page.lane("#second").needs_you
    assert (needs.unreachable.count, len(needs.unreachable.items), needs.problems.count) == (12, needs_you.ITEM_LIMIT, 12)
    assert all(row.needs_you for row in page.agents("#second").values())


def test_an_agent_row_says_yes_no_or_not_known(page, desk, monkeypatch):  # noqa: F811
    desk.board.create()
    desk.later(HOUR)
    rows = page.agents()
    assert (rows[BUILDER].needs_you, rows[REVIEWER].needs_you) == (True, False)
    assert rows[BUILDER].fix == page.lane().needs_you.unreachable.items[0].fix
    desk.started_at = desk.clock.now()
    rows = page.agents()
    assert (rows[BUILDER].needs_you, rows[REVIEWER].needs_you) == (None, False)
    desk.started_at = None
    _assignments(desk, BOARD, BUILDER, 1)
    monkeypatch.setattr(health_read, "WORK_LIMIT", 1)
    rows = page.agents()
    assert (rows[BUILDER].needs_you, rows[REVIEWER].needs_you) == (True, None)
    assert page.projects()[BOARD] == (1, True)


def test_an_agent_row_says_how_the_agent_can_receive_work(page, desk):  # noqa: F811
    desk.wake(BUILDER, state="off", generation=0)
    desk.wake(REPLACEMENT, ends=desk.clock.now() + 3 * DAY, channel=BOARD)
    rows = page.agents()
    assert (rows[BUILDER].fix.text, rows[REPLACEMENT].fix) == ("Turn wake on.", None)
    assert rows[OBSERVER].fix.text == "Check the board and keep listening."
    desk.listening.add(BUILDER)
    assert page.agents()[BUILDER].fix is None


def test_a_helper_row_sends_to_its_parent_only_while_that_one_is_silent(page, desk):  # noqa: F811
    desk.helper(BUILDER, OBSERVER)
    desk.later(HOUR)
    assert page.agents()[BUILDER].fix.say == f"{OBSERVER} runs this helper. Open the Claude chat of {OBSERVER} and paste:"
    assert page.agents(None)[BUILDER].fix.text == "Check the board."
    desk.listening.add(OBSERVER)
    assert page.agents()[BUILDER].fix is None


def test_an_agent_row_names_the_project_its_wake_is_for(page, desk):  # noqa: F811
    _second_project(desk)
    ends = desk.clock.now() + 3 * DAY
    desk.wake(BUILDER, ends=ends, channel="#second")

    def shown(board, scope=None):
        row = page.agents(board, scope)[BUILDER]
        return row.wake.state, row.wake.unavailable_reason, row.wake.board, row.wake.expires_at is not None

    assert shown("#second") == shown(None) == ("verified", None, "#second", True)
    assert shown(BOARD) == ("unavailable", "other_project", "#second", False)
    fix = page.agents()[BUILDER].fix
    assert (fix.text, fix.then) == ("Check the board and keep listening.", "Its wake is for another project.")
    assert page.agents("#second")[BUILDER].fix is None
    # Who may not see that project does not learn its name.
    only = Boards(frozenset({BOARD}))
    assert shown(BOARD, only) == shown(None, only) == ("unavailable", "other_project", None, False)
    desk.wake(BUILDER, generation=0)
    assert shown(BOARD) == ("verified", None, None, False)


def test_a_limit_shows_only_where_the_wake_works(page, desk, monkeypatch):  # noqa: F811
    _second_project(desk)
    desk.wake(BUILDER, ends=desk.clock.now() + 3 * DAY, channel="#second")
    held = CONNECTED._replace(limit_hold=lambda agent, generation: LimitHold("day", desk.clock.now() + HOUR, 1, 1))
    monkeypatch.setattr("test_web_health.CONNECTED", held)
    assert (page.agents()[BUILDER].wake_limit, page.agents("#second")[BUILDER].wake_limit.limit) == (None, "day")


def test_a_helper_row_has_a_step_while_the_wake_of_its_parent_is_held(page, desk, monkeypatch):  # noqa: F811
    desk.helper(BUILDER, OBSERVER)
    desk.wake(OBSERVER, "claude_channel", ends=desk.clock.now() + 3 * DAY, channel=BOARD)
    desk.later(HOUR)
    assert page.agents()[BUILDER].fix is None
    held = CONNECTED._replace(limit_hold=lambda agent, generation: LimitHold("hour", desk.clock.now() + HOUR, 1, 1))
    monkeypatch.setattr("test_web_health.CONNECTED", held)
    assert page.agents()[BUILDER].fix.text == page.agents()[OBSERVER].fix.text == "Check the board."


def test_nothing_of_a_hidden_project_is_counted_or_named(page, desk):  # noqa: F811
    _second_project(desk, "#hidden")
    _assignments(desk, "#hidden", BUILDER, 3)
    desk.wake(REPLACEMENT, ends=desk.clock.now(), channel="#hidden")
    desk.later(HOUR)
    only = Boards(frozenset({BOARD}))
    assert page.projects(only) == {BOARD: (0, False)}
    assert page.lane(None, only).needs_you.count == 0
    assert "#hidden" not in page.lane(None, only).model_dump_json()
    rows = page.agents(None, only)
    assert rows[BUILDER].needs_you is False
    assert page.agents(None)[BUILDER].needs_you is True


def _status(server, headers):
    rows = server.ok("GET", "/api/v1/presence?board=%23ctx-fix", headers=headers)["items"]
    return next(row["status"] for row in rows if row["name"] == BUILDER)


def test_the_running_server_gives_the_page_what_it_knows(http_board):  # noqa: F811
    """The routes pass on who listens and when the server started. Nothing else tells silence from a restart."""
    task = http_board.create()["task_id"]
    headers = http_board.owner_headers()

    def answers():
        lane = http_board.ok("GET", "/api/v1/lane?board=%23ctx-fix", headers=headers)["needs_you"]
        (project,) = http_board.ok("GET", "/api/v1/boards", headers=headers)["items"]
        rows = http_board.ok("GET", "/api/v1/presence?board=%23ctx-fix", headers=headers)["items"]
        (row,) = [row for row in rows if row["name"] == BUILDER]
        assert (lane["count"], lane["capped"]) == (project["needs_you"]["count"], project["needs_you"]["capped"])
        return lane["count"], lane["capped"], row["needs_you"], [item["subject"]["id"] for item in lane["unreachable"]["items"]]

    assert answers() == (0, False, False, [])
    http_board.clock.advance(10 * MINUTE)
    assert answers() == (1, False, True, [task])
    http_board.drain(BUILDER)
    waiting = http_board.background_wait(BUILDER, timeout=4)
    end = monotonic() + MUST_HAPPEN
    while _status(http_board, headers) != "waiting":
        assert monotonic() < end
        sleep(0.02)
    http_board.clock.advance(HOUR)
    assert answers() == (0, False, False, [])
    waiting.get(timeout=MUST_HAPPEN)


def test_a_listener_is_named_by_its_own_window_only(page, desk):  # noqa: F811
    """A wait of an earlier window says nothing about the present one."""
    desk.board.create()
    desk.later(HOUR)
    activity = desk.activity()
    desk.activity = lambda: type(activity)({}, {BUILDER: WaitTicket("an-older-window", 100)}, {}, desk.clock.now())
    assert page.agents()[BUILDER].needs_you is True
