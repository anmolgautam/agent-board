"""Channel-scoped, read-only projections of persisted board presence."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
import json
import sqlite3

from . import store_actions, store_archive, store_pickup
from .board_policy import BoardPolicyContext, resolve_board_policy
from .errors import NotAllowed
from .presence import (
    NOT_LISTENING_AFTER_SECONDS, SeenObservation, WaitEpisode, WaitTicket, idle_without_wait, status, waiting_since,
)
from .states import closed_states_json
from .store_common import MAX_PAGE_SIZE, _limit
from .store_identity import canonical_name
from .store_records import PickupRow
from .store_roles import membership
from .store_threads import AllBoards, BoardScope, scoped_channels

_OWNER_PAGE_SIZE = 30
_CLAIM_LIMIT = 5
_REVIEW_LIMIT = 5
_UNREAD_LIMIT = 50
_UNREAD_MATCH_LIMIT = 500
_SCAN_LIMIT = 1000
_CANDIDATE_LIMIT = 100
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


@dataclass(frozen=True, slots=True)
class NotListening:
    """A live agent with pending actions that has had no open wait for the threshold.

    Helpers are flagged like any agent; AgentPresence.helper_of names the parent.
    """

    idle_seconds: int
    oldest_event: str
    oldest_task: str | None
    oldest_at: float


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
    window_since: Mapping[str, tuple[str, float]] = field(default_factory=dict)


def _idle_seconds(name: str, handle: str, now: float, activity: PresenceActivity) -> float | None:
    since = activity.window_since.get(name)
    floors = [value for value in (activity.started_at, since[1] if since and since[0] == handle else None)
              if value is not None]
    return idle_without_wait(
        live_handle=handle, monotonic_now=activity.monotonic_now, wall_now=now,
        floor=max(floors) if floors else None, ticket=activity.waits.get(name),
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
    members: Sequence[tuple[str, str, str, Sequence[str]]], now: float, threshold: int,
    activity: PresenceActivity | None, *, limit: int = _CANDIDATE_LIMIT,
) -> list[IdleAgent]:
    """Pick the longest-idle live agents from (key, name, handle, channels) rows, in memory only."""
    if activity is None:
        return []
    found = []
    for key, name, handle, channels in members:
        idle = _idle_seconds(name, handle, now, activity)
        if idle is not None and idle >= threshold:
            found.append(IdleAgent(key, name, tuple(channels), idle))
    found.sort(key=lambda agent: (-agent.idle, agent.key))
    return found[:limit]


# The per-agent duty query in store_actions, run for many agents in one statement by
# pointing its actor and channel parameters at the driving rows. test_batched_query_matches
# keeps the two in step.
_BATCH_PENDING = (
    "SELECT x.key, x.actor, e.id, e.created_at, th.id AS thread_id, th.kind FROM ("
    "SELECT a.key, a.actor, (" + store_actions._PENDING.replace(":actor", "a.actor").replace(":channels", "a.channels")
    + ") AS oldest FROM (SELECT json_extract(value,'$[0]') AS key, json_extract(value,'$[1]') AS actor,"
    " json_extract(value,'$[2]') AS channels FROM json_each(:agents)) a"
    ") x JOIN events e ON e.id=x.oldest JOIN threads th ON th.id=e.thread_id"
)


def flag_not_listening(
    db: sqlite3.Connection, candidates: Sequence[IdleAgent], now: float, threshold: int,
) -> dict[str, NotListening]:
    """Resolve each candidate's oldest pending action in one statement and keep those old enough.

    The alert age is capped by the action's age, so a fresh action is never flagged.
    """
    if not candidates:
        return {}
    store_actions.install(db)
    agents = json.dumps([[agent.key, agent.name, json.dumps(list(agent.channels))] for agent in candidates])
    idle = {agent.key: agent.idle for agent in candidates}
    flagged = {}
    for row in db.execute(_BATCH_PENDING, {"agents": agents, "size": 1, "include_answered": 0}):
        age = min(idle[row["key"]], max(0.0, now - row["created_at"]))
        if age >= threshold:
            task = f"T{row['thread_id']}" if row["kind"] == "task" else None
            flagged[row["key"]] = NotListening(int(age), f"e-{row['id']}", task, row["created_at"])
    return flagged


def _flag_channels(
    db: sqlite3.Connection, channels: Sequence[str], now: float, threshold: int, activity: PresenceActivity | None,
) -> dict[tuple[str, str], NotListening]:
    """Flag live members of the channels, scanning a bounded set and checking the longest idle first."""
    if activity is None or not channels:
        return {}
    rows = db.execute(
        """SELECT m.channel, m.agent, s.handle FROM json_each(?) c
           JOIN team_members m ON m.channel=c.value
           JOIN sessions s ON s.name=m.agent AND s.ended_at IS NULL
           ORDER BY m.channel, m.agent LIMIT ?""",
        (json.dumps(list(channels)), _SCAN_LIMIT),
    ).fetchall()
    members = [(f"{row['channel']}\0{row['agent']}", row["agent"], row["handle"], (row["channel"],)) for row in rows]
    found = flag_not_listening(db, idle_agents(members, now, threshold, activity), now, threshold)
    return {(key.partition("\0")[0], key.partition("\0")[2]): alert for key, alert in found.items()}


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
                not_listening=flagged.get((channel, name)),
            ))
        cursor = agents[0].name if len(rows) > size and agents else None
        hidden = first["archived_total"]
        alerts = sorted(
            ((alert.idle_seconds, name, alert) for (where, name), alert in flagged.items() if where == channel),
            key=lambda item: (-item[0], item[1]),
        )
        result[channel] = WhoPage(
            channel, now, quiet_after_seconds, lead, coordinators, tuple(agents), cursor, hidden,
            tuple(NotListeningAgent(name, alert) for _, name, alert in alerts[:_ALERT_LIMIT]),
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
