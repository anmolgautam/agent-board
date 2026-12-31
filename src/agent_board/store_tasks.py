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


def _checked_builder(
    store: "Store", name: str, channel: str, team: str | None, reviewer: str | None, *, task: int | None = None,
) -> str:
    """Return the canonical builder name; ``task`` is an existing task, whose earlier holders count too."""
    builder = store._agent(canonical_name(name)).name
    with explain_not_allowed("reviewer_kind"):
        eligibility.check(store._db, builder, channel, team, reviewer, assigning=task)
    return builder


def _place(
    store: "Store", actor: str, channel: str, task: sqlite3.Row, team: str | None, name: str, role: str,
    *, release: bool = False,
) -> tuple[str, dict[str, str] | None]:
    agent = store._agent(canonical_name(name)).name
    if role == "reviewer":
        eligibility.check_past_builders(store._db, agent, task)
    current = roles.membership(store._db, channel, agent)
    if team is not None and current == team:
        return agent, None
    # Any channel member may review: naming one never changes its team or its coordinator seat.
    if role == "reviewer" and current is not None:
        return agent, None
    if store._coordinator(channel) != actor or team is None:
        raise roles.membership_refusal(store._db, task, agent, role)
    change = roles.enroll(store._db, channel, agent, team, role, task=task["id"], release=release)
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
    initial_state: str,
) -> Event:
    if initial_state not in ("ready", "backlog"):
        raise InvalidInput("A task must start in Ready or Backlog")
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
            builder = _checked_builder(store, builder, channel, team, reviewer)
        if initial_state == "ready":
            eligibility.check_files(store._db, channel, owned)
        number = _new_id(
            store._db.execute("INSERT INTO threads(channel,kind) VALUES (?, 'task')", (channel,))
        )
        store._db.execute(
            """
            INSERT INTO tasks(id,channel,builder,reviewer,owned_files,state,team,task_group,brief_path)
            VALUES(?,?,?,?,?,?,?,?,?)
        """,
            (number, channel, builder, reviewer, json.dumps(owned), initial_state, team, group, brief_path),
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


def _check_parkable(task: sqlite3.Row) -> None:
    """Only a Ready task can be parked. Say what to do with any other."""
    state = task["state"]
    if state == "ready":
        return
    if state == "backlog":
        why = "already_parked"
    elif is_closed(state):
        why = "task_closed"
    else:
        why = "park_in_review" if state == "in_review" else "park_claimed"
    raise InvalidTransition(state=state, action="park", why=why)


def set_queue_state(store: "Store", actor: str, task_id: str, state: str, cause: str | None) -> Event:
    """Persist a lead-only park or promotion along with its activity and assignment effects."""
    if state not in ("ready", "backlog"):
        raise InvalidInput("The queue state must be Ready or Backlog")
    parking = state == "backlog"
    action, kind = ("park", "task.parked") if parking else ("promote", "task.promoted")
    with store._thread_write(actor, task_id) as (task, now):
        store._require_coordinator(actor, task["channel"])
        cause_id, saved = store._cause(task, actor, kind, cause, {})
        if saved is not None:
            return saved
        previous = task["state"]
        if parking:
            _check_parkable(task)
        next_state = transition(previous, action)
        if parking:
            if store._current_claim(task) is not None:
                raise InvalidTransition(
                    "Release the claim before parking the task", state=previous, action=action, why="park_claimed")
            if eligibility.has_open_questions(store._db, task):
                raise InvalidTransition(
                    "Close open questions before parking the task", state=previous, action=action, why="park_open_questions")
        else:
            if task["builder"] is not None:
                _checked_builder(store, task["builder"], task["channel"], task["team"], task["reviewer"], task=task["id"])
            eligibility.check_files(store._db, task["channel"], json.loads(task["owned_files"]), exclude=task["id"])
        updated = store._set_state(task, next_state)
        event = store._append(
            updated, kind, actor, now,
            {"from_state": previous, "to_state": next_state, "builder": updated["builder"]}, cause=cause_id,
            targets=() if parking else roles.task_targets(store._db, updated),
        )
        return store._record_result(actor, event, cause_id)


# Why a builder change is refused while the task is past ready, by state.
_BUILDER_BUSY = {
    "building": "builder_active", "fixing": "builder_active",
    "in_review": "builder_paused", "blocked_owner": "builder_paused", "passed_review": "builder_paused",
}
_RECOVERY_RESET: dict[str, EventValue] = {"recovery": "reset"}


def _busy(state: str) -> InvalidTransition:
    why = _BUILDER_BUSY.get(state)
    return InvalidTransition(why=why) if why else InvalidTransition()


def _stale_claim(task: sqlite3.Row, claim: sqlite3.Row | None, now: float) -> bool:
    """Report whether the task is stale with an expired builder claim that a lead may route."""
    return (task["state"] == "stale" and claim is not None and task["resume_state"] in {"building", "fixing"}
            and (claim["lease_until"] is None or claim["lease_until"] <= now))


def _move_payload(team: str | None, builder: str | None, reviewer: str | None) -> dict[str, EventValue]:
    return {"team": team, "requested_builder": builder, "requested_reviewer": reviewer}


def _replay(
    store: "Store", task: sqlite3.Row, actor: str, cause: str,
    builder: str | None, reviewer: str | None, team: str | None,
) -> tuple[int | None, Event | None]:
    """Return the saved result of an assign or a stale move made earlier for this cause."""
    cause_id, saved = store._cause(task, actor, "task.move", cause, _move_payload(team or task["team"], builder, reviewer))
    if saved is not None:
        return cause_id, saved
    requested: dict[str, EventValue] = {
        key: canonical_name(value) for key, value in (("builder", builder), ("reviewer", reviewer)) if value is not None
    }
    if team is not None:
        requested["team"] = team
    return store._cause(task, actor, "task.assign", cause, requested)


def assign(
    store: "Store",
    actor: str,
    subject: str,
    builder: str | None,
    reviewer: str | None,
    team: str | None,
    claim_id: str | None,
    *,
    cause: str | None = None,
    restart: bool = False,
    expected_state: str | None = None,
    expected_claim: str | None = None,
    release_coordinator: bool = False,
) -> Event:
    """Route a ready or parked task, or recover or transfer a stale claim.

    ``expected_state`` and ``expected_claim`` are the state and claim id the caller observed; any
    difference refuses with ``claim_changed`` before anything is written. ``claim_id`` is the older
    route for an unrouted stale task and keeps its claim in place. A builder who coordinates another
    team is refused unless ``release_coordinator`` allows its seat to be emptied.
    """
    with store._thread_write(actor, subject) as (task, now):
        _manager(store, actor, task["channel"], task["team"])
        if (builder is None and reviewer is None and team is None) or (claim_id is not None and team is None):
            raise InvalidInput()
        if restart and team is not None:
            raise InvalidInput("--restart keeps the team", why="restart_with_team")
        if restart and builder is None:
            raise InvalidInput("--restart needs the builder", why="restart_needs_builder")
        cause_id = None
        if cause is not None:
            cause_id, saved = _replay(store, task, actor, cause, builder, reviewer, team)
            if saved is not None:
                return saved
        current = store._current_claim(task)
        if (expected_state is not None and expected_state != task["state"]) or (
            expected_claim is not None and expected_claim != (f"c-{current['id']}" if current else None)
        ):
            raise ClaimChanged()
        if is_closed(task["state"]):
            raise InvalidTransition()
        if restart:
            holder = current["agent"] if current is not None else task["builder"]
            if builder is None or canonical_name(builder) != holder:
                raise InvalidInput("--restart is for the same builder", why="restart_same_builder")
            if task["state"] != "stale":
                raise InvalidTransition("Only a stale task can restart", why="restart_not_stale")
        if task["state"] == "stale" and claim_id is None and (builder is not None or team is not None):
            return _route_stale(store, actor, task, now, current, builder, reviewer, team, restart, cause_id)
        return _bind(store, actor, task, now, builder, reviewer, team, claim_id, cause_id, release=release_coordinator)


def _route_stale(
    store: "Store", actor: str, task: sqlite3.Row, now: float, current: sqlite3.Row | None,
    builder: str | None, reviewer: str | None, team: str | None, restart: bool, cause_id: int | None,
) -> Event:
    """Lead only: reset the holder's recovery limits, or retire the claim through a move."""
    store._require_coordinator(actor, task["channel"])
    if cause_id is None:
        raise InvalidInput("A stale or team change needs a cause", why="cause_required")
    if not _stale_claim(task, current, now) or current is None:
        raise InvalidTransition()
    if team is not None and team == task["team"]:
        raise InvalidInput("The task is already on that team", why="same_team")
    if team is None and builder is not None and not restart and canonical_name(builder) == current["agent"]:
        return _bind(store, actor, task, now, builder, reviewer, None, None, cause_id, recovery=True)
    destination = task["team"] if team is None else team
    payload = _move_payload(destination, builder, reviewer)
    return _relocate(store, actor, task, now, destination, builder, reviewer, payload, cause_id, restart=restart)


def _bind(
    store: "Store", actor: str, task: sqlite3.Row, now: float, builder: str | None, reviewer: str | None,
    team: str | None, claim_id: str | None, cause_id: int | None, *, recovery: bool = False, release: bool = False,
) -> Event:
    """Write a new builder, reviewer or team in place; a recovery reset keeps the stale claim."""
    channel = task["channel"]
    bound = task["builder"]
    assigned = task["reviewer"]
    target = task["team"]
    parked = task["state"] == "backlog"
    unstarted = task["state"] in {"ready", "backlog"}
    if builder is not None and not unstarted and not recovery and not (claim_id is not None and builder == bound):
        raise _busy(task["state"])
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
        elif not unstarted or claim is not None:
            raise _busy(task["state"])
        elif bound and roles.membership(store._db, channel, bound) != team:
            bound = None
        target = team
    changes: list[dict[str, str]] = []
    if reviewer is not None:
        assigned, change = _place(store, actor, channel, task, target, reviewer, "reviewer")
        if change is not None:
            changes.append(change)
    if builder is not None and not recovery:
        bound, change = _place(store, actor, channel, task, target, builder, "builder", release=release)
        if change is not None:
            changes.append(change)
        bound = _checked_builder(store, bound, channel, target, assigned)
    elif builder is not None:
        # A reset keeps the holder and its team; it never enrols anyone.
        bound = _checked_builder(store, builder, channel, target, assigned)
    elif bound and team is not None and claim_id is None:
        bound = _checked_builder(store, bound, channel, target, assigned)
    if bound and assigned:
        eligibility.check_reviewer(store._db, assigned, task, bound)
    if not recovery and not changes and (bound, assigned, target) == (task["builder"], task["reviewer"], task["team"]):
        raise InvalidInput("Nothing would change", why="noop_assign")
    if not parked and (builder is not None or team is not None):
        eligibility.check_files(
            store._db, channel, json.loads(task["owned_files"]),
            exclude=task["id"], reservations_only=claim_id is not None or recovery,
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
    payload: dict[str, EventValue] = {"builder": bound, "reviewer": assigned, "team": target}
    event = store._append(
        updated,
        "task.assign",
        actor,
        now,
        {**payload, **_RECOVERY_RESET} if recovery else payload,
        cause=cause_id,
        targets=roles.task_targets(store._db, updated) if team is not None else None,
    )
    if (bound, target) != (task["builder"], task["team"]):
        written = (_id_number(event.id, "e-"), task["id"])
        if not store._written or store._written[-1] != written:
            raise RuntimeError("Missing assignment event in the current write")
        store._written[-1] = (*written, True)
    for change in changes:
        _record_membership(store, updated, actor, now, change)
    return store._record_result(actor, event, cause_id)


def move(
    store: "Store", actor: str, subject: str, team: str, builder: str | None,
    reviewer: str | None, cause: str, expected: MoveSnapshot, proof: Session | None, *, restart: bool = False,
) -> Event:
    """Replace a task's team and retarget its assignment without replacing the thread.

    A stale task may stay on its team: with another builder it is handed over, and with ``restart``
    the same builder starts again from a fresh checkout. Either way the claim is retired.
    """
    if not cause:
        raise InvalidInput("A move needs a cause from this task", why="cause_required")
    _check_text(team, builder or "", reviewer or "")
    with store._thread_write(actor, subject, proof=proof) as (task, now):
        store._require_coordinator(actor, task["channel"])
        payload = _move_payload(team, builder, reviewer)
        cause_id, saved = store._cause(task, actor, "task.move", cause, payload)
        if saved is not None:
            return saved
        old = store._current_claim(task)
        previous = store_threads.last_move_id(store._db, task["id"])
        claim_id = f"c-{old['id']}" if old else None
        if MoveSnapshot(task["state"], claim_id, task["team"], previous) != expected:
            raise ClaimChanged()
        return _relocate(store, actor, task, now, team, builder, reviewer, payload, cause_id, restart=restart)


def _relocate(
    store: "Store", actor: str, task: sqlite3.Row, now: float, team: str, builder: str | None,
    reviewer: str | None, payload: dict[str, EventValue], cause_id: int | None, *, restart: bool,
) -> Event:
    """Transfer the team, retaining Backlog or retiring a stale claim with its head."""
    channel = task["channel"]
    old = store._current_claim(task)
    claim_id = f"c-{old['id']}" if old else None
    stale = _stale_claim(task, old, now)
    if restart:
        if team != task["team"]:
            raise InvalidInput("--restart keeps the team", why="restart_with_team")
        if old is not None and builder is not None and canonical_name(builder) != old["agent"]:
            raise InvalidInput("--restart is for the same builder", why="restart_same_builder")
        if not stale:
            raise InvalidTransition("Only a stale task can restart", why="restart_not_stale")
    if not ((task["state"] in {"ready", "backlog"} and old is None) or stale):
        raise InvalidTransition()
    roles.team_slot(store._db, channel, team)
    if team == task["team"]:
        if old is None:
            raise InvalidInput("Choose a different destination team", why="noop_assign")
        if restart:
            builder = old["agent"]
        elif builder is None or canonical_name(builder) == old["agent"]:
            raise InvalidInput("The task is already on that team", why="same_team")
    assigned = _reviewer(store, channel, reviewer) if reviewer is not None else task["reviewer"]
    if reviewer is not None and assigned is not None:
        eligibility.check_past_builders(store._db, assigned, task)
    bound = None
    if builder is not None:
        bound = _checked_builder(store, builder, channel, team, assigned, task=task["id"])
    elif task["builder"]:
        try:
            bound = _checked_builder(store, task["builder"], channel, team, assigned, task=task["id"])
        except (LeadCannotBuild, NotInTeam, NotAllowed):
            bound = None
    state = "backlog" if task["state"] == "backlog" else "ready"
    if state == "ready":
        eligibility.check_files(store._db, channel, json.loads(task["owned_files"]), exclude=task["id"])
    pending = store_transfer.pending_move(store, task)
    head = pending.head if pending else None
    source_claim = pending.source_claim if pending else None
    if old is not None:
        try:
            head = store_transfer.source_head(store, channel, old["worktree"])
        except ClaimChanged:
            raise ClaimChanged("The stale checkout has no readable commit", why="source_unreadable") from None
        source_claim = claim_id
        store._retire_claim(task, old, now)
    payload.update(old_team=task["team"], old_builder=task["builder"], old_reviewer=task["reviewer"],
                   builder=bound, reviewer=assigned, retired_claim=claim_id, head=head, source_claim=source_claim)
    store._db.execute(
        "UPDATE tasks SET state=?,resume_state=NULL,worktree=NULL,team=?,builder=?,reviewer=? WHERE id=?",
        (state, team, bound, assigned, task["id"]),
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
