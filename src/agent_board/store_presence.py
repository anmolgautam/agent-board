"""Channel-scoped, read-only projections of persisted board presence."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from heapq import nsmallest
import json
import sqlite3
from typing import Literal

from . import store_actions, store_archive, store_pickup
from .board_policy import BoardPolicyContext, resolve_board_policy
from .errors import NotAllowed
from .presence import (
    NOT_LISTENING_AFTER_SECONDS, SeenObservation, WaitEpisode, WaitTicket, idle_without_wait, status, waiting_since,
)
from .states import closed_states_json
from .store_common import MAX_PAGE_SIZE, _limit
from .store_identity import canonical_name
from .store_pickup_read import _RESOLVE_TARGETS
from .store_records import PickupRow
from .store_roles import membership
from .store_threads import AllBoards, BoardScope, scoped_channels

_OWNER_PAGE_SIZE = 30
_CLAIM_LIMIT = 5
_REVIEW_LIMIT = 5
_UNREAD_LIMIT = 50
_UNREAD_MATCH_LIMIT = 500
_ALERT_LIMIT = 5


@dataclass(frozen=True, slots=True)
class ClaimPresence:
    """One current claim and its visible task state."""

    claim: str
    task: str
    title: str
    state: str
    lease_until: float | None


@dataclass(frozen=True, slots=True)
class ReviewOwed:
    """A current review request and its bounded pickup evidence."""

    task: str
    request_event: str
    picked_up: bool | None = None


@dataclass(frozen=True, slots=True)
class UnreadPresence:
    """Bounded unread detail for one member in the requested channel."""

    count: int
    capped: bool
    oldest_event: str | None
    oldest_at: float | None


@dataclass(frozen=True, slots=True)
class PickupPresence:
    """One member's open pickup evidence from the channel window."""

    source: str = "unknown"
    open: int = 0
    oldest_request: str | None = None
    oldest_waited_s: int | None = None
    capped: bool = False


NotListeningReason = Literal["action", "inbox_backlog"]


@dataclass(frozen=True, slots=True)
class NotListening:
    """A live agent with pending actions that has had no open wait for the threshold.

    Helpers are flagged like any agent; AgentPresence.helper_of names the parent.
    reason "action" points at the oldest pending action. "inbox_backlog" means the
    bounded inbox scan reached its cap with no action found in this channel; it points
    at the oldest unacked event scanned there and its age is the window's idle time.
    """

    idle_seconds: int
    oldest_event: str
    oldest_task: str | None
    oldest_at: float
    reason: NotListeningReason = "action"


@dataclass(frozen=True, slots=True)
class NotListeningAgent:
    """One entry of a channel's bounded not-listening list, independent of roster paging."""

    name: str
    alert: NotListening


@dataclass(frozen=True, slots=True)
class AgentPresence:
    """A member's channel roles, persisted status and bounded open work."""

    name: str
    kind: str
    team: str
    roles: tuple[str, ...]
    helper_of: str | None
    session: str
    ended_at: float | None
    last_seen_at: float | None
    status: str
    status_since: float | None
    waiting_since: float | None
    claims: tuple[ClaimPresence, ...]
    claims_more: bool
    reviews_owed: tuple[ReviewOwed, ...]
    unread: UnreadPresence
    pickup: PickupPresence = PickupPresence()
    tool_name: str | None = None
    archived: bool = False
    not_listening: NotListening | None = None


@dataclass(frozen=True, slots=True)
class LeadPresence:
    """The channel lead slot and its persisted presence when held by a member."""

    holder: str | None
    generation: int
    status: str | None


@dataclass(frozen=True, slots=True)
class CoordinatorPresence:
    """A team coordinator slot visible within its channel."""

    team: str
    holder: str | None
    generation: int


@dataclass(frozen=True, slots=True)
class WhoPage:
    """A frozen page of member presence with a channel-local cursor."""

    channel: str
    now: float
    quiet_after_seconds: int
    lead: LeadPresence
    coordinators: tuple[CoordinatorPresence, ...]
    agents: tuple[AgentPresence, ...]
    next_before: str | None
    archived_hidden: int = 0
    alerts: tuple["NotListeningAgent", ...] = ()
    alerts_more: int = 0


_MembersKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class PresenceActivity:
    """Internal snapshot of observed windows, taken before reading the Store."""

    seen: Mapping[str, SeenObservation]
    waits: Mapping[str, WaitTicket]
    recent: Mapping[str, WaitEpisode]
    monotonic_now: float
    started_at: float | None = None
    listened: Mapping[str, WaitEpisode] = field(default_factory=dict)


# A window is issued only by a join (an agent's first) or by replacing the previous
# window, which ends that window in the same transaction. The newest end time of an
# agent's earlier windows is therefore the live window's issue time; a first window
# has none, and its idle time runs from server start, capped by the action's age.
ISSUED_AT_SQL = "(SELECT max(ended_at) FROM sessions WHERE name={name})"


def _idle_seconds(handle: str, issued_at: float | None, now: float, name: str, activity: PresenceActivity) -> float | None:
    return idle_without_wait(
        live_handle=handle, monotonic_now=activity.monotonic_now, wall_now=now,
        floor=issued_at if issued_at is not None else activity.started_at, ticket=activity.waits.get(name),
        last_wait=activity.recent.get(name), listened=activity.listened.get(name),
    )


@dataclass(frozen=True, slots=True)
class IdleAgent:
    """A live agent without an open wait for at least the threshold, awaiting a pending-action check."""

    key: str
    name: str
    channels: tuple[str, ...]
    idle: float


def idle_agents(
    members: Sequence[tuple[str, str, str, Sequence[str], float | None]], now: float, threshold: int,
    activity: PresenceActivity | None,
) -> list[IdleAgent]:
    """Evaluate every (key, name, handle, channels, issued_at) row in memory; keep those idle past the threshold."""
    if activity is None:
        return []
    found = []
    for key, name, handle, channels, issued_at in members:
        idle = _idle_seconds(handle, issued_at, now, name, activity)
        if idle is not None and idle >= threshold:
            found.append(IdleAgent(key, name, tuple(channels), idle))
    return found


# The oldest pending action of many agents at once: the duty kinds of
# store_actions._PENDING, each resolved once per channel and grouped by recipient
# through channel-scoped indexes, so open duties on other boards are never read.
# Only notices are per agent, through that agent's own unacked inbox, and read at
# most its oldest _UNREAD_MATCH_LIMIT rows (all boards together). A capped scan adds an
# inbox_backlog row pointing at the oldest unacked event scanned in that channel; an
# agent whose scanned rows all sit on other boards is flagged on those boards, not here.
# test_oldest_actions_match_the_per_agent_query keeps the two in step.
_PAGE_SCOPE = """
WITH cand(channel, agent) AS MATERIALIZED (
    SELECT DISTINCT json_extract(value,'$[0]'), json_extract(value,'$[1]') FROM json_each(:pairs)
),
chans AS MATERIALIZED (SELECT DISTINCT channel FROM cand),
recipients AS MATERIALIZED (SELECT DISTINCT agent FROM cand),
"""

# Recipients are the live members whose window is not known to be listening, so
# the unacked inboxes of agents in (or just back from) a wait are never read.
_CHANNEL_SCOPE = """
WITH chans(channel) AS MATERIALIZED (SELECT DISTINCT value FROM json_each(:channels)),
listening(agent, handle) AS MATERIALIZED (
    SELECT json_extract(value,'$[0]'), json_extract(value,'$[1]') FROM json_each(:listening)
),
recipients AS MATERIALIZED (
    SELECT DISTINCT m.agent FROM chans CROSS JOIN team_members m ON m.channel=chans.channel
    CROSS JOIN sessions s ON s.name=m.agent AND s.ended_at IS NULL
    WHERE (m.agent, s.handle) NOT IN (SELECT agent, handle FROM listening)
),
"""

_DUTY_ACTIONS = (
    """
task_review AS (
    SELECT t.channel, t.reviewer AS agent, min(e.id) AS id FROM chans
    CROSS JOIN tasks t INDEXED BY tasks_by_channel_state ON t.channel=chans.channel AND t.state='in_review'
    CROSS JOIN events e ON e.id=t.review_request_id AND e.thread_id=t.id AND e.type='review.request'
    WHERE NOT EXISTS (SELECT 1 FROM verdicts WHERE request_id=e.id)
    GROUP BY t.channel, t.reviewer
),
doc_review AS (
    SELECT d.channel, d.reviewer AS agent, min(e.id) AS id FROM chans
    CROSS JOIN docs d INDEXED BY docs_status ON d.channel=chans.channel AND d.status='in_review'
    CROSS JOIN events e ON e.id=d.review_request_id AND e.thread_id=d.thread_id AND e.type='doc.review.request'
    WHERE d.current_version=d.review_version
    GROUP BY d.channel, d.reviewer
),
routed AS (
    SELECT th.channel, CASE q.route
        WHEN 'agent' THEN q.route_name
        WHEN 'lead' THEN (SELECT lead FROM channels WHERE channel=th.channel)
        WHEN 'team' THEN (SELECT coordinator FROM teams WHERE channel=th.channel AND name=q.route_name)
    END AS agent, min(q.ask_event_id) AS id
    FROM chans CROSS JOIN threads th ON th.channel=chans.channel
    CROSS JOIN questions q INDEXED BY questions_open ON q.thread_id=th.id AND q.answer_event_id IS NULL
    CROSS JOIN events e ON e.id=q.ask_event_id AND e.thread_id=th.id AND e.type='question.ask'
    LEFT JOIN tasks t ON t.id=th.id
    WHERE q.ask_event_id>0 AND t.state IS NOT 'cancelled'
    GROUP BY 1, 2
),
building AS (
    SELECT t.channel, t.builder, t.id, t.review_request_id FROM chans
    CROSS JOIN tasks t INDEXED BY tasks_by_channel_state ON t.channel=chans.channel
    WHERE t.state IN ('building','fixing','stale','blocked_owner','passed_review','ready')
      AND t.review_request_id IS NOT NULL
),
current_verdict AS (
    SELECT b.channel, b.builder AS agent, min(v.event_id) AS id FROM building b
    CROSS JOIN verdicts v ON v.request_id=b.review_request_id
    CROSS JOIN events e ON e.id=v.event_id AND e.thread_id=b.id AND e.type='verdict'
    WHERE NOT EXISTS (SELECT 1 FROM inbox WHERE agent=b.builder AND event_id=v.event_id AND acked_at IS NOT NULL)
    GROUP BY b.channel, b.builder
),
stale AS (
    SELECT t.channel, c.agent, min((
        SELECT e.id FROM events e INDEXED BY events_by_thread
        WHERE e.thread_id=t.id AND e.type IN ('claim.stale','state.stale') AND json_extract(e.data,'$.claim_id')='c-'||c.id
        ORDER BY e.id DESC LIMIT 1
    )) AS id FROM chans
    CROSS JOIN tasks t INDEXED BY tasks_by_channel_state ON t.channel=chans.channel AND t.state='stale'
    CROSS JOIN claims c INDEXED BY claims_current ON c.task_id=t.id AND c.superseded=0
    GROUP BY t.channel, c.agent
),
open_targets AS (
    WITH selected AS (
        SELECT p.request_id,p.thread_id,p.kind,p.slot,p.key,p.target,th.channel
        FROM chans CROSS JOIN threads th ON th.channel=chans.channel
        CROSS JOIN pickups p INDEXED BY pickups_open_thread ON p.thread_id=th.id AND p.closed_at IS NULL
        CROSS JOIN events e ON e.id=p.request_id AND e.thread_id=th.id
        WHERE p.paused_at IS NULL AND p.request_id>0
          AND (p.kind IN ('decision','assignment') OR p.slot>0)
          AND e.type NOT IN ('pickup.nudge','pickup')
    )
"""
    + _RESOLVE_TARGETS
    + """
),
duties AS (
    SELECT channel, current_target AS agent, min(request_id) AS id FROM open_targets
    WHERE current_target IS NOT NULL GROUP BY channel, current_target
),
inbox_window AS MATERIALIZED (
    SELECT r.agent, (
        SELECT i.event_id FROM inbox i INDEXED BY inbox_unacked
        WHERE i.agent=r.agent AND i.acked_at IS NULL ORDER BY i.event_id LIMIT 1 OFFSET :inbox_cap - 1
    ) AS cutoff FROM recipients r
),
scanned AS (
    SELECT th.channel, i.agent, max(w.cutoff IS NOT NULL) AS capped, min(i.event_id) AS first,
           min(CASE WHEN e.type='claim.lost' THEN CASE WHEN EXISTS (
               SELECT 1 FROM claims c WHERE c.id=CAST(substr(json_extract(e.data,'$.claim_id'),3) AS INTEGER)
               AND json_extract(e.data,'$.claim_id')='c-'||c.id AND c.agent=i.agent AND c.task_id=th.id
           ) THEN i.event_id END
           WHEN e.type='post' AND e.author IS NOT i.agent AND """ + store_actions._ADDRESSED.replace(":actor", "i.agent") + """
             AND NOT EXISTS (
                 SELECT 1 FROM events reply INDEXED BY thread_posters
                 WHERE reply.thread_id=th.id AND reply.author=i.agent AND reply.id>e.id
                   AND reply.type IN ('task.create','post') AND reply.type='post'
             ) THEN i.event_id END) AS action
    FROM inbox_window w
    CROSS JOIN inbox i INDEXED BY inbox_unacked
      ON i.agent=w.agent AND i.acked_at IS NULL AND i.event_id <= coalesce(w.cutoff, 9223372036854775807)
    CROSS JOIN events e ON e.id=i.event_id
    CROSS JOIN threads th ON th.id=e.thread_id
    WHERE th.channel IN (SELECT channel FROM chans)
    GROUP BY th.channel, i.agent
),
notices AS (SELECT channel, agent, action AS id FROM scanned WHERE action IS NOT NULL),
duty(channel, agent, id) AS (
    SELECT channel, agent, id FROM task_review UNION ALL SELECT channel, agent, id FROM doc_review
    UNION ALL SELECT channel, agent, id FROM routed UNION ALL SELECT channel, agent, id FROM current_verdict
    UNION ALL SELECT channel, agent, id FROM stale UNION ALL SELECT channel, agent, id FROM duties
    UNION ALL SELECT channel, agent, id FROM notices
),
oldest AS (
    SELECT channel, agent, min(id) AS id FROM duty GROUP BY channel, agent
),
picked(channel, agent, id, reason) AS (
    SELECT channel, agent, id, 'action' FROM oldest
    UNION ALL SELECT s.channel, s.agent, s.first, 'inbox_backlog' FROM scanned s
    WHERE s.capped AND NOT EXISTS (SELECT 1 FROM oldest o WHERE o.channel=s.channel AND o.agent=s.agent)
),
actions AS (
    SELECT picked.channel, picked.agent, picked.reason, e.id, e.created_at, th.id AS thread_id, th.kind
    FROM picked CROSS JOIN events e ON e.id=picked.id CROSS JOIN threads th ON th.id=e.thread_id
)
"""
)

_OLDEST_ACTIONS = _PAGE_SCOPE + _DUTY_ACTIONS + """
SELECT * FROM actions WHERE (channel, agent) IN (SELECT channel, agent FROM cand)
"""

_CHANNEL_ACTIONS = _CHANNEL_SCOPE + _DUTY_ACTIONS + f"""
SELECT actions.*, s.handle, {ISSUED_AT_SQL.format(name="s.name")} AS issued_at
FROM actions CROSS JOIN team_members m ON m.channel=actions.channel AND m.agent=actions.agent
CROSS JOIN sessions s ON s.name=m.agent AND s.ended_at IS NULL
WHERE actions.agent IN (SELECT agent FROM recipients)
"""


@dataclass(frozen=True, slots=True)
class _Oldest:
    id: int
    created_at: float
    thread_id: int
    thread_kind: str
    reason: NotListeningReason = "action"


def _oldest(row: sqlite3.Row) -> _Oldest:
    reason: NotListeningReason = "inbox_backlog" if row["reason"] == "inbox_backlog" else "action"
    return _Oldest(row["id"], row["created_at"], row["thread_id"], row["kind"], reason)


def _oldest_actions_statement(pairs: Sequence[tuple[str, str]]) -> tuple[str, dict[str, object]]:
    return _OLDEST_ACTIONS, {
        "pairs": json.dumps(sorted(set(pairs))), "include_answered": 0, "inbox_cap": _UNREAD_MATCH_LIMIT,
    }


def oldest_actions(
    db: sqlite3.Connection, pairs: Sequence[tuple[str, str]],
) -> dict[tuple[str, str], tuple[_Oldest, ...]]:
    """Return each (channel, agent) pair's oldest pending action and, when its inbox scan was capped,
    the oldest unacked event scanned in that channel, in one statement (action first)."""
    if not pairs:
        return {}
    store_actions.install(db)
    sql, params = _oldest_actions_statement(pairs)
    found: dict[tuple[str, str], list[_Oldest]] = defaultdict(list)
    for row in db.execute(sql, params):
        found[row["channel"], row["agent"]].append(_oldest(row))
    return {pair: tuple(sorted(items, key=lambda item: item.reason != "action")) for pair, items in found.items()}


def _alert(oldest: _Oldest, idle: float, now: float, threshold: int) -> NotListening | None:
    # An action's alert is capped by its age, so a fresh action is never flagged. A backlog
    # (the cap reached with no action found) means not listening once the window is idle past N.
    age = min(idle, max(0.0, now - oldest.created_at)) if oldest.reason == "action" else idle
    if age < threshold:
        return None
    task = f"T{oldest.thread_id}" if oldest.thread_kind == "task" else None
    return NotListening(int(age), f"e-{oldest.id}", task, oldest.created_at, oldest.reason)


def _first_alert(found: Sequence[_Oldest], idle: float, now: float, threshold: int) -> NotListening | None:
    """The first alert among the candidates, actions before backlogs.

    A pair has an action or a backlog, never both: the scan is oldest first, so an
    action past the cap is newer than one it found. Across an agent's channels, a
    backlog on one board still flags it when another board's action is too fresh.
    """
    for oldest in found:
        alert = _alert(oldest, idle, now, threshold)
        if alert is not None:
            return alert
    return None


def flag_not_listening(
    db: sqlite3.Connection, candidates: Sequence[IdleAgent], now: float, threshold: int,
) -> dict[str, NotListening]:
    """Resolve every candidate's oldest pending action across its channels and keep those old enough.

    The alert age is capped by the action's age, so a fresh action is never flagged.
    """
    found = oldest_actions(db, [(channel, agent.name) for agent in candidates for channel in agent.channels])
    flagged = {}
    for agent in candidates:
        items = [item for channel in agent.channels for item in found.get((channel, agent.name), ())]
        picks = [
            min(kind, key=lambda item: item.id)
            for kind in ([i for i in items if i.reason == "action"], [i for i in items if i.reason != "action"]) if kind
        ]
        alert = _first_alert(picks, agent.idle, now, threshold)
        if alert is not None:
            flagged[agent.key] = alert
    return flagged


def _listening(activity: PresenceActivity, threshold: int) -> set[tuple[str, str]]:
    """Return (agent, handle) windows that idle_without_wait would put under the threshold.

    An open ticket is never idle; a wait of that window that ended less than the
    threshold ago keeps its idle time below it. Everything else stays a recipient.
    """
    windows = {(name, ticket.handle) for name, ticket in activity.waits.items()}
    for episodes in (activity.recent, activity.listened):
        windows.update(
            (name, episode.handle) for name, episode in episodes.items()
            if max(0.0, activity.monotonic_now - episode.ended_mono) < threshold
        )
    return windows


def _flag_channels(
    db: sqlite3.Connection, channels: Sequence[str], now: float, threshold: int, activity: PresenceActivity | None,
) -> dict[str, dict[str, NotListening]]:
    """Evaluate live duty recipients across the selected channels, including those off the roster page.

    Windows known to be listening are left out in SQL; every other live member is a
    recipient, and its exact idle time is checked here.
    """
    if activity is None or not channels:
        return {}
    store_actions.install(db)
    flagged: dict[str, dict[str, NotListening]] = defaultdict(dict)
    params = {
        "channels": json.dumps(channels), "listening": json.dumps(sorted(_listening(activity, threshold))),
        "include_answered": 0, "inbox_cap": _UNREAD_MATCH_LIMIT,
    }
    found: dict[tuple[str, str], list[_Oldest]] = defaultdict(list)
    idle: dict[tuple[str, str], float | None] = {}
    for row in db.execute(_CHANNEL_ACTIONS, params):
        key = (row["channel"], row["agent"])
        found[key].append(_oldest(row))
        idle[key] = _idle_seconds(row["handle"], row["issued_at"], now, row["agent"], activity)
    for (channel, name), items in found.items():
        seconds = idle[channel, name]
        if seconds is None:
            continue
        alert = _first_alert(sorted(items, key=lambda item: item.reason != "action"), seconds, now, threshold)
        if alert is not None:
            flagged[channel][name] = alert
    return flagged


def _status(
    name: str, handle: str | None, ended: float | None, seen: float | None, now: float,
    quiet_after_seconds: int, activity: PresenceActivity | None,
) -> tuple[str, str, float | None, float | None, float | None]:
    if handle is None:
        return ("ended" if ended is not None else "none"), "ended", ended, seen, None
    waiting = None
    if activity is not None:
        observation = activity.seen.get(name)
        if observation is not None and observation.handle == handle:
            if seen is None or observation.seen > seen:
                seen = observation.seen
        waiting = waiting_since(
            live_handle=handle, monotonic_now=activity.monotonic_now,
            ticket=activity.waits.get(name), last_wait=activity.recent.get(name),
        )
    if waiting is not None:
        return "open", "waiting", waiting, seen, waiting
    word = status(live_handle=handle, last_seen=seen, now=now, monotonic_now=0, quiet_after_seconds=quiet_after_seconds)
    since = seen + quiet_after_seconds if word == "quiet" and seen is not None else seen
    return "open", word, since, seen, None


def _members(
    db: sqlite3.Connection, channels: Sequence[str], before: str, size: int,
    archived: Mapping[str, object], *, hidden: bool,
) -> sqlite3.Cursor:
    hide = "AND NOT " + store_archive.archived_sql("team_members.agent") if hidden else ""
    archived_total = (
        "(SELECT count(*) FROM team_members WHERE channel=ch.channel AND "
        + store_archive.archived_sql("team_members.agent") + ")" if hidden else "0"
    )
    member_archived = store_archive.archived_sql("m.agent")
    return db.execute(
        f"""
        WITH channel_info AS MATERIALIZED (
            SELECT ch.channel, lead.agent AS lead, ch.generation AS lead_generation,
                   live_lead.handle AS lead_handle, live_lead.last_seen AS lead_seen,
                   (
                       SELECT max(ended_at) FROM sessions WHERE name=lead.agent
                   ) AS lead_ended, (
                       SELECT json_group_array(json_array(team, holder, generation))
                       FROM (
                           SELECT t.name AS team, holder.agent AS holder, t.generation
                           FROM teams t
                           LEFT JOIN team_members holder
                             ON holder.channel=t.channel AND holder.agent=t.coordinator
                           WHERE t.channel=ch.channel ORDER BY t.name LIMIT :coordinator_limit
                       )
                   ) AS coordinators, {archived_total} AS archived_total
            FROM json_each(:channels) selected JOIN channels ch ON ch.channel=selected.value
            LEFT JOIN team_members lead ON lead.channel=ch.channel AND lead.agent=ch.lead
            LEFT JOIN sessions live_lead ON live_lead.name=lead.agent AND live_lead.ended_at IS NULL
        )
        SELECT ch.*, a.name, a.kind, a.tool_name, m.team, t.coordinator, a.joined_by IS NOT NULL AS helper,
               parent.agent AS helper_of, {member_archived} AS archived, live.handle AS live_handle, live.last_seen,
               CASE WHEN live.name IS NULL THEN (
                   SELECT max(ended_at) FROM sessions WHERE name=m.agent
               ) END AS ended_at
        FROM channel_info ch
        LEFT JOIN json_each((
            SELECT json_group_array(agent)
            FROM (
                SELECT agent FROM team_members WHERE channel=ch.channel AND agent < :before {hide}
                ORDER BY agent DESC LIMIT :page_limit
            )
        )) page ON 1
        LEFT JOIN team_members m ON m.channel=ch.channel AND m.agent=page.value
        LEFT JOIN agents a ON a.name=m.agent
        LEFT JOIN teams t ON t.channel=m.channel AND t.name=m.team
        LEFT JOIN team_members parent ON parent.channel=m.channel AND parent.agent=a.joined_by
        LEFT JOIN sessions live ON live.name=a.name AND live.ended_at IS NULL
        ORDER BY ch.channel, a.name DESC
        """,
        {
            **archived, "channels": json.dumps(channels), "before": before, "page_limit": size + 1,
            "coordinator_limit": MAX_PAGE_SIZE,
        },
    )


def _claims(db: sqlite3.Connection, members: str, now: float) -> dict[_MembersKey, list[ClaimPresence]]:
    rows = db.execute(
        """
        WITH ranked AS (
            SELECT t.channel, c.agent, c.id, t.id AS task, t.state, c.lease_until,
                   row_number() OVER (PARTITION BY t.channel, c.agent ORDER BY t.id) AS position
            FROM json_each(:members) member
            JOIN claims c INDEXED BY claims_by_agent ON c.agent=json_extract(member.value, '$[1]')
            JOIN tasks t ON t.id=c.task_id AND t.channel=json_extract(member.value, '$[0]')
            WHERE c.superseded=0 AND t.state NOT IN (SELECT value FROM json_each(:closed))
        )
        SELECT channel, agent, id, task, lease_until,
               CASE WHEN state IN ('building', 'fixing') AND lease_until <= :now
                    THEN 'stale' ELSE state END AS visible_state,
               substr(COALESCE((
                   SELECT json_extract(data, '$.text') FROM events
                   WHERE thread_id=ranked.task AND type='task.create' ORDER BY id LIMIT 1
               ),''),1,80) AS title
        FROM ranked WHERE position <= :limit
        ORDER BY channel, agent, position
        """,
        {"members": members, "now": now, "limit": _CLAIM_LIMIT + 1, "closed": closed_states_json()},
    )
    result: dict[_MembersKey, list[ClaimPresence]] = defaultdict(list)
    for row in rows:
        title = row["title"].splitlines()
        result[row["channel"], row["agent"]].append(ClaimPresence(
            f"c-{row['id']}", f"T{row['task']}", title[0] if title else "",
            row["visible_state"], row["lease_until"],
        ))
    return result


def _unread(db: sqlite3.Connection, members: str) -> dict[_MembersKey, UnreadPresence]:
    # SQLite takes created_at from the unique row providing min(event_id).
    # Scope the source thread before LIMIT so foreign deliveries cannot affect either cap.
    rows = db.execute(
        """
        SELECT json_extract(member.value, '$[0]') AS channel, json_extract(member.value, '$[1]') AS agent, (
            SELECT json_array(count(*), min(event_id), created_at)
            FROM (
                SELECT i.event_id, e.created_at
                FROM inbox i INDEXED BY inbox_unacked
                JOIN events e ON e.id=i.event_id
                JOIN threads t ON t.id=e.thread_id AND t.channel=json_extract(member.value, '$[0]')
                WHERE i.agent=json_extract(member.value, '$[1]') AND i.acked_at IS NULL
                ORDER BY i.event_id LIMIT :limit
            )
        ) AS unread
        FROM json_each(:members) member
        """,
        {"members": members, "limit": _UNREAD_MATCH_LIMIT},
    )
    result = {}
    for row in rows:
        count, event, at = json.loads(row["unread"])
        result[row["channel"], row["agent"]] = UnreadPresence(
            min(count, _UNREAD_LIMIT), count > _UNREAD_LIMIT,
            f"e-{event}" if event is not None else None, at,
        )
    return result


def _reviews(db: sqlite3.Connection, members: str) -> dict[_MembersKey, list[ReviewOwed]]:
    rows = db.execute(
        """
        WITH page(channel, agent) AS MATERIALIZED (
            SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(:members)
        ), channels AS (SELECT DISTINCT channel FROM page), in_review AS MATERIALIZED (
            SELECT t.channel,t.reviewer,t.id,t.review_request_id
            FROM channels ch
            CROSS JOIN tasks t INDEXED BY tasks_by_channel ON t.channel=ch.channel
            WHERE t.state='in_review'
        ), ranked AS (
            SELECT t.channel, t.reviewer, t.id, t.review_request_id,
                   row_number() OVER (PARTITION BY t.channel, t.reviewer ORDER BY t.id) AS position
            FROM in_review t
            JOIN page p ON p.channel=t.channel AND p.agent=t.reviewer
            JOIN events e ON e.id=t.review_request_id AND e.thread_id=t.id AND e.type='review.request'
        )
        SELECT * FROM ranked WHERE position <= :limit ORDER BY channel, reviewer, position
        """,
        {"members": members, "limit": _REVIEW_LIMIT},
    )
    result: dict[_MembersKey, list[ReviewOwed]] = defaultdict(list)
    for row in rows:
        result[row["channel"], row["reviewer"]].append(
            ReviewOwed(f"T{row['id']}", f"e-{row['review_request_id']}"),
        )
    return result


def _pickup_presence(
    rows: Sequence[PickupRow], reviews: Sequence[ReviewOwed], now: float, capped: bool,
) -> tuple[PickupPresence, tuple[ReviewOwed, ...]]:
    oldest = rows[0] if rows else None
    pickup = PickupPresence(
        source="w2", open=len(rows), oldest_request=oldest.request if oldest else None,
        oldest_waited_s=int(max(0, now - oldest.armed_at)) if oldest else None, capped=capped,
    )
    observed = {(row.subject, row.request) for row in rows if row.kind == "review" and row.slot == 0}
    owed = tuple(
        replace(review, picked_up=(
            False if (review.task, review.request_event) in observed else None if capped else True
        ))
        for review in reviews
    )
    return pickup, owed


def _pages(
    db: sqlite3.Connection, channels: Sequence[str], before: str, size: int, now: float, quiet_after_seconds: int,
    activity: PresenceActivity | None, archive_after: int | None = None, include_archived: bool = False,
    not_listening_after: int = NOT_LISTENING_AFTER_SECONDS,
) -> dict[str, WhoPage]:
    after = store_archive.clamp_after_seconds(archive_after if archive_after is not None else
            resolve_board_policy(BoardPolicyContext()).helper_archive_after_seconds)
    grouped: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in _members(
        db, channels, before, size, store_archive.archived_params(now, after), hidden=not include_archived,
    ):
        grouped[row["channel"]].append(row)

    members = json.dumps([
        (channel, row["name"])
        for channel, rows in grouped.items()
        for row in rows[:size] if row["name"] is not None
    ])
    claims = _claims(db, members, now)
    unread = _unread(db, members)
    reviews = _reviews(db, members)
    flagged = _flag_channels(db, list(grouped), now, not_listening_after, activity)
    result = {}
    for channel, rows in grouped.items():
        alerts = flagged.get(channel, {})
        window = store_pickup.open_pickups(db, channel, MAX_PAGE_SIZE)
        capped = len(window) == MAX_PAGE_SIZE
        by_target: dict[str, list[PickupRow]] = defaultdict(list)
        for pickup_row in window:
            if pickup_row.target is not None:
                by_target[pickup_row.target].append(pickup_row)
        first = rows[0]
        _, lead_status, _, _, _ = _status(
            first["lead"], first["lead_handle"], first["lead_ended"], first["lead_seen"],
            now, quiet_after_seconds, activity,
        )
        lead = LeadPresence(first["lead"], first["lead_generation"], lead_status if first["lead"] else None)
        coordinators = tuple(CoordinatorPresence(*slot) for slot in json.loads(first["coordinators"]))
        agents = []
        for row in reversed(rows[:size]):
            name = row["name"]
            if name is None:
                continue
            roles = tuple(role for role, holds in (
                ("lead", name == lead.holder), ("coordinator", name == row["coordinator"]), ("helper", row["helper"]),
            ) if holds)
            ended = row["ended_at"]
            session, word, since, seen, waiting = _status(
                name, row["live_handle"], ended, row["last_seen"], now, quiet_after_seconds, activity,
            )
            key = (channel, name)
            current = claims.get(key, [])
            pickup, owed = _pickup_presence(by_target.get(name, []), reviews.get(key, []), now, capped)
            agents.append(AgentPresence(
                name, row["kind"], row["team"], roles, row["helper_of"], session, ended, seen,
                word, since, waiting, tuple(current[:_CLAIM_LIMIT]), len(current) > _CLAIM_LIMIT,
                owed, unread[key], pickup, tool_name=row["tool_name"], archived=bool(row["archived"]),
                not_listening=alerts.get(name),
            ))
        cursor = agents[0].name if len(rows) > size and agents else None
        hidden = first["archived_total"]
        top = nsmallest(_ALERT_LIMIT, alerts, key=lambda name: (-alerts[name].idle_seconds, name))
        result[channel] = WhoPage(
            channel, now, quiet_after_seconds, lead, coordinators, tuple(agents), cursor, hidden,
            tuple(NotListeningAgent(name, alerts[name]) for name in top),
            max(0, len(alerts) - _ALERT_LIMIT),
        )
    return result


def who(
    db: sqlite3.Connection, actor: str, channel: str, *, before: str | None = None,
    now: float, limit: int = MAX_PAGE_SIZE, activity: PresenceActivity | None = None,
    include_archived: bool = False, archive_after_seconds: int | None = None,
    not_listening_after_seconds: int | None = None,
) -> WhoPage:
    """Read one member page inside the caller's read transaction."""
    if membership(db, channel, actor) is None:
        raise NotAllowed()
    size = _limit(limit)
    cursor = canonical_name(before) if before is not None else "\uffff"
    policy = resolve_board_policy(BoardPolicyContext())
    quiet = policy.quiet_after_seconds
    after = policy.not_listening_after_seconds if not_listening_after_seconds is None else not_listening_after_seconds
    return _pages(
        db, [channel], cursor, size, now, quiet, activity, archive_after_seconds, include_archived,
        after,
    )[channel]


def who_owner(
    db: sqlite3.Connection, channels: Sequence[str], *, per_channel: int = _OWNER_PAGE_SIZE,
    now: float, activity: PresenceActivity | None = None,
) -> dict[str, WhoPage]:
    """Read the trusted owner's bounded channel batch inside a read transaction."""
    return presence(db, AllBoards(), channels, per_channel=per_channel, now=now, activity=activity)


def presence(
    db: sqlite3.Connection, scope: BoardScope, channels: Sequence[str], *,
    per_channel: int = _OWNER_PAGE_SIZE, now: float, activity: PresenceActivity | None = None,
    not_listening_after_seconds: int | None = None,
) -> dict[str, WhoPage]:
    """Read authorized channel presence in the caller's read snapshot."""
    selected = scoped_channels(scope, channels)
    size = min(_limit(per_channel), _OWNER_PAGE_SIZE)
    policy = resolve_board_policy(BoardPolicyContext())
    quiet = policy.quiet_after_seconds
    after = policy.not_listening_after_seconds if not_listening_after_seconds is None else not_listening_after_seconds
    return _pages(db, selected, "\uffff", size, now, quiet, activity, None, False, after)
