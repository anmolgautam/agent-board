"""Shown task titles drop the Markdown heading marks and the word Brief. The stored text stays."""

import pytest

from agent_board.store_threads import AllBoards
from agent_board.web_api.task_catalog import TaskQuery, _normal_search, _read_catalog
from agent_board.web_api.tasks import read_activity, read_task_detail
from agent_board.web_api.titles import shown_title


@pytest.mark.parametrize(("brief", "title"), [
    ("Keep long names readable", "Keep long names readable"),
    ("# Keep long names readable\nMore text", "Keep long names readable"),
    ("### Keep long names readable", "Keep long names readable"),
    ("# Brief: Keep long names readable", "Keep long names readable"),
    ("Brief: Keep long names readable", "Keep long names readable"),
    ("#brief:Keep long names readable", "Keep long names readable"),
    ("## BRIEF :  Keep long names readable  ", "Keep long names readable"),
    ("Fix issue #12 in C#", "Fix issue #12 in C#"),
    ("#12 is still broken", "#12 is still broken"),
    ("# #12 is still broken", "#12 is still broken"),
    ("# Brief A1: Describe the wire format", "Brief A1: Describe the wire format"),
    ("Brief (draft): Describe the wire format", "Brief (draft): Describe the wire format"),
    ("Briefly: describe the wire format", "Briefly: describe the wire format"),
    ("#\n\nThe title is below", "The title is below"),
    ("# Brief:\n\n## The title is below", "The title is below"),
    ("#", "Untitled task"),
    ("# Brief:", "Untitled task"),
    ("# Brief:\n\n", "Untitled task"),
    ("", ""),
])
def test_shown_title(brief, title):
    assert shown_title(brief) == title


def test_a_long_heading_mark_run_is_cleaned_in_linear_time():
    assert shown_title("#" * 60_000 + " Title") == "Title"
    assert shown_title("# Brief:" + " " * 60_000) == "Untitled task"


def test_titles_are_clean_everywhere_while_the_brief_stays_as_stored(board):
    db = board.store._db
    stored = "# Brief: Search finds closed tasks\n\nBody."
    task = board.create(stored)
    detail = read_task_detail(db, AllBoards(), task, now=100)
    assert detail.title == "Search finds closed tasks"
    assert detail.brief == stored
    (rows, _) = _read_catalog(db, AllBoards(), TaskQuery(), now=100, normalized="", before=None)
    assert [item.title for _, item in rows] == ["Search finds closed tasks"]
    events = read_activity(db, AllBoards(), limit=5, now=100)
    assert {item.task_title for _, item in events if item.task_id == task} == {"Search finds closed tasks"}


@pytest.mark.parametrize("query", [
    "Search finds closed tasks", "finds closed", "Brief: Search finds", "# Brief: Search finds closed tasks", "brief",
])
def test_search_finds_a_task_by_the_old_and_the_new_title(board, query):
    task = board.create("# Brief: Search finds closed tasks\n\nBody.")
    board.create("Another task")
    rows, counts = _read_catalog(
        board.store._db, AllBoards(), TaskQuery(q=query), now=100, normalized=_normal_search(query), before=None,
    )
    assert [item.id for _, item in rows] == [task]
    assert counts["all"] == 1


def test_search_finds_a_title_taken_from_a_later_line(board):
    task = board.create("# Brief:\n\nThe title is below")
    rows, _ = _read_catalog(
        board.store._db, AllBoards(), TaskQuery(q="title is"), now=100, normalized="title is", before=None,
    )
    assert [item.id for _, item in rows] == [task]
