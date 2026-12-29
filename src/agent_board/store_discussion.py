"""Agent questions and decisions relayed by the channel coordinator."""

from collections.abc import Sequence
import json
import sqlite3
from typing import TYPE_CHECKING

from . import store_attachments
from .errors import InvalidInput, InvalidTransition, NotAllowed, NotFound, TooManyQuestions
from .states import is_closed, transition
from .store_common import (
    MAX_PAGE_SIZE, MAX_QUESTION_BYTES, _check_message, _check_sequence,
    _id_number, _limit, _new_id,
)
from .store_identity import canonical_name
from .store_records import Event, EventValue, Question
from .store_signoff import signoff_commit
from .store_threads import question_route, route_holder

if TYPE_CHECKING:
    from .store import Store


MAX_OPEN_QUESTIONS = 20
_OWNER = "owner"
_COORDINATOR = "coordinator"


def question_row(store: "Store", question_id: str) -> sqlite3.Row:
    row: sqlite3.Row | None = store._db.execute(
        """SELECT q.*, t.kind AS thread_kind
           FROM questions q JOIN threads t ON t.id=q.thread_id WHERE q.id=?""", (_id_number(question_id, "Q-"),),
    ).fetchone()
    if row is None:
        raise NotFound("Unknown question")
    return row


def question_record(row: sqlite3.Row) -> Question:
    return Question(
        f"Q-{row['id']}", f"e-{row['ask_event_id']}", row["asker"], row["target"], row["question"],
    )


def ask(
    store: "Store", actor: str, task_id: str, target: str, text: str, *, cause: str | None = None,
    attachments: Sequence[store_attachments.Prepared] = (),
) -> Event:
    """Open a directed question without changing the task workflow."""
    _check_message(text, limit=MAX_QUESTION_BYTES)
    target_name = target.removeprefix("@")
    name = target_name.lower()
    if name not in {_COORDINATOR, "lead"} and not name.startswith(("team:", "coordinator:")):
        name = canonical_name(target_name)
    with store._thread_write(actor, task_id, discussion=True) as (task, now):
        if actor == _OWNER:
            raise NotAllowed()
        payload: dict[str, EventValue] = {"target": name, "question": text}
        cause_number, saved = store._cause(task, actor, "question.ask", cause, payload)
        if saved is not None:
            return store_attachments.replay(store, saved, attachments)
        if task["state"] == "cancelled":
            raise InvalidTransition("A cancelled task cannot receive a new question")
        if task["state"] == "backlog":
            raise InvalidTransition("Move the task to Ready before asking a question", state="backlog", action="question_ask")
        route, route_name, recipient = question_route(store, task["channel"], actor, name)
        count = store._db.execute(
            "SELECT COUNT(*) FROM questions WHERE thread_id = ? AND answer_event_id IS NULL", (task["id"],),
        ).fetchone()[0]
        if count >= MAX_OPEN_QUESTIONS:
            raise TooManyQuestions(limit=MAX_OPEN_QUESTIONS)
        number = _new_id(store._db.execute(
            "INSERT INTO questions(thread_id, asker, target, question, route, route_name) VALUES (?, ?, ?, ?, ?, ?)",
            (task["id"], actor, name, text, route, route_name),
        ))
        event = store._append(
            task, "question.ask", actor, now,
            {"question_id": f"Q-{number}", **payload},
            cause=cause_number, text=(text,), targets=(recipient,),
        )
        store._db.execute(
            "UPDATE questions SET ask_event_id = ? WHERE id = ?", (_id_number(event.id, "e-"), number),
        )
        store_attachments.attach(store, task, event, attachments)
        return store._record_result(actor, event, cause_number)


def answer(store: "Store", actor: str, question_id: str, text: str, *, cause: str | None = None,
           attachments: Sequence[store_attachments.Prepared] = ()) -> Event:
    """Close a question as its asker, target, or current coordinator."""
    _check_message(text, limit=MAX_QUESTION_BYTES)
    with store._thread_write(actor, question_id=question_id, discussion=True) as (task, now):
        question = question_row(store, question_id)
        holder = route_holder(store, task["channel"], question)
        store._require_role(actor, question["asker"], holder, store._coordinator(task["channel"]))
        payload: dict[str, EventValue] = {"question_id": question_id, "answer": text}
        cause_number, saved = store._cause(task, actor, "question.answer", cause, payload)
        if saved is not None:
            return store_attachments.replay(store, saved, attachments)
        if task["state"] == "cancelled":
            raise InvalidTransition("A cancelled task cannot receive a new answer")
        if question["answer_event_id"] is not None:
            raise InvalidTransition("Question is already answered")
        targets = [question["asker"]]
        if actor == question["asker"] and holder is not None:
            targets.append(holder)
        event = store._append(
            task, "question.answer", actor, now, payload,
            cause=cause_number if cause_number is not None else question["ask_event_id"],
            text=(text,), targets=targets,
        )
        store._db.execute(
            "UPDATE questions SET answer_event_id = ? WHERE id = ?",
            (_id_number(event.id, "e-"), question["id"]),
        )
        store_attachments.attach(store, task, event, attachments)
        return store._record_result(actor, event, cause_number)


def decision_row(store: "Store", decision_id: str) -> sqlite3.Row:
    row: sqlite3.Row | None = store._db.execute(
        "SELECT * FROM decisions WHERE id = ?", (_id_number(decision_id, "D-"),),
    ).fetchone()
    if row is None:
        raise NotFound("Unknown decision")
    return row


def decision_ask(
    store: "Store", actor: str, task_id: str, question: str, recommendation: str, options: Sequence[str], *,
    cause: str, claim_id: str | None = None,
) -> Event:
    """Ask the owner a question as coordinator, pausing any live claim."""
    with store._thread_write(actor, task_id) as (task, now):
        store._require_coordinator(actor, task["channel"])
        if cause is None:
            raise InvalidInput("A decision needs a cause event")
        payload: dict[str, EventValue] = {
            "question": question, "recommendation": recommendation, "options": list(options),
        }
        cause_number, saved = store._cause(task, actor, "decision.ask", cause, payload)
        if saved is not None:
            return saved
        previous = task["state"]
        commit = signoff_commit(question)
        # A stale task takes only a sign-off question, which closes work that is already merged.
        closing = previous == "stale" and commit is not None
        state = "stale" if closing else transition(previous, "decision_ask")
        if previous != "ready" and store._current_claim(task) is None:
            raise InvalidTransition("A decision needs a ready task or a live claim", state=previous, action="decision_ask")
        if claim_id is not None:
            store._require_claim(task, actor=None, claim_id=claim_id)
        _check_sequence(options)
        _check_message(question, recommendation, *options)
        if len(set(options)) < 2:
            raise InvalidInput("A decision needs a question, a recommendation, and at least two options")
        if not closing:
            task = store._set_state(task, state, resume_state=previous)
            store._set_lease(task, now)
        decision = _new_id(store._db.execute(
            "INSERT INTO decisions(task_id, question, recommendation, options) VALUES (?, ?, ?, ?)",
            (task["id"], question, recommendation, json.dumps(list(options))),
        ))
        if commit:
            payload["signoff_commit"] = commit
        event = store._append(
            task, "decision.ask", actor, now,
            {"decision_id": f"D-{decision}", **payload},
            cause=cause_number, text=(question, recommendation, *options),
        )
        store._db.execute(
            "UPDATE decisions SET ask_event_id = ? WHERE id = ?", (_id_number(event.id, "e-"), decision),
        )
        return store._record_result(actor, event, cause_number)


def decision_answer(store: "Store", actor: str, decision_id: str, answer: str) -> Event:
    """Relay the owner's words as coordinator, returning the same event on a repeat."""
    _check_message(answer, limit=MAX_QUESTION_BYTES)
    with store._thread_write(actor, decision_id=decision_id) as (task, now):
        store._require_coordinator(actor, task["channel"])
        decision = decision_row(store, decision_id)
        if decision["answer_event_id"] is not None:
            if decision["answer"] != answer:
                raise InvalidTransition("Decision is already answered")
            return store._event(decision["answer_event_id"])
        cause_number = decision["ask_event_id"]
        if is_closed(task["state"]) or store._event(cause_number).state != "stale":
            state = transition(task["state"], "decision_answer", resume_state=task["resume_state"])
            task = store._set_state(task, state)
            store._set_lease(task, now)
        event = store._append(
            task, "decision.answer", actor, now, {"decision_id": decision_id, "answer": answer, "source": _OWNER},
            cause=cause_number, text=(answer,),
        )
        store._db.execute(
            "UPDATE decisions SET answer = ?, answer_event_id = ? WHERE id = ?",
            (answer, _id_number(event.id, "e-"), decision["id"]),
        )
        return store._record_result(actor, event, cause_number)


def owner_decisions(
    store: "Store", actor: str, *, answered: bool = False, before: str | None = None,
    limit: int = MAX_PAGE_SIZE,
) -> list[Event]:
    """List open or answered decision ask events newest first, before an exclusive event ID."""
    size = _limit(limit)
    cursor = _id_number(before, "e-") if before is not None else None
    status = "IS NOT NULL" if answered else "IS NULL"
    active = "" if answered else "AND t.state!='cancelled'"
    boundary = "AND ask_event_id < ?" if cursor is not None else ""
    values = (cursor, size) if cursor is not None else (size,)
    with store._read():
        store._require_role(actor, _OWNER)
        rows = store._db.execute(
            f"""SELECT d.ask_event_id FROM decisions d JOIN tasks t ON t.id=d.task_id
                WHERE d.answer_event_id {status} AND d.ask_event_id IS NOT NULL {active} {boundary}
                ORDER BY d.ask_event_id DESC LIMIT ?""",
            values,
        ).fetchall()
        return store._events([row["ask_event_id"] for row in rows])
