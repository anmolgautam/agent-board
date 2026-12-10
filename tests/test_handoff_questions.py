"""A worker can recover recent peer answers in a single task handoff."""

from dataclasses import asdict
import json

from agent_board.cli import _handoff
from conftest import BUILDER, REVIEWER


def test_recent_answers_follow_answer_order_and_stay_on_task(board):
    task, other = board.create(), board.create()
    question = "Question\n" + "q" * 180
    answer = "Answer\n" + "a" * 180
    asks = [board.store.ask(BUILDER, task, REVIEWER, question) for _ in range(7)]
    answers = [
        board.store.answer(REVIEWER, ask.data["question_id"], answer)
        for ask in reversed(asks[:6])
    ]
    outside = board.store.ask(BUILDER, other, REVIEWER, "Other task")
    board.store.answer(REVIEWER, outside.data["question_id"], "Other answer")

    page = json.loads(json.dumps(asdict(board.store.handoff(BUILDER, task))))
    recent = page["answered_questions"]
    assert [row["answer_event_id"] for row in recent] == [e.id for e in reversed(answers[1:])]
    assert recent[0] == {
        "id": asks[0].data["question_id"], "event_id": asks[0].id,
        "asker": BUILDER, "target": REVIEWER, "question": question,
        "answer_event_id": answers[-1].id, "answerer": REVIEWER, "answer": answer,
    }
    assert [q["id"] for q in page["open_questions"]] == [asks[-1].data["question_id"]]
    rows = _handoff(page).splitlines()
    assert rows[0].startswith(asks[-1].data["question_id"] + " ")
    assert asks[-1].id in rows[0] and rows[0].count("…") == 1
    for row, record in zip(rows[1:6], recent, strict=True):
        assert row.startswith(record["id"] + " ")
        assert record["event_id"] in row and record["answer_event_id"] in row
        assert row.count("…") == 2
        assert "q" * 160 not in row and "a" * 160 not in row
    assert rows[6].startswith(task + " ")


def test_old_server_with_open_questions(board):
    task = board.create()
    ask = board.store.ask(BUILDER, task, REVIEWER, "Which revision?")
    page = json.loads(json.dumps(asdict(board.store.handoff(BUILDER, task))))
    page.pop("answered_questions", None)
    first = _handoff(page).splitlines()[0]
    assert first.startswith(ask.data["question_id"] + " ")
    assert ask.id in first and "Which revision?" in first
