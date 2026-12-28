"""Resolve post recipients and derive current wait duties from board records."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from functools import cache
import json
import re
import sqlite3
from typing import TYPE_CHECKING, Literal, TypedDict

from . import store_roster
from .errors import InvalidInput, NotAllowed
from .store_identity import Session

from .store_common import MAX_PAGE_SIZE, _id_number, _limit
from . import store_wake_recovery
from .store_pickup_read import TOP_PARENT_SQL, _RESOLVE_TARGETS, top_parent
from .store_records import Event
from .states import CLOSED_STATES

if TYPE_CHECKING:
    from .store import Store
    from .store_presence import PresenceActivity

MAX_SHOWN_ACTIONS = 500
WAKE_HELPERS_PER_ENTRY = 8

ROOM_MENTION = re.compile(r"(?<![\w@])@(team:[A-Za-z0-9_-]+|[A-Za-z0-9][A-Za-z0-9_-]*)", re.IGNORECASE | re.ASCII)
TASK_MENTION = re.compile(r"(?<![\w@])@([A-Za-z0-9][A-Za-z0-9_-]*)")

_ROOM_ROLES = """
SELECT lead FROM channels WHERE channel=:channel AND :roles
UNION ALL SELECT coordinator FROM teams WHERE channel=:channel AND name IN (SELECT value FROM json_each(:teams))
"""


def room_mentions(db: sqlite3.Connection, channel: str, text: Sequence[str]) -> set[str | None]:
    """Resolve explicit room officers and names for intersection with the original delivery set."""
    names: set[str] = {token.lower() for part in text for token in ROOM_MENTION.findall(part)}
    roles = bool(names.intersection({"lead", "coordinator"}))
    teams = [token[5:] for token in names if token.startswith("team:")]
    direct: set[str | None] = {token for token in names if ":" not in token and token not in ("lead", "coordinator")}
    if roles or teams:
        rows = db.execute(_ROOM_ROLES, {"channel": channel, "teams": json.dumps(teams), "roles": roles})
        direct.update(r[0] for r in rows)
    return direct


def _legacy_tokens(text: str | None, kind: str) -> str:
    pattern = ROOM_MENTION if kind == "room" else TASK_MENTION
    return json.dumps(sorted({m.lower() for m in pattern.findall(text or "")}))


def install(db: sqlite3.Connection) -> None:
    """Register the legacy tokenizer so old post eligibility is checked before LIMIT."""
    db.create_function("wait_tokens", 2, _legacy_tokens, deterministic=True)


_VISIBLE = """
visible AS MATERIALIZED (
    SELECT value AS channel FROM json_each(:channels)
    WHERE :actor='owner' OR EXISTS (
        SELECT 1 FROM team_members WHERE channel=value AND agent=:actor
    )
)
"""

_TASK_REVIEW_SOURCE = """
    FROM visible
    CROSS JOIN tasks t INDEXED BY tasks_by_channel_state ON t.channel=visible.channel AND t.state='in_review'
    CROSS JOIN events e ON e.id=t.review_request_id AND e.thread_id=t.id AND e.type='review.request'
"""
_TASK_REVIEW_OPEN = "NOT EXISTS (SELECT 1 FROM verdicts WHERE request_id=e.id)"

_TASK_REVIEW = f"""
task_review AS (
    SELECT e.id {_TASK_REVIEW_SOURCE}
    WHERE t.reviewer=:actor {{event_filter}} AND {_TASK_REVIEW_OPEN}
    ORDER BY e.id {{order}} LIMIT :size
)
"""

# Pickup uses the thread's original review request. A real reviewer change
# advances only the wake reference past any earlier delivery mark.
_WAKE_REVIEW_ITEMS = f"""
wake_review_items AS (
    SELECT coalesce((
        SELECT moved.id FROM events moved INDEXED BY events_by_thread
        WHERE moved.thread_id=t.id AND moved.id>e.id AND moved.type IN ('task.assign','review.pool')
          AND json_extract(moved.data,'$.reviewer')=t.reviewer AND t.reviewer IS NOT (
              SELECT json_extract(prior.data,'$.reviewer') FROM events prior INDEXED BY events_by_thread
              WHERE prior.thread_id=t.id AND prior.id<moved.id AND json_type(prior.data,'$.reviewer') IS NOT NULL
                AND prior.type IN ('task.create','task.assign','task.move','review.pool')
              ORDER BY prior.id DESC LIMIT 1
          )
        ORDER BY moved.id DESC LIMIT 1
    ),e.id) AS id,t.reviewer,t.channel {_TASK_REVIEW_SOURCE}
    WHERE {_TASK_REVIEW_OPEN}
)
"""

_WAKE_TASK_REVIEW = """
task_review AS (
    SELECT w.id FROM wake_review_items w WHERE w.reviewer=:actor {wake_review_filter}
    ORDER BY w.id {order} LIMIT :size
)
"""

_DOC_REVIEW = """
doc_review AS (
    SELECT e.id FROM visible
    CROSS JOIN docs d INDEXED BY docs_status ON d.channel=visible.channel AND d.status='in_review'
    CROSS JOIN events e ON e.id=d.review_request_id AND e.thread_id=d.thread_id AND e.type='doc.review.request'
    WHERE d.reviewer=:actor {event_filter} AND d.current_version=d.review_version
    ORDER BY e.id {order} LIMIT :size
)
"""

_QUESTION_TARGET = """
    CASE q.route
        WHEN 'agent' THEN q.route_name
        WHEN 'lead' THEN (SELECT lead FROM channels WHERE channel=th.channel)
        WHEN 'team' THEN (SELECT coordinator FROM teams WHERE channel=th.channel AND name=q.route_name)
    END
"""

_QUESTIONS = f"""
routed AS (
    SELECT q.ask_event_id AS id FROM questions q INDEXED BY questions_open_by_event
    CROSS JOIN threads th ON th.id=q.thread_id
    CROSS JOIN events e ON e.id=q.ask_event_id AND e.thread_id=th.id AND e.type='question.ask'
    LEFT JOIN tasks t ON t.id=th.id
    WHERE q.answer_event_id IS NULL AND q.ask_event_id>0 {{question_filter}} AND t.state IS NOT 'cancelled'
      AND th.channel IN (SELECT channel FROM visible)
      AND :actor={_QUESTION_TARGET}
    ORDER BY q.ask_event_id {{order}} LIMIT :size
)
"""

_VERDICT_STATES = "('building','fixing','stale','blocked_owner','passed_review','ready')"
_VERDICTS = """
building AS (
    SELECT t.id,t.review_request_id FROM visible
    CROSS JOIN tasks t INDEXED BY tasks_by_channel_state ON t.channel=visible.channel
    WHERE t.state IN ('building','fixing','stale','blocked_owner','passed_review')
      AND t.builder=:actor AND t.review_request_id IS NOT NULL
    UNION ALL
    SELECT t.id,t.review_request_id FROM tasks t INDEXED BY tasks_ready
    WHERE t.state='ready' AND t.builder=:actor AND t.channel IN (SELECT channel FROM visible)
      AND t.review_request_id IS NOT NULL
),
current_verdict AS (
    SELECT v.event_id AS id FROM building b
    CROSS JOIN verdicts v ON v.request_id=b.review_request_id
    CROSS JOIN events e ON e.id=v.event_id AND e.thread_id=b.id AND e.type='verdict'
    WHERE NOT EXISTS (SELECT 1 FROM inbox WHERE agent=:actor AND event_id=v.event_id AND acked_at IS NOT NULL) {verdict_filter}
    ORDER BY v.event_id {order} LIMIT :size
)
"""

_STALE = """
stale_claims AS MATERIALIZED (
    SELECT (
        SELECT e.id FROM events e INDEXED BY events_by_thread
        WHERE e.thread_id=t.id AND e.type IN ('claim.stale','state.stale') AND json_extract(e.data,'$.claim_id')='c-'||c.id
        ORDER BY e.id DESC LIMIT 1
    ) AS id FROM visible
    CROSS JOIN tasks t INDEXED BY tasks_by_channel_state ON visible.channel=t.channel AND t.state='stale'
    CROSS JOIN claims c INDEXED BY claims_current ON c.task_id=t.id AND c.superseded=0
    WHERE c.agent=:actor
),
stale AS (SELECT id FROM stale_claims WHERE id IS NOT NULL {stale_filter} ORDER BY id {order} LIMIT :size)
"""

# Review and question duties survive a pickup receipt. Resolve them directly
# above. W2's resolver handles assignments, decisions and any additional slot.
_PICKUPS = (
    """
open_targets AS (
    WITH selected AS (
        SELECT p.request_id,p.thread_id,p.kind,p.slot,p.key,p.target,th.channel
        FROM pickups p INDEXED BY pickups_one_open
        CROSS JOIN threads th ON th.id=p.thread_id
        CROSS JOIN events e ON e.id=p.request_id AND e.thread_id=th.id
        WHERE p.closed_at IS NULL AND p.paused_at IS NULL AND p.request_id>0 {pickup_filter}
          AND (p.kind IN ('decision','assignment') OR p.slot>0)
          AND e.type NOT IN ('pickup.nudge','pickup') AND th.channel IN (SELECT channel FROM visible)
    )
"""
    + _RESOLVE_TARGETS
    + """
),
duties AS (
    SELECT DISTINCT request_id AS id FROM open_targets WHERE current_target=:actor
    ORDER BY request_id {order} LIMIT :size
)
"""
)

_ADDRESSED = """
CASE
    WHEN json_type(e.data,'$.mentions')='array'
        THEN EXISTS (SELECT 1 FROM json_each(e.data,'$.mentions') WHERE value=:actor)
    WHEN json_type(e.data,'$.mentions') IS NULL AND instr(json_extract(e.data,'$.text'),'@') THEN EXISTS (
        SELECT 1 FROM json_each(wait_tokens(json_extract(e.data,'$.text'),th.kind))
        WHERE CASE
            WHEN value='coordinator' OR (th.kind='room' AND value='lead') THEN (SELECT lead FROM channels WHERE channel=th.channel)
            WHEN instr(value,':')>0 THEN (
                SELECT coordinator FROM teams WHERE channel=th.channel AND name=substr(value,instr(value,':')+1)
            )
            ELSE value END = :actor
    )
    ELSE 0
END
"""
_LOST_CLAIM = """
    EXISTS (SELECT 1 FROM claims c WHERE c.id=CAST(substr(json_extract(e.data,'$.claim_id'),3) AS INTEGER)
        AND json_extract(e.data,'$.claim_id')='c-'||c.id AND c.agent=:actor AND c.task_id=th.id)
"""

# Only posts addressed while parked may cross the Backlog notification boundary.
_BACKLOG_DELIVERY = """
(
    NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id=th.id AND t.state='backlog')
    OR (e.type='post' AND e.state='backlog'
        AND json_type(e.data,'$.mentions')='array'
        AND EXISTS (SELECT 1 FROM json_each(e.data,'$.mentions') WHERE value=:actor))
)
"""

_NOTICES = """
notices AS (
    SELECT i.event_id AS id FROM inbox i INDEXED BY {notice_index}
    CROSS JOIN events e ON e.id=i.event_id
    CROSS JOIN threads th ON th.id=e.thread_id
    WHERE i.agent=:actor AND i.acked_at IS NULL {candidate} {notice_filter}
      AND th.channel IN (SELECT channel FROM visible)
      AND {backlog_delivery}
      AND ({match})
    ORDER BY i.event_id {order} LIMIT :size
)
"""

_LEGACY_NOTICES = f"""
    e.type IN ('claim.lost','post') AND CASE WHEN e.type='claim.lost' THEN {_LOST_CLAIM}
    ELSE e.author IS NOT :actor AND {_ADDRESSED}
       AND NOT EXISTS (
           SELECT 1 FROM events reply INDEXED BY thread_posters
           WHERE reply.thread_id=th.id AND reply.author=:actor AND reply.id>e.id
             AND reply.type IN ('task.create','post') AND reply.type='post')
    END
"""

_DIRECTED_NOTICES = f"""
    e.type='claim.lost' AND {_LOST_CLAIM}
    OR e.type='post' AND e.author IS NOT :actor AND json_type(e.data,'$.mentions')='array'
       AND EXISTS (SELECT 1 FROM json_each(e.data,'$.mentions') WHERE value=:actor)
    OR e.type='question.answer' AND e.author IS NOT :actor AND EXISTS (
        SELECT 1 FROM questions q WHERE q.id=CAST(substr(json_extract(e.data,'$.question_id'),3) AS INTEGER)
          AND q.thread_id=e.thread_id AND q.answer_event_id=e.id AND q.asker=:actor)
    OR EXISTS (
        SELECT 1 FROM parent_copies pc
        JOIN agents child ON child.name=pc.for_agent AND {{parent_match}}
        JOIN team_members member ON member.channel=th.channel AND member.agent=child.name
        WHERE pc.parent=:actor AND pc.event_id=e.id)
    OR e.type='pickup.nudge' AND EXISTS (
        SELECT 1 FROM agents child JOIN team_members member ON member.channel=th.channel AND member.agent=child.name
        WHERE child.name=json_extract(e.data,'$.target') AND child.joined_by=:actor)
"""

# A result (an answer or a verdict) leaves the parent's list when the parent acknowledges its own copy
# or the task closes. A request leaves only when the helper is done with it or it is reassigned.
_CLOSED = "('" + "','".join(CLOSED_STATES) + "')"
_PARENT_HELPERS = """
parent_helpers AS MATERIALIZED (
    SELECT candidate.agent,w.channel FROM wake_targets w
    CROSS JOIN sessions s ON s.name=w.agent AND s.handle=w.session_handle AND s.ended_at IS NULL
    CROSS JOIN team_members parent ON parent.agent=w.agent AND parent.channel=w.channel
    CROSS JOIN team_members candidate INDEXED BY team_members_by_team
        ON candidate.channel=parent.channel AND candidate.team=parent.team
    WHERE :include_parent_duties AND w.agent=:actor AND w.generation>0 AND w.state='verified' AND candidate.agent<>:actor
      AND w.channel IN (SELECT channel FROM visible)
      AND NOT EXISTS (SELECT 1 FROM wake_targets pref WHERE pref.agent=candidate.agent AND pref.method='none')
      AND :actor=({top_parent})
),
"""
_PARENT_VERDICTS = f"""
    SELECT e.id,t.builder,t.channel FROM visible
    CROSS JOIN tasks t INDEXED BY tasks_by_channel_state ON t.channel=visible.channel
    CROSS JOIN verdicts v ON v.request_id=t.review_request_id
    CROSS JOIN events e ON e.id=v.event_id AND e.thread_id=t.id AND e.type='verdict'
    WHERE t.state IN {_VERDICT_STATES} {{event_filter}}
      AND NOT EXISTS (SELECT 1 FROM inbox i WHERE i.agent=t.builder AND i.event_id=e.id AND i.acked_at IS NOT NULL)
"""
_PARENT_ANSWERS = f"""
    SELECT e.id,h.agent,h.channel FROM {{answer_source}}
    CROSS JOIN threads th ON th.id=e.thread_id AND th.channel=h.channel
    CROSS JOIN questions q ON q.id=CAST(substr(json_extract(e.data,'$.question_id'),3) AS INTEGER)
                          AND q.thread_id=th.id AND q.answer_event_id=e.id AND q.asker=h.agent
    LEFT JOIN tasks t ON t.id=th.id
    WHERE e.type='question.answer' AND e.author IS NOT h.agent AND (t.state IS NULL OR t.state NOT IN {_CLOSED}) {{answer_filter}}
"""
_PARENT_OPEN = """
parent_duties AS (
    SELECT c.id,c.helper FROM parent_candidates c JOIN parent_helpers h ON h.agent=c.helper AND h.channel=c.channel
    CROSS JOIN events e ON e.id=c.id
    WHERE e.author IS NOT :actor AND e.type NOT IN ('post','pickup.nudge')
      AND NOT (e.type IN ('question.answer','verdict') AND EXISTS (
          SELECT 1 FROM inbox own WHERE own.agent=:actor AND own.event_id=e.id AND own.acked_at IS NOT NULL))
)
"""
_PARENT_DUTIES = _PARENT_HELPERS + f"""parent_candidates(id, helper, channel) AS (
    SELECT request_id,current_target,channel FROM open_targets
    UNION ALL
    SELECT e.id,{_QUESTION_TARGET},th.channel
    FROM questions q INDEXED BY questions_open_by_event
    CROSS JOIN threads th ON th.id=q.thread_id
    CROSS JOIN events e ON e.id=q.ask_event_id AND e.thread_id=th.id AND e.type='question.ask'
    LEFT JOIN tasks t ON t.id=th.id
    WHERE q.answer_event_id IS NULL AND q.ask_event_id>0 AND t.state IS NOT 'cancelled' {{question_filter}}
      AND th.channel IN (SELECT channel FROM visible)
    UNION ALL
    SELECT w.id,w.reviewer,w.channel FROM wake_review_items w WHERE w.reviewer IS NOT NULL {{wake_review_filter}}
    UNION ALL
    SELECT e.id,d.reviewer,d.channel FROM visible
    CROSS JOIN docs d INDEXED BY docs_status ON d.channel=visible.channel AND d.status='in_review'
    CROSS JOIN events e ON e.id=d.review_request_id AND e.thread_id=d.thread_id AND e.type='doc.review.request'
    WHERE d.current_version=d.review_version {{event_filter}}
    UNION ALL
""" + _PARENT_VERDICTS + "    UNION ALL" + _PARENT_ANSWERS + ")," + _PARENT_OPEN
# Read a helper's unread entries, or start from one task's events when only that task is wanted.
_ANSWERS_BY_HELPER = """parent_helpers h
    CROSS JOIN inbox i INDEXED BY inbox_unacked ON i.agent=h.agent AND i.acked_at IS NULL
    CROSS JOIN events e ON e.id=i.event_id"""
_ANSWERS_BY_TASK = """events e INDEXED BY events_by_thread
    CROSS JOIN inbox i INDEXED BY inbox_recipients ON i.event_id=e.id AND i.acked_at IS NULL
    CROSS JOIN parent_helpers h ON h.agent=i.agent"""

_PARENT_TOP = TOP_PARENT_SQL.format(helper="candidate.agent", channel="w.channel")

_PENDING_TEMPLATE = (
    "WITH "
    + ",\n".join((_VISIBLE, "{task_review}", _DOC_REVIEW, _QUESTIONS, _VERDICTS, _STALE, _PICKUPS, _NOTICES))
    + """
    {parent_ctes}
    SELECT id FROM task_review UNION SELECT id FROM doc_review
    UNION SELECT id FROM routed UNION SELECT id FROM current_verdict
    UNION SELECT id FROM stale UNION SELECT id FROM duties UNION SELECT id FROM notices
    {lead_verdicts} {parent_ids}
    {page}
"""
)


def _pending_query(predicate: str = "", *, directed: bool = False, wake: bool = False, newest: bool = False) -> str:
    """Apply a fixed id predicate before each duty source's ordering and limit."""
    def restrict(column: str) -> str:
        return f"AND {column} {predicate}" if predicate else ""

    order = "DESC" if newest else "ASC"
    parent_match = "0" if wake else "child.joined_by=:actor"
    notices = _DIRECTED_NOTICES.format(parent_match=parent_match) if directed else _LEGACY_NOTICES
    if wake:
        notices = f"e.type NOT IN ('post','pickup.nudge') AND ({notices})"
    lead_verdicts = f"""
        UNION SELECT id FROM (
            SELECT i.event_id AS id FROM inbox i CROSS JOIN events e ON e.id=i.event_id
            CROSS JOIN tasks t ON t.id=e.thread_id CROSS JOIN channels c ON c.channel=t.channel
            CROSS JOIN verdicts v ON v.event_id=e.id AND v.request_id=t.review_request_id
            WHERE i.agent=:actor AND i.acked_at IS NULL AND e.type='verdict' AND c.lead=:actor
              AND c.channel IN (SELECT channel FROM visible) AND t.state IN {_VERDICT_STATES}
              {restrict('i.event_id')}
            ORDER BY i.event_id {order} LIMIT :size
        )
    """ if wake else ""
    parent_ctes = ", " + _PARENT_DUTIES.format(top_parent=_PARENT_TOP, event_filter=restrict("e.id"),
                                              answer_source=_ANSWERS_BY_HELPER, answer_filter=restrict("i.event_id"),
                                              question_filter=restrict("q.ask_event_id"),
                                              wake_review_filter=restrict("w.id")) if wake else ""
    task_review = (_WAKE_REVIEW_ITEMS + ", " + _WAKE_TASK_REVIEW).format(
        order=order, wake_review_filter=restrict("w.id"),
    ) if wake else _TASK_REVIEW.format(order=order, event_filter=restrict("e.id"))
    return _PENDING_TEMPLATE.format(
        lead_verdicts=lead_verdicts, parent_ctes=parent_ctes, order=order, task_review=task_review,
        parent_ids=f"UNION SELECT id FROM (SELECT DISTINCT id FROM parent_duties ORDER BY id {order} LIMIT :size)" if wake else "",
        page="" if newest else "ORDER BY id LIMIT :size",
        event_filter=restrict("e.id"), question_filter=restrict("q.ask_event_id"),
        verdict_filter=restrict("v.event_id"), stale_filter=restrict("id"),
        pickup_filter=restrict("p.request_id"), notice_filter=restrict("i.event_id"),
        notice_index="inbox_directed_unacked" if directed else "inbox_unacked",
        candidate="AND i.directed_candidate=1" if directed else "",
        match=notices, backlog_delivery=_BACKLOG_DELIVERY,
    )


_PENDING = _pending_query()
_REPORTED = _pending_query("IN (SELECT value FROM json_each(:reports))")
_COUNT_AFTER = "SELECT count(*) FROM (" + _pending_query("> :after") + ")"
_WAKE_RANGE = _pending_query("BETWEEN :first AND :through", directed=True, wake=True)
_WAKE_COUNT = "SELECT count(*) FROM (" + _WAKE_RANGE + ")"
_WAKE_PAGE = _pending_query("> :after", directed=True, wake=True)
_WAKE_LISTED = _pending_query("IN (SELECT value FROM json_each(:ids))", directed=True, wake=True)
_WAKE_LATEST = "SELECT max(id) FROM (" + _pending_query("> :after", directed=True, wake=True, newest=True) + ")"
_PARENT_PAGE_META = (
    "WITH " + ",\n".join((_VISIBLE, _WAKE_REVIEW_ITEMS,
                         _PICKUPS.format(order="ASC", pickup_filter="AND p.request_id IN (SELECT value FROM json_each(:ids))"),
                         _PARENT_DUTIES.format(top_parent=_PARENT_TOP, event_filter="AND e.id IN (SELECT value FROM json_each(:ids))",
                                              answer_source=_ANSWERS_BY_HELPER,
                                              answer_filter="AND i.event_id IN (SELECT value FROM json_each(:ids))",
                                              question_filter="AND q.ask_event_id IN (SELECT value FROM json_each(:ids))",
                                              wake_review_filter="AND w.id IN (SELECT value FROM json_each(:ids))")))
    + """
    , helpers AS (
        SELECT DISTINCT p.id,p.helper,
               NOT EXISTS (SELECT 1 FROM sessions s WHERE s.name=p.helper AND s.ended_at IS NULL) AS unavailable
        FROM parent_duties p
    ), ranked AS (
        SELECT id,helper,unavailable,
               row_number() OVER (PARTITION BY id ORDER BY unavailable DESC,helper) AS position,
               count(*) OVER (PARTITION BY id) AS total
        FROM helpers
    )
    SELECT id,helper,unavailable,max(0,total-:helper_limit) AS more
    FROM ranked WHERE position<=:helper_limit ORDER BY id,position
    """
)


@cache
def _result_receipts(answers: bool, verdicts: bool, one_task: bool) -> str:
    """Build the insert for the wanted kinds of result, seeking one task's rows when only it is wanted."""
    branches = [sql for wanted, sql in ((verdicts, _PARENT_VERDICTS), (answers, _PARENT_ANSWERS)) if wanted]
    parts = (_VISIBLE, _PARENT_HELPERS + "parent_candidates(id, helper, channel) AS (" + "    UNION ALL".join(branches) + ")", _PARENT_OPEN)
    return ("WITH " + ",\n".join(parts)).format(
        top_parent=_PARENT_TOP,
        event_filter="AND t.id=:task" if one_task else "",
        answer_source=_ANSWERS_BY_TASK if one_task else _ANSWERS_BY_HELPER,
        answer_filter="AND e.thread_id=:task AND t.id=:task" if one_task else "",
    ) + """
    INSERT INTO inbox(agent,event_id,handover)
    SELECT DISTINCT :actor,d.id,1 FROM parent_duties d
    WHERE NOT EXISTS(SELECT 1 FROM inbox own WHERE own.agent=:actor AND own.event_id=d.id)
    """


_DIRECTED_PENDING = _pending_query(directed=True)
_DIRECTED_REPORTED = _pending_query("IN (SELECT value FROM json_each(:reports))", directed=True)
_DIRECTED_COUNT_AFTER = "SELECT count(*) FROM (" + _pending_query("> :after", directed=True) + ")"


def _params(store: "Store", actor: str, channel_ids: Sequence[str] | None, limit: int) -> dict[str, str | int]:
    channels = set(store._agent(actor).channels)
    if channel_ids is not None:
        channels.intersection_update(channel_ids)
    return {"actor": actor, "channels": json.dumps(sorted(channels)), "size": _limit(limit), "include_answered": 0}


def _actions(db: sqlite3.Connection, params: dict[str, str | int], *, directed: bool = False) -> list[int]:
    if params["channels"] == "[]":
        return []
    return [row[0] for row in db.execute(_DIRECTED_PENDING if directed else _PENDING, params)]


def codex_outstanding_ranges(
    db: sqlite3.Connection, agent: str, generation: int, channel: str, through: int, *,
    missed_by: float,
) -> list[sqlite3.Row]:
    """Find pending queue submissions that still cover at least one actionable event."""
    return db.execute(
        f"""WITH owed AS ({_WAKE_RANGE}), ranges AS (
              SELECT a.*, coalesce(max(event_id) OVER (
                ORDER BY id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),0) AS previous
              FROM wake_dispatch_attempts a WHERE a.agent=:actor AND a.generation=:generation
                  AND a.state IN ('sent','uncertain','needs_permission'))
            SELECT r.id,r.event_id,r.native_item_id,e.thread_id,coalesce(t.state,'') AS state
            FROM ranges r JOIN events e ON e.id=r.event_id LEFT JOIN tasks t ON t.id=e.thread_id
            WHERE r.at<=:missed AND r.coordinator_notice_id IS NULL
                AND EXISTS (SELECT 1 FROM owed WHERE owed.id>r.previous AND owed.id<=r.event_id
                    AND NOT EXISTS (SELECT 1 FROM pickups p WHERE p.request_id=owed.id AND p.closed_reason='picked'
                        AND p.closed_at>=r.at AND (p.target=:actor OR :actor=({TOP_PARENT_SQL.format(helper="p.target", channel=":channel")}))))
            ORDER BY r.id DESC LIMIT 32""",
        {"actor": agent, "generation": generation, "channels": json.dumps([channel]), "channel": channel, "size": -1,
         "first": 1, "through": through, "include_answered": 0, "include_parent_duties": 1, "missed": missed_by},
    ).fetchall()


def wake_duty_count(db: sqlite3.Connection, actor: str, channel: str, *, after: int, through: int) -> int:
    """Count distinct wake duties in this channel above the receipt and through the dispatch mark."""
    if after >= through:
        return 0
    params = {"actor": actor, "channels": json.dumps([channel]), "size": -1, "include_answered": 0, "include_parent_duties": 1,
              "first": after + 1, "through": through}
    return int(db.execute(_WAKE_COUNT, params).fetchone()[0])


def ack_progress(db: sqlite3.Connection, actor: str, now: float) -> None:
    """Recheck active reminders owned by the acknowledging actor or its bound top parent."""
    anyone_waiting = db.execute(
        """SELECT EXISTS (SELECT 1 FROM wake_reminders INDEXED BY wake_reminders_active
                          WHERE state IN ('queued','sent'))
               OR EXISTS (SELECT 1 FROM wake_dispatch WHERE state='sent')""",
    ).fetchone()[0]
    if not anyone_waiting:
        return
    owners: list[tuple[str, str | None]] = [(actor, None)]
    helper = db.execute("SELECT channels FROM agents WHERE name=? AND joined_by IS NOT NULL", (actor,)).fetchone()
    if helper:
        for channel in json.loads(helper[0]):
            parent = top_parent(db, channel, actor)
            if parent:
                owners.append((parent, channel))
    for agent, inherited_channel in owners:
        row = db.execute(
            """SELECT w.generation,w.channel,w.method
               FROM wake_targets w JOIN wake_dispatch d USING(agent,generation)
               LEFT JOIN wake_reminders r INDEXED BY wake_reminders_active ON r.agent=w.agent
                 AND r.generation=w.generation AND r.state IN ('queued','sent')
               WHERE w.agent=? AND w.state='verified' AND w.expires_at>?
                 AND (r.id IS NOT NULL OR d.state='sent')""", (agent, now),
        ).fetchone()
        if row is None or (inherited_channel is not None and inherited_channel != row["channel"]):
            continue
        store_wake_recovery.note_progress(db, agent, row["generation"], row["channel"], row["method"], now)


def recovery_counts(
    db: sqlite3.Connection, actor: str, channel: str, through: int, hold_since: float
) -> tuple[int, int, int, float | None]:
    """Count still-open, eligible and oldest covered work from the authoritative duty projection."""
    row = db.execute(
        f"""WITH owed AS ({_WAKE_RANGE}), current AS (
                SELECT owed.id,e.created_at,NOT EXISTS (
                    SELECT 1 FROM pickups p WHERE p.request_id=owed.id AND p.target=:actor
                    AND p.closed_reason='picked' AND p.closed_at>:hold_since
                ) AND NOT EXISTS (SELECT 1 FROM wake_dispatch_pauses w WHERE w.thread_id=e.thread_id
                    AND w.agent_low=min(e.author,:actor) AND w.agent_high=max(e.author,:actor)
                    AND w.paused_at IS NOT NULL) AS eligible FROM owed JOIN events e ON e.id=owed.id)
            SELECT count(*),coalesce(sum(eligible),0),coalesce((
                SELECT max(id) FROM (SELECT id FROM current WHERE eligible ORDER BY id LIMIT 200)
            ),0),
                   min(created_at) FROM current""",
        {
            "actor": actor,
            "channels": json.dumps([channel]),
            "size": -1,
            "include_answered": 0,
            "include_parent_duties": 1,
            "first": 1,
            "through": through,
            "hold_since": hold_since,
        },
    ).fetchone()
    return int(row[0]), int(row[1]), int(row[2]), row[3]


def wake_duty_ids(
    db: sqlite3.Connection, actor: str, channel: str, *, after: int, limit: int, include_parent_duties: bool = True,
) -> list[int]:
    """Read a bounded page of current wake duties without registering or acknowledging a listener."""
    params = {"actor": actor, "channels": json.dumps([channel]), "size": _limit(limit),
              "after": after, "include_answered": 0, "include_parent_duties": int(include_parent_duties)}
    return [row[0] for row in db.execute(_WAKE_PAGE, params)]


def own_wake_duties(db: sqlite3.Connection, actor: str, channel: str, event_ids: Sequence[int]) -> set[int]:
    """Pick the listed events the actor owes itself, leaving out those listed only for its helpers."""
    params = {"actor": actor, "channels": json.dumps([channel]), "size": len(event_ids), "ids": json.dumps(list(event_ids)),
              "include_answered": 0, "include_parent_duties": 0}
    return {row[0] for row in db.execute(_WAKE_LISTED, params)}


def wake_duty_latest(db: sqlite3.Connection, actor: str, channel: str, *, after: int) -> int | None:
    """Return the newest current wake duty above the mark in one projection query."""
    params = {"actor": actor, "channels": json.dumps([channel]), "size": 1, "include_answered": 0,
              "after": after, "include_parent_duties": 1}
    latest = db.execute(_WAKE_LATEST, params).fetchone()[0]
    return int(latest) if latest is not None else None


class WakeHelperDuty(TypedDict):
    """The public helper identity and session availability for an open duty."""

    agent: str
    helper_unavailable: bool


class WakeHelperDuties(TypedDict):
    """A bounded helper list and omitted count for one event."""

    helper_duties: list[WakeHelperDuty]
    helper_duties_more: int


def wake_parent_duties(
    db: sqlite3.Connection, actor: str, channel: str, event_ids: Sequence[int],
) -> dict[int, WakeHelperDuties]:
    """Label open helper duties on a verified parent's page, including helpers with an ended session."""
    if len(event_ids) > MAX_PAGE_SIZE:
        raise InvalidInput()
    if not event_ids:
        return {}
    labels: dict[int, WakeHelperDuties] = {}
    params = {"actor": actor, "channels": json.dumps([channel]), "ids": json.dumps(list(event_ids)),
              "size": len(event_ids), "include_answered": 0, "include_parent_duties": 1,
              "helper_limit": WAKE_HELPERS_PER_ENTRY}
    for row in db.execute(_PARENT_PAGE_META, params):
        summary = labels.setdefault(row["id"], {"helper_duties": [], "helper_duties_more": row["more"]})
        summary["helper_duties"].append({"agent": row["helper"], "helper_unavailable": bool(row["unavailable"])})
    return labels


def add_result_receipts(
    db: sqlite3.Connection, actor: str, channel: str, *, types: Collection[str] | None, task: int | None,
) -> None:
    """Add a verified parent's missing inbox entries for its helpers' listed answers and verdicts.

    ``types`` holds stored event types, at least one of them a result, and ``task`` one task number.
    Either narrows the rows read.
    """
    answers, verdicts = (types is None or kind in types for kind in ("question.answer", "verdict"))
    db.execute(_result_receipts(answers, verdicts, task is not None), {
        "actor": actor, "channels": json.dumps([channel]), "include_parent_duties": 1, "task": task,
    })


def add_receipts(db: sqlite3.Connection, actor: str, ids: Collection[int]) -> int:
    """Add missing inbox entries for listed events and count them, leaving each event's original recipients unchanged."""
    if not ids:
        return 0
    return db.execute(_RECEIPTS, {"actor": actor, "ids": json.dumps(sorted(ids))}).rowcount


def pending_actions(store: "Store", actor: str, channel_ids: Sequence[str] | None = None, limit: int = MAX_PAGE_SIZE) -> list[Event]:
    """Return the oldest outstanding duties in the caller's current membership, optionally narrowed."""
    store.expire_due()
    return pending_snapshot(store, actor, channel_ids, limit)


def pending_snapshot(store: "Store", actor: str, channel_ids: Sequence[str] | None = None, limit: int = MAX_PAGE_SIZE) -> list[Event]:
    """Read the pending projection without expiring claims or writing inbox state."""
    with store._read():
        params = _params(store, actor, channel_ids, limit)
        return store._events(_actions(store._db, params))


def _count_after(db: sqlite3.Connection, params: dict[str, str | int], last: int, *, directed: bool = False) -> int:
    (total,) = db.execute(_DIRECTED_COUNT_AFTER if directed else _COUNT_AFTER, {**params, "size": -1, "after": last}).fetchone()
    return int(total)


def pending_count(store: "Store", session: Session) -> int:
    """Count pending actions for the authenticated window."""
    store.expire_due()
    with store._read():
        actor = store.authenticate(session).name
        return _count_after(store._db, _params(store, actor, None, MAX_PAGE_SIZE), 0)


def timeout_status(store: "Store", session: Session) -> tuple[int, str | None]:
    """Read a terminal timeout without delivering any actions or roster notices."""
    store.expire_due()
    with store._read() as now:
        actor = store.authenticate(session).name
        params = _params(store, actor, None, MAX_PAGE_SIZE)
        roster = store_roster.read(store._db, actor, str(params["channels"]), now=now, terminal=True)
        return _count_after(store._db, params, 0), roster.waiting_for


@dataclass(frozen=True, slots=True)
class Delivery:
    """An immutable thread entry classified at the instant of delivery."""

    event: Event
    delivery: Literal["action", "info"]


_INFO = (
    "WITH "
    + _VISIBLE
    + """
SELECT i.event_id FROM inbox i INDEXED BY inbox_unacked
CROSS JOIN events e ON e.id=i.event_id CROSS JOIN threads th ON th.id=e.thread_id
WHERE i.agent=:actor AND i.acked_at IS NULL AND th.channel IN (SELECT channel FROM visible)
AND """ + _BACKLOG_DELIVERY + """
AND i.event_id NOT IN (SELECT value FROM json_each(:ids))
ORDER BY i.event_id LIMIT :remaining
"""
)

_RECEIPTS = """
INSERT INTO inbox(agent,event_id,handover)
SELECT :actor,value,1 FROM json_each(:ids)
WHERE NOT EXISTS(SELECT 1 FROM inbox WHERE agent=:actor AND event_id=value)
"""

_ACK = """
UPDATE inbox SET acked_at=:now WHERE agent=:actor
AND event_id IN (SELECT value FROM json_each(:ids)) AND acked_at IS NULL
"""


@dataclass(slots=True)
class ClassifiedPage:
    entries: list[Delivery]
    reported: list[str]
    pending_count: int | None
    roster: store_roster.WaitRoster = store_roster.EMPTY


def select_actions(
    db: sqlite3.Connection, params: dict[str, str | int], hidden: set[int], reported_ids: set[int],
    *, show_once: bool, directed: bool = False,
) -> tuple[list[int], list[int], set[int], int | None]:
    """Read a bounded pending prefix, visible actions, confirmed reports and optional backlog size."""
    # Read past the hidden ids so they cannot crowd newer duties off the page.
    size = int(params["size"])
    probe_limit = size + len(hidden) + int(show_once)
    pending = _actions(db, {**params, "size": probe_limit}, directed=directed)
    reported = reported_ids.intersection(pending)
    total = len(pending) if show_once else None
    if len(pending) == probe_limit:
        # Even if every hidden id matched, this snapshot returns a full page.
        # Restrict both follow-up queries to ids outside the bounded prefix.
        last = pending[-1]
        if show_once:
            total = len(pending) + _count_after(db, params, last, directed=directed)
        distant = [number for number in reported_ids if number > last]
        if distant:
            bindings = {**params, "size": len(distant), "reports": json.dumps(distant)}
            reported.update(row[0] for row in db.execute(_DIRECTED_REPORTED if directed else _REPORTED, bindings))
    actions = [number for number in pending if number not in hidden][:size]
    return pending, actions, reported, total


def classified_page(
    store: "Store", actor: str, *, needs_me: bool = False, limit: int = MAX_PAGE_SIZE, proof: Session | None = None,
    shown: Collection[str] = (), reports: Collection[str] = (), show_once: bool = False,
    shown_builders: store_roster.BuilderReceipts | None = None, activity: "Callable[[], PresenceActivity] | None" = None,
) -> ClassifiedPage:
    """Select duties and consume only the informational tail of this page atomically.

    Action ids in ``shown`` were already returned to the caller's window and are left
    out of the page. They stay pending: they are never delivered or acked as info.
    Legacy reports are checked against the same snapshot. An opted-in caller gets
    the pending total for its response.
    """
    if len(shown) > MAX_SHOWN_ACTIONS or len(reports) > MAX_PAGE_SIZE:
        raise InvalidInput("Too many shown actions")
    reported_ids = {_id_number(event_id, "e-") for event_id in reports}
    hidden = reported_ids.union(_id_number(event_id, "e-") for event_id in shown)
    store.expire_due()
    with store._write() as now:
        if proof is not None and store.authenticate(proof).name != actor:
            raise NotAllowed()
        params = _params(store, actor, None, limit)
        size = int(params["size"])
        db = store._db
        pending, actions, reported, total = select_actions(db, params, hidden, reported_ids, show_once=show_once)
        remaining = size - len(actions)
        info = []
        if remaining and not needs_me:
            params.update(ids=json.dumps(pending), remaining=remaining)
            info = [r[0] for r in db.execute(_INFO, params)]
        events = store._events(actions + info)
        # A successor can acknowledge the current verdict without changing its original recipients.
        verdicts = [number for number, event in zip(actions, events, strict=False) if event.type == "verdict"]
        add_receipts(db, actor, verdicts)
        if info:
            db.execute(_ACK, {"actor": actor, "ids": json.dumps(info), "now": now})
        entries = [Delivery(event, "action" if i < len(actions) else "info") for i, event in enumerate(events)]
        roster = store_roster.EMPTY
        if show_once:
            roster = store_roster.read(db, actor, str(params["channels"]), now=now, receipts=shown_builders, activity=activity)
    if shown_builders is not None:
        # Advance only after committing any invalidations in the temporary table.
        shown_builders.checked_through = max(shown_builders.checked_through, roster.through)
    return ClassifiedPage(entries, [f"e-{n}" for n in sorted(reported)], total, roster)


def wait_page(
    store: "Store", actor: str, *, needs_me: bool = False, limit: int = MAX_PAGE_SIZE, proof: Session | None = None,
    shown: Collection[str] = (),
) -> list[Delivery]:
    """Return the classified deliveries for callers using the list interface."""
    if len(shown) > MAX_PAGE_SIZE:
        raise InvalidInput("Too many shown actions")
    return store.classified_page(actor, needs_me=needs_me, limit=limit, proof=proof, shown=shown).entries
