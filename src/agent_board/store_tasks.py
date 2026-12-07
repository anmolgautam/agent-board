"""Team-scoped task creation, routing and assignment."""

from collections.abc import Sequence
import json
import sqlite3
from typing import TYPE_CHECKING
from unicodedata import category

from . import store_eligibility as eligibility
from . import store_roles as roles
from . import store_threads, store_transfer
from .errors import LeadCannotBuild, ClaimChanged, InvalidInput, InvalidTransition, NotAllowed, NotInTeam, TooLarge, explain_not_allowed
from .states import is_closed, transition
from .store_common import MAX_BRIEF_BYTES, MAX_PAGE_SIZE, _check_message, _check_sequence, _check_text, _id_number, _new_id
from .store_identity import Session, canonical_name
from .store_records import Event, EventValue, MoveSnapshot, TaskOverview
from .store_task_close import close_obligations

_MAX_CANCEL_REASON = 500
# Unicode Bidi_Control characters, distinct from joiners used in ordinary text.
_BIDI_CONTROLS = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_DISALLOWED_REASON_CATEGORIES = frozenset({"Cc", "Zl", "Zp"})

if TYPE_CHECKING:
    from .store import Store


def _manager(store: "Store", actor: str, channel: str, team: str | None) -> None:
    if store._coordinator(channel) == actor:
        return
    if team is None or roles.team_slot(store._db, channel, team)["holder"] != actor:
        raise NotAllowed()


def _reviewer(store: "Store", channel: str, name: str) -> str:
    agent = store._agent(canonical_name(name))
    if roles.membership(store._db, channel, agent.name) is None:
        raise NotInTeam()
    return agent.name


def _checked_builder(store: "Store", name: str, channel: str, team: str | None, reviewer: str | None) -> str:
    builder = store._agent(canonical_name(name)).name
    with explain_not_allowed("reviewer_kind"):
        eligibility.check(store._db, builder, channel, team, reviewer)
    return builder


def _place(
    store: "Store", actor: str, channel: str, task: sqlite3.Row, team: str | None, name: str, role: str,
) -> tuple[str, dict[str, str] | None]:
    agent = store._agent(canonical_name(name)).name
    current = roles.membership(store._db, channel, agent)
    if team is not None and current == team:
        return agent, None
    # A reviewer already in the channel can stay on another team unless the channel lead assigns them.
    # An unrouted task has no team to move them onto, so any channel member may review it.
    if role == "reviewer" and current is not None and (store._coordinator(channel) != actor or team is None):
        return agent, None
    if store._coordinator(channel) != actor or team is None:
        raise roles.membership_refusal(store._db, task, agent, role)
    change = roles.enroll(store._db, channel, agent, team, role, task=task["id"])
    if "released" in change:
        roles.handover(store._db, actor, channel, change["released"])
    return agent, change


def _record_membership(store: "Store", task: sqlite3.Row, actor: str, now: float, change: dict[str, str]) -> None:
    targets = [change["agent"]]
    for key in ("from_team", "team"):
        if key not in change:
            continue
        holder = roles.team_slot(store._db, task["channel"], change[key])["holder"]
        if holder:
            targets.append(holder)
    payload: dict[str, EventValue] = dict(change)
    store._append(task, "team.member", actor, now, payload, targets=targets)


def create(
    store: "Store",
    actor: str,
    channel: str,
    brief: str,
    builder: str | None,
    reviewer: str | None,
    owned_files: Sequence[str],
    team: str | None,
    group: str | None,
    brief_path: str | None,
) -> Event:
    _check_text(channel, brief_path or "")
    _check_text(brief, limit=MAX_BRIEF_BYTES)
    _check_sequence(owned_files)
    owned = eligibility.paths(owned_files)
    if group is not None:
        _check_text(group, limit=64)
        if group and group.splitlines() != [group]:
            raise InvalidInput()
    with store._write() as now:
        if team is None:
            team = roles.membership(store._db, channel, actor)
            if team is None or roles.team_slot(store._db, channel, team)["holder"] != actor:
                raise NotAllowed("Name the target team or coordinate your own team")
        roles.team_slot(store._db, channel, team)
        _manager(store, actor, channel, team)
        if reviewer is not None:
            reviewer = _reviewer(store, channel, reviewer)
        if builder is not None:
            builder = store._agent(canonical_name(builder)).name
            eligibility.check(store._db, builder, channel, team, reviewer)
        eligibility.check_files(store._db, channel, owned)
        number = _new_id(
            store._db.execute("INSERT INTO threads(channel,kind) VALUES (?, 'task')", (channel,))
        )
        store._db.execute(
            """
            INSERT INTO tasks(id,channel,builder,reviewer,owned_files,state,team,task_group,brief_path)
            VALUES(?,?,?,?,?,'ready',?,?,?)
        """,
            (number, channel, builder, reviewer, json.dumps(owned), team, group, brief_path),
        )
        return store._append(
            store._task(number),
            "task.create",
            actor,
            now,
            {
                "text": brief,
                "owned_files": owned,
                "builder": builder,
                "reviewer": reviewer,
                "team": team,
                "group": group,
                "brief_path": brief_path,
            },
            text=(brief,),
        )


def assign(
    store: "Store",
    actor: str,
    subject: str,
    builder: str | None,
    reviewer: str | None,
    team: str | None,
    claim_id: str | None,
) -> Event:
    with store._thread_write(actor, subject) as (task, now):
        channel = task["channel"]
        _manager(store, actor, channel, task["team"])
        if (builder is None and reviewer is None and team is None) or (
            claim_id is not None and team is None
        ):
            raise InvalidInput()
        bound = task["builder"]
        assigned = task["reviewer"]
        target = task["team"]
        if is_closed(task["state"]) or (
            builder is not None and task["state"] != "ready" and builder != bound
        ):
            raise InvalidTransition()
        if team is not None:
            store._require_coordinator(actor, channel)
            roles.team_slot(store._db, channel, team)
            claim = store._current_claim(task)
            if claim_id is not None:
                if (
                    task["state"] != "stale"
                    or target is not None
                    or claim is None
                    or claim_id != f"c-{claim['id']}"
                ):
                    raise ClaimChanged()
            elif task["state"] != "ready" or claim is not None:
                raise InvalidTransition()
            elif bound and roles.membership(store._db, channel, bound) != team:
                bound = None
            target = team
        changes: list[dict[str, str]] = []
        if reviewer is not None:
            assigned, change = _place(store, actor, channel, task, target, reviewer, "reviewer")
            if change is not None:
                changes.append(change)
        if builder is not None:
            bound, change = _place(store, actor, channel, task, target, builder, "builder")
            if change is not None:
                changes.append(change)
            bound = _checked_builder(store, bound, channel, target, assigned)
        elif bound and team is not None and claim_id is None:
            bound = _checked_builder(store, bound, channel, target, assigned)
        elif bound and assigned and eligibility.same_model(store._db, bound, assigned):
            raise NotAllowed()
        if builder is not None or team is not None:
            eligibility.check_files(
                store._db, channel, json.loads(task["owned_files"]),
                exclude=task["id"], reservations_only=claim_id is not None,
            )
        store._db.execute(
            "UPDATE tasks SET builder=?,reviewer=?,team=? WHERE id=?", (bound, assigned, target, task["id"])
        )
        updated = store._task(task["id"])
        if assigned != task["reviewer"] and (
            task["state"] == "in_review" or (task["state"] == "blocked_owner" and task["resume_state"] == "in_review")
        ):
            store._db.execute(
                """INSERT INTO inbox(agent,event_id,handover) VALUES(?,?,1)
                ON CONFLICT(agent,event_id) DO UPDATE SET acked_at=NULL""",
                (assigned, task["review_request_id"]),
            )
        event = store._append(
            updated,
            "task.assign",
            actor,
            now,
            {"builder": bound, "reviewer": assigned, "team": target},
            targets=roles.task_targets(store._db, updated) if team is not None else None,
        )
        if (bound, target) != (task["builder"], task["team"]):
            written = (_id_number(event.id, "e-"), task["id"])
            if not store._written or store._written[-1] != written:
                raise RuntimeError("Missing assignment event in the current write")
            store._written[-1] = (*written, True)
        for change in changes:
            _record_membership(store, updated, actor, now, change)
        return event


def move(
    store: "Store", actor: str, subject: str, team: str, builder: str | None,
    reviewer: str | None, cause: str, expected: MoveSnapshot, proof: Session | None,
) -> Event:
    """Replace a task's team and retarget its assignment without replacing the thread."""
    if not cause:
        raise InvalidInput("A move needs a cause from this task")
    _check_text(team, builder or "", reviewer or "")
    with store._thread_write(actor, subject, proof=proof) as (task, now):
        channel = task["channel"]
        store._require_coordinator(actor, channel)
        payload: dict[str, EventValue] = {"team": team, "requested_builder": builder, "requested_reviewer": reviewer}
        cause_id, saved = store._cause(task, actor, "task.move", cause, payload)
        if saved is not None:
            return saved
        old = store._current_claim(task)
        previous = store_threads.last_move_id(store._db, task["id"])
        claim_id = f"c-{old['id']}" if old else None
        if MoveSnapshot(task["state"], claim_id, task["team"], previous) != expected:
            raise ClaimChanged()
        ready = task["state"] == "ready" and old is None
        stale = (task["state"] == "stale" and old is not None and task["resume_state"] in {"building", "fixing"}
                 and (old["lease_until"] is None or old["lease_until"] <= now))
        if not (ready or stale):
            raise InvalidTransition()
        roles.team_slot(store._db, channel, team)
        if team == task["team"]:
            raise InvalidInput("Choose a different destination team")
        assigned = _reviewer(store, channel, reviewer) if reviewer is not None else task["reviewer"]
        bound = None
        if builder is not None:
            bound = _checked_builder(store, builder, channel, team, assigned)
        elif task["builder"]:
            try:
                bound = _checked_builder(store, task["builder"], channel, team, assigned)
            except (LeadCannotBuild, NotInTeam, NotAllowed):
                bound = None
        eligibility.check_files(store._db, channel, json.loads(task["owned_files"]), exclude=task["id"])
        pending = store_transfer.pending_move(store, task)
        head = pending.head if pending else None
        source_claim = pending.source_claim if pending else None
        if old is not None:
            head = store_transfer.source_head(store, channel, old["worktree"])
            source_claim = claim_id
            store._retire_claim(task, old, now)
        payload.update(old_team=task["team"], old_builder=task["builder"], old_reviewer=task["reviewer"],
                       builder=bound, reviewer=assigned, retired_claim=claim_id, head=head, source_claim=source_claim)
        store._db.execute(
            "UPDATE tasks SET state='ready',resume_state=NULL,worktree=NULL,team=?,builder=?,reviewer=? WHERE id=?",
            (team, bound, assigned, task["id"]),
        )
        updated = store._task(task["id"])
        event = store._append(updated, "task.move", actor, now, payload, cause=cause_id, targets=roles.task_targets(store._db, updated))
        return store._record_result(actor, event, cause_id)


def cancel(store: "Store", actor: str, task_id: str, reason: str, cause: str | None = None) -> Event:
    """Cancel an open task and notify the current claim holder in one write."""
    with store._write() as now:
        with explain_not_allowed("not_lead"):
            task = store_threads.lookup(store, actor, task_id, discussion=False)
            _manager(store, actor, task["channel"], task["team"])
        if any(category(character) in _DISALLOWED_REASON_CATEGORIES or character in _BIDI_CONTROLS
               for character in reason):
            raise InvalidInput("Cancellation reason cannot contain control characters or line separators")
        reason = reason.strip()
        if len(reason) > _MAX_CANCEL_REASON:
            raise TooLarge("Cancellation reason exceeds 500 characters", limit=_MAX_CANCEL_REASON)
        _check_message(reason)
        payload: dict[str, EventValue] = {"reason": reason}
        cause_id, saved = store._cause(task, actor, "task.cancel", cause, payload)
        if saved is not None:
            return saved
        if task["state"] == "cancelled":
            previous = store._db.execute(
                "SELECT id FROM events WHERE thread_id=? AND type='task.cancel' ORDER BY id DESC LIMIT 1",
                (task["id"],),
            ).fetchone()
            if previous is not None:
                event = store._event(previous["id"])
                if event.data.get("reason") == reason:
                    return store._record_result(actor, event, cause_id)
        task = store._set_state(task, transition(task["state"], "cancel"))
        row = store._current_claim(task)
        if row is not None:
            store._retire_claim(task, row, now)
        close_obligations(store, task["id"], now)
        event = store._append(task, "task.cancel", actor, now, payload, cause=cause_id)
        return store._record_result(actor, event, cause_id)


def unrouted(store: "Store", actor: str, channel: str, before: str | None) -> list[TaskOverview]:
    cursor = _id_number(before, "T") if before is not None else None
    with store._read() as now:
        store._require_coordinator(actor, channel)
        rows = store._db.execute(
            f"""
            WITH newest AS (
                SELECT * FROM tasks
                WHERE channel=? AND team IS NULL AND (? IS NULL OR id<?) ORDER BY id DESC LIMIT ?
            ), {store_threads.FINDINGS_ROUNDS_CTE}
            SELECT t.*,e.data AS brief_event,claims.lease_until,coalesce(rounds.total, 0) AS findings_rounds,
            (SELECT count(*) FROM questions WHERE thread_id=t.id AND answer_event_id IS NULL) AS questions,
            (SELECT count(*) FROM decisions WHERE task_id=t.id AND answer_event_id IS NULL) AS decisions
            FROM newest t JOIN events e ON e.thread_id=t.id AND e.type='task.create'
            LEFT JOIN rounds ON rounds.thread_id=t.id
            LEFT JOIN claims ON claims.task_id=t.id AND claims.superseded=0
            ORDER BY t.id DESC
        """,
            (channel, cursor, cursor, MAX_PAGE_SIZE),
        )
        result = []
        for row in rows:
            task = store._summary(row, store_threads.visible_state(row["state"], row["lease_until"], now))
            result.append(
                TaskOverview(
                    task.id,
                    task.title,
                    task.state,
                    task.builder,
                    task.reviewer,
                    row["questions"],
                    row["decisions"],
                    team=task.team,
                    group=task.group,
                    findings_rounds=row["findings_rounds"],
                )
            )
        return result
