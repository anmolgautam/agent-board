"""The text handoff names the reviewer already present on the task."""

from dataclasses import asdict
import json

import pytest

from agent_board.cli import _handoff
from conftest import BUILDER, COORDINATOR, REVIEWER


def _rendered(board, reviewer: str | None) -> tuple[str, str]:
    task = board.store.create_task(
        COORDINATOR, "#ctx-fix", "Show the reviewer", builder=BUILDER, reviewer=reviewer,
        owned_files=["src/agent_board/cli.py"],
    ).task_id
    page = json.loads(json.dumps(asdict(board.store.handoff(BUILDER, task))))
    assert page["reviewer"] == reviewer
    return task, _handoff(page)


def test_text_handoff_names_the_reviewer_assigned_at_creation(board):
    task, text = _rendered(board, REVIEWER)
    first, owned = text.splitlines()[:2]
    assert first == (
        f"{task} ready | next {BUILDER} | commit - | unread 1 | coordinator {COORDINATOR} | "
        f"reviewer {REVIEWER}"
    )
    assert owned == "Owned files: src/agent_board/cli.py"


def test_text_handoff_shows_an_empty_reviewer(board):
    task, text = _rendered(board, None)
    assert text.splitlines()[0] == (
        f"{task} ready | next {BUILDER} | commit - | unread 1 | coordinator {COORDINATOR} | reviewer -"
    )


@pytest.mark.parametrize(("state", "commit", "old_event", "basis"), [
    ("building", None, None, None),
    ("done", "fedcba9", '{"merged_commit":"fedcba9"}', "lead_recorded"),
    ("done", None, '{"merged_commit":null}', "closed_unmerged"),
    ("done", "fedcba9", None, "lead_recorded"),
    ("done", None, "invalid json", "closed_unmerged"),
])
def test_handoff_close_basis_on_old_tasks(board, state, commit, old_event, basis):
    from agent_board.api import dispatch
    from agent_board.store_threads import AllBoards
    from agent_board.web_api.tasks import read_task_detail

    task, _ = board.start()
    store = board.store
    with store._write():
        store._db.execute("UPDATE tasks SET state=?, merged_commit=? WHERE id=?", (state, commit, int(task[1:])))
        if old_event is not None:
            store._db.execute(
                "INSERT INTO events(thread_id,type,created_at,data,state) VALUES (?,'task.done',100,?,'done')",
                (int(task[1:]), old_event),
            )
    page = dispatch(store, store._agent(BUILDER), "GET", f"/tasks/{task}/handoff", {})
    assert page["close_basis"] == basis
    assert read_task_detail(store._db, AllBoards(), task, now=100).model_dump()["close_basis"] == basis


def test_close_without_merge_records_its_basis(board):
    task = board.create()
    closed = board.store.close_unmerged(COORDINATOR, task, "Already resolved")
    assert closed.data["close_basis"] == board.store.handoff(COORDINATOR, task).close_basis == "closed_unmerged"


def test_text_handoff_names_signoff_recorder_after_lead_change(board):
    task = board.create()
    page = json.loads(json.dumps(asdict(board.store.handoff(BUILDER, task))))
    page.update(state="done", merged_commit="abcdef1", close_basis="owner_signoff", signoff_recorded_by="previous-lead")
    assert "Owner sign-off recorded by previous-lead" in _handoff(page).splitlines()
