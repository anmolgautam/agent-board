"""Channel-scoped pickup projection and parent delivery helpers."""

import sqlite3

from .store_wake_controls import binding_generation
from .board_policy import BoardPolicy
from .store_common import thread_subject
from .store_records import PickupRow

_RESOLVE_TARGETS = """
, targets AS (
    SELECT s.*, CASE
        WHEN s.kind='review' AND s.slot=0 THEN coalesce(task.reviewer, (
            SELECT json_extract(e.data,'$.reviewer') FROM events e
            WHERE e.id=s.request_id AND e.thread_id=s.thread_id AND e.type='doc.review.request'
        ))
        WHEN s.kind='question' AND q.route='agent' THEN q.route_name
        WHEN s.kind='question' AND q.route='lead' THEN ch.lead
        WHEN s.kind='question' AND q.route='team' THEN question_team.coordinator
        WHEN s.kind='assignment' AND s.slot=0 THEN coalesce(task.builder, task_team.coordinator)
        WHEN s.kind='decision' AND s.slot=0 THEN coalesce(claim_member.agent, team_member.agent, ch.lead)
        WHEN s.kind!='question' THEN s.target
    END AS resolved
    FROM selected s
    LEFT JOIN tasks task ON task.id=s.thread_id AND s.kind IN ('review','assignment','decision') AND s.slot=0
    LEFT JOIN questions q ON s.kind='question' AND q.id=CAST(substr(s.key,3) AS INTEGER)
                         AND s.key='Q-'||q.id AND q.ask_event_id=s.request_id AND q.thread_id=s.thread_id
                         AND (:include_answered OR q.answer_event_id IS NULL)
    LEFT JOIN channels ch ON ch.channel=s.channel AND (q.route='lead' OR s.kind='decision')
    LEFT JOIN teams question_team ON question_team.channel=s.channel AND question_team.name=q.route_name
                                 AND q.route='team'
    LEFT JOIN teams task_team ON task_team.channel=s.channel AND task_team.name=task.team
                             AND s.kind IN ('assignment','decision')
    LEFT JOIN claims claim ON claim.task_id=task.id AND claim.superseded=0 AND s.kind='decision'
    LEFT JOIN team_members claim_member ON claim_member.channel=s.channel AND claim_member.agent=claim.agent
    LEFT JOIN team_members team_member ON team_member.channel=s.channel AND team_member.agent=task_team.coordinator
)
SELECT targets.*, member.agent AS current_target
FROM targets
LEFT JOIN team_members member ON member.channel=targets.channel AND member.agent=targets.resolved
"""


def target_for(db: sqlite3.Connection, pickup_id: int, *, include_answered: bool = False) -> str | None:
    """Resolve an open pickup, including a just-answered question during reconciliation."""
    row = db.execute(
        """WITH selected AS (
            SELECT p.request_id,p.thread_id,p.kind,p.slot,p.key,p.target,t.channel FROM pickups p
            JOIN events e ON e.id=p.request_id AND e.thread_id=p.thread_id
            JOIN threads t ON t.id=e.thread_id
            WHERE p.id=:pickup_id AND p.closed_at IS NULL
        )""" + _RESOLVE_TARGETS,
        {"pickup_id": pickup_id, "include_answered": include_answered},
    ).fetchone()
    return row["current_target"] if row is not None else None


def open_pickups(db: sqlite3.Connection, channel: str, limit: int) -> list[PickupRow]:
    """Read bounded open obligations in one statement after caller authorization."""
    rows = db.execute(
        """WITH selected AS MATERIALIZED (
            SELECT p.request_id,p.thread_id,p.kind,p.slot,p.key,p.target,p.stage,p.armed_at,p.paused_at,
                   t.channel,t.kind AS thread_kind FROM pickups p
            JOIN events e ON e.id=p.request_id AND e.thread_id=p.thread_id
            JOIN threads t ON t.id=e.thread_id
            WHERE t.channel=:channel AND p.closed_at IS NULL
            ORDER BY p.armed_at,p.request_id,p.slot
            LIMIT :limit
        )""" + _RESOLVE_TARGETS + "ORDER BY targets.armed_at,targets.request_id,targets.slot",
        {"channel": channel, "limit": min(50, max(1, limit)), "include_answered": False},
    )
    return [
        PickupRow(
            f"e-{row['request_id']}", row["kind"],
            thread_subject(row["thread_kind"], row["thread_id"]),
            row["current_target"], row["stage"], row["armed_at"], row["paused_at"] is not None, row["slot"],
        )
        for row in rows
    ]


# Both the copy writer and the wake projection use this membership-checked chain.
TOP_PARENT_SQL = """
    WITH RECURSIVE lineage(name, joined_by, team) AS (
        SELECT a.name,a.joined_by,m.team FROM agents a CROSS JOIN team_members m ON m.agent=a.name
        WHERE a.name={helper} AND m.channel={channel} AND a.joined_by IS NOT NULL
        UNION
        SELECT a.name,a.joined_by,m.team FROM lineage child CROSS JOIN agents a ON a.name=child.joined_by
        CROSS JOIN team_members m ON m.agent=a.name AND m.channel={channel} AND m.team=child.team
    ) SELECT name FROM lineage WHERE joined_by IS NULL LIMIT 1
"""


def top_parent(db: sqlite3.Connection, channel: str, helper: str) -> str | None:
    """Return the outermost joined parent while every link still belongs to this team and channel."""
    row = db.execute(TOP_PARENT_SQL.format(helper=":helper", channel=":channel"),
                     {"channel": channel, "helper": helper}).fetchone()
    return row[0] if row else None


def copy_to_parent(
    db: sqlite3.Connection, channel: str, event_id: int, helper: str, policy: BoardPolicy,
    *, now: float | None = None, migrated_only: bool = False,
) -> str | None:
    """Label a parent inbox entry. Verdicts and answers set migrated_only to skip fallback to legacy pickup routing."""
    root = top_parent(db, channel, helper)
    if root is not None:
        event = db.execute(
            """SELECT e.author,e.created_at,e.type,w.method AS preference FROM events e
               JOIN threads t ON t.id=e.thread_id JOIN inbox i ON i.event_id=e.id AND i.agent=?
               LEFT JOIN wake_targets w ON w.agent=i.agent WHERE e.id=? AND t.channel=?""",
            (helper, event_id, channel),
        ).fetchone()
        if event is None:
            return None
        generation = binding_generation(db, root, channel, now if now is not None else event["created_at"])
        if generation != 0:
            if not generation or event["author"] == root or event["type"] == "pickup.nudge" or event["preference"] == "none":
                return None
            return _label_parent(db, root, event_id, helper)
    if migrated_only:
        return None
    row = db.execute(
        """
        SELECT parent_member.agent
        FROM events e JOIN threads t ON t.id=e.thread_id
        JOIN team_members child_member ON child_member.channel=t.channel AND child_member.agent=:helper
        JOIN inbox delivery ON delivery.event_id=e.id AND delivery.agent=child_member.agent
        JOIN agents child ON child.name=child_member.agent
        JOIN team_members parent_member ON parent_member.channel=t.channel AND parent_member.agent=child.joined_by
        LEFT JOIN wake_targets preference ON preference.agent=child.name
        WHERE e.id=:event AND t.channel=:channel AND e.author IS NOT parent_member.agent AND (
            preference.method='parent' OR
            (:enabled AND child.kind='claude' AND coalesce(preference.method,'')!='none'
             AND NOT (coalesce(preference.method,'')='claude_channel' AND preference.state IN ('pending','approved','verified')))
        )
        """,
        {"event": event_id, "channel": channel, "helper": helper, "enabled": policy.parent_copy_default},
    ).fetchone()
    if row is None:
        return None
    return _label_parent(db, row[0], event_id, helper)


def _label_parent(db: sqlite3.Connection, parent: str, event_id: int, helper: str) -> str:
    db.execute(
        "INSERT INTO inbox(agent,event_id) VALUES (?,?) ON CONFLICT DO NOTHING",
        (parent, event_id),
    )
    db.execute(
        "INSERT INTO parent_copies(parent,event_id,for_agent) VALUES (?,?,?) ON CONFLICT DO NOTHING",
        (parent, event_id, helper),
    )
    return parent
