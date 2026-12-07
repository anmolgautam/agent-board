"""The text handoff names the reviewer already present on the task."""

from dataclasses import asdict
import json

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
