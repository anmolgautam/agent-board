"""Whether the reviewer who is asked now has picked the request up, told the same way wherever a task is shown."""

from datetime import UTC, datetime

import pytest

from agent_board.store_threads import AllBoards
from agent_board.web_api import boards, task_catalog, tasks
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import http_board  # noqa: F401

BOARD = "#ctx-fix"
COMMIT = "4e1c2a9" + "0" * 33
NOT_SENT = "left out"


class _Review:
    """A task under review, read where the page reads it."""

    def __init__(self, board):
        self.board = board
        self.task, self.claim = board.start()
        self.ask(COMMIT)

    def ask(self, commit):
        self.board.clock.advance(5)
        self.request = self.board.store.review_request(BUILDER, self.task, self.claim.id, commit).id

    def pick_up(self, reviewer=REVIEWER):
        self.board.clock.advance(5)
        self.board.store.pickup(reviewer, self.request)
        return self.board.clock.now()

    def assign(self, reviewer):
        self.board.clock.advance(5)
        self.board.store.task_assign(COORDINATOR, self.task, reviewer=reviewer)

    def _summaries(self):
        db, now = self.board.store._db, self.board.clock.now()
        yield from (item for _, item in tasks.read_tasks(db, AllBoards(), board=BOARD, limit=10, now=now))
        query = task_catalog.TaskQuery(board=BOARD, sort="updated")
        yield from (item for _, item in task_catalog._read_catalog(db, AllBoards(), query, now=now, normalized="", before=None)[0])
        lane = task_catalog.read_lane(db, AllBoards(), BOARD, now, 0, 1)
        yield from (item for group in lane.groups for item in group.preview)
        yield tasks.read_task_detail(db, AllBoards(), self.task, now=now)

    def shown(self):
        """The one answer of the task list, the catalog, the side list and the task page."""
        found = {
            task.model_dump(mode="json").get("review_picked_up_at", NOT_SENT) for task in self._summaries() if task.id == self.task
        }
        (answer,) = found
        return answer if answer in (None, NOT_SENT) else datetime.fromisoformat(answer).timestamp()

    def phrases(self):
        return {phrase.phrase for task in self._summaries() for phrase in task.activity if phrase.agent != BUILDER}

    def owed(self, reviewer):
        db, now = self.board.store._db, self.board.clock.now()
        rows = boards.read_presence(db, AllBoards(), board=BOARD, before=None, limit=10, now=now)
        (row,) = [row for row in rows if row.name == reviewer]
        return [(review.task, review.request_event, review.picked_up_at) for review in row.reviews_owed]


@pytest.fixture
def review(board):
    return _Review(board)


def test_asked_and_picked_up_are_two_states(review):
    assert review.shown() is None
    assert review.owed(REVIEWER) == [(review.task, review.request, None)]
    at = review.pick_up()
    assert review.shown() == at
    assert review.owed(REVIEWER) == [(review.task, review.request, datetime.fromtimestamp(at, UTC))]


def test_a_task_that_is_not_in_review_says_nothing_about_a_pickup(review):
    review.pick_up()
    review.board.store.verdict(REVIEWER, review.task, COMMIT, "findings", "Cover the empty case.", cause=review.request)
    assert review.shown() == NOT_SENT


def test_a_new_request_waits_for_its_own_pickup(review):
    review.pick_up()
    review.board.store.verdict(REVIEWER, review.task, COMMIT, "findings", "Cover the empty case.", cause=review.request)
    review.ask("5" * 40)
    assert review.shown() is None


def test_a_new_reviewer_has_not_picked_up_what_the_former_one_did(review):
    review.pick_up()
    assert review.phrases() == {"reviewing 4e1c2a9"}
    review.assign(OBSERVER)
    assert review.shown() is None
    assert review.phrases() == set()
    assert review.owed(OBSERVER) == [(review.task, review.request, None)]
    at = review.pick_up(OBSERVER)
    assert review.shown() == at
    assert review.phrases() == {"reviewing 4e1c2a9"}


def test_a_reviewer_who_is_asked_again_has_to_pick_it_up_again(review):
    review.pick_up()
    review.assign(OBSERVER)
    review.assign(REVIEWER)
    assert review.shown() is None
    assert review.phrases() == set()


def test_an_answer_to_the_request_counts_as_a_pickup(review):
    review.board.clock.advance(5)
    review.board.store.post(REVIEWER, review.task, "I start now.", cause=review.request)
    assert review.shown() == review.board.clock.now()


def test_the_wire_names_the_pickup(http_board):  # noqa: F811
    task, claim = http_board.start()
    commit = http_board.make_commit("Change")
    http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER, body={"commit": commit, "claim_id": claim})
    other = http_board.create()["task_id"]
    rows = {row["id"]: row for row in http_board.ok("GET", "/api/v1/tasks?limit=10", headers=http_board.owner_headers())["items"]}
    assert rows[task]["review_picked_up_at"] is None
    assert "review_picked_up_at" not in rows[other]
    page = http_board.ok("GET", "/api/v1/presence?board=%23ctx-fix", headers=http_board.owner_headers())["items"]
    (reviewer,) = [row for row in page if row["name"] == REVIEWER]
    assert [review["picked_up_at"] for review in reviewer["reviews_owed"]] == [None]
