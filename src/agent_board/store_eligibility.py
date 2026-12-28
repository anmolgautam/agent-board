"""Builder binding rules and component-wise ownership checks."""

from collections.abc import Iterator, Sequence
import json
from pathlib import PurePosixPath, PureWindowsPath
import sqlite3
from typing import cast
from unicodedata import category, normalize

from .errors import FilesOverlap, InvalidInput, LeadCannotBuild, NotAllowed, NotInTeam, TooLarge, error_why
from .path_policy import forbidden_path_part
from .states import closed_states_json
from .store_common import _check_text
from .store_roles import lead

# A realistic pool holds two or three review desks.
MAX_REVIEWER_POOL = 32
# Helpers of helpers are followed this many parents up; a longer chain counts as related.
MAX_PARENT_STEPS = 8

# Both the scheduler and each write evaluate this rule against the proposed binding.
_JOINS = """
    JOIN channels ch ON ch.channel=t.channel
    LEFT JOIN team_members m ON m.channel=t.channel AND m.agent=:actor
    LEFT JOIN agents builder_agent ON builder_agent.name=:actor
    LEFT JOIN agents reviewer_agent ON reviewer_agent.name=t.reviewer
"""


def _same_model(db: sqlite3.Connection, left: str, right: str) -> str:
    """Return the SQL predicate for two ``agents`` rows that count as the same model.

    Every cross-model rule (task binding, assignment, verdicts) goes through this one predicate.
    """
    same = f"{left}.kind={right}.kind"
    # Historical stores used to seed upgrades have no generic kinds or tool column.
    if db.execute("PRAGMA user_version").fetchone()[0] >= 9:
        same += (
            f" AND ({left}.kind <> 'other' OR "
            f"tool_slug({left}.tool_name) = tool_slug({right}.tool_name))"
        )
    return same


def started_by_builder(agent: str, builder: str, task: str | None = None) -> str:
    """Return the SQL predicate for an agent that a builder started, directly or through its helpers.

    The arguments are SQL expressions. ``task`` also counts every agent that ever held its claim.
    A parent chain past ``MAX_PARENT_STEPS`` cannot be decided, so it counts as started by a builder.
    """
    holder = f"parents.name={builder}"
    if task is not None:
        holder += f" OR EXISTS (SELECT 1 FROM claims held WHERE held.agent=parents.name AND held.task_id={task})"
    return f"""EXISTS (
        WITH RECURSIVE parents(name, step) AS (
            SELECT joined_by, 1 FROM agents WHERE name={agent} AND joined_by IS NOT NULL
            UNION ALL
            SELECT child.joined_by, parents.step + 1 FROM parents JOIN agents child ON child.name=parents.name
            WHERE child.joined_by IS NOT NULL AND parents.step <= {MAX_PARENT_STEPS}
        ) SELECT 1 FROM parents WHERE parents.step > {MAX_PARENT_STEPS} OR {holder})"""


def _held_claim(agent: str, task: str) -> str:
    """Return the SQL predicate for an agent that ever held the task's claim; the arguments are SQL expressions."""
    return f"EXISTS (SELECT 1 FROM claims own WHERE own.agent={agent} AND own.task_id={task})"


def _refusal(db: sqlite3.Connection) -> str:
    return f"""CASE
    WHEN m.team IS NULL OR t.team IS NULL OR m.team!=t.team THEN 'not_in_team'
    WHEN ch.lead=:actor THEN 'lead_cannot_build'
    WHEN {_same_model(db, "reviewer_agent", "builder_agent")} THEN 'not_allowed'
    WHEN :first AND t.builder IS NOT NULL AND t.builder!=:actor THEN 'not_allowed'
    WHEN {_held_claim("t.reviewer", "t.id")} THEN 'same_builder'
    WHEN {started_by_builder("t.reviewer", ":actor", "t.id")} THEN 'builder_helper'
    END"""


def refused(reason: str) -> NotAllowed:
    """Build the refusal for a named eligibility reason, with its fixed text key when it has one."""
    error = NotAllowed("Identity cannot perform this action", reason=reason)
    if (why := error_why(NotAllowed.code, reason)) is not None:
        error.details["why"] = why
    return error


def check(
    db: sqlite3.Connection,
    actor: str,
    channel: str,
    team: str | None,
    reviewer: str | None,
    *,
    named: str | None = None,
    first: bool = False,
    claiming: int | None = None,
    assigning: int | None = None,
) -> None:
    """Refuse a builder this task may not have.

    ``claiming`` or ``assigning`` names the existing task, whose earlier holders then count when the
    reviewer is checked. ``claiming`` words the refusal for the builder about to hold it, and
    ``assigning`` for the lead who routes it. A new task has no earlier holders and needs neither.
    """
    row = db.execute(
        f"""
        SELECT {_refusal(db)} FROM (SELECT :task id,:channel channel,:team team,:reviewer reviewer,:named builder) t
        {_JOINS}
    """,
        {
            "actor": actor,
            "channel": channel,
            "team": team,
            "reviewer": reviewer,
            "named": named,
            "first": first,
            "task": assigning if claiming is None else claiming,
        },
    ).fetchone()
    if row is None or row[0] == "not_in_team":
        raise NotInTeam()
    if row[0] == "lead_cannot_build":
        raise LeadCannotBuild()
    if row[0] in ("same_builder", "builder_helper"):
        if claiming is None:
            raise refused(row[0])
        if row[0] == "same_builder":
            raise NotAllowed("Identity cannot perform this action", reason=row[0], why="reviewer_held_claim")
        raise NotAllowed("Identity cannot perform this action", reason=row[0], why="reviewer_is_helper")
    if row[0] is not None:
        raise NotAllowed()


def review_authority(db: sqlite3.Connection, actor: str, task: sqlite3.Row) -> None:
    """Gate every change to how a task is reviewed: setting its pool and accepting a reviewed delta.

    Today the channel lead holds this power. When tasks record their owning owner, the owner-side
    check belongs here and nowhere else.
    """
    if actor != lead(db, task["channel"]):
        raise NotAllowed(reason="not_lead")


def reviewer_pool(db: sqlite3.Connection, task: sqlite3.Row) -> tuple[str, ...]:
    """Return the task's current reviewer pool, or nothing once a later assignment replaced it.

    The newest ``review.pool`` event names the pool and its first member is the task's reviewer.
    Any later assignment or move naming a different reviewer ends the pool.
    """
    row = db.execute(
        "SELECT id, data FROM events WHERE thread_id=? AND type='review.pool' ORDER BY id DESC LIMIT 1", (task["id"],),
    ).fetchone()
    if row is None:
        return ()
    members = tuple(json.loads(row["data"])["members"])
    if not members or members[0] != task["reviewer"]:
        return ()
    replaced = db.execute(
        """SELECT 1 FROM events WHERE thread_id=? AND id>? AND type IN ('task.assign','task.move')
           AND json_extract(data,'$.reviewer') IS NOT ? LIMIT 1""",
        (task["id"], row["id"], members[0]),
    ).fetchone()
    return () if replaced else members


def has_open_questions(db: sqlite3.Connection, task: sqlite3.Row) -> bool:
    """Report whether a question on the task still waits for an answer, which keeps it from Backlog."""
    return db.execute(
        "SELECT 1 FROM questions WHERE thread_id=? AND answer_event_id IS NULL LIMIT 1", (task["id"],),
    ).fetchone() is not None


def reviewer_refusal(
    db: sqlite3.Connection, actor: str, task: sqlite3.Row, *, builder: str | None = None,
) -> str | None:
    """Name why this agent may not review the task's work, or return None when it may.

    ``builder`` names a proposed builder to judge in place of the task's current one.
    """
    row = db.execute(
        f"""
        SELECT CASE
            WHEN builder_agent.name=:actor OR {_held_claim(":actor", "t.id")}
                THEN 'same_builder'
            WHEN {_same_model(db, "reviewer_agent", "builder_agent")} THEN 'reviewer_kind'
            WHEN {started_by_builder(":actor", "builder_agent.name", "t.id")} THEN 'builder_helper'
        END FROM tasks t JOIN agents reviewer_agent ON reviewer_agent.name=:actor
        LEFT JOIN agents builder_agent ON builder_agent.name=coalesce(:builder, t.builder)
        WHERE t.id=:task
    """,
        {"actor": actor, "task": task["id"], "builder": builder},
    ).fetchone()
    if row is None:
        return "not_allowed"
    return cast(str | None, row[0])


def check_reviewer(db: sqlite3.Connection, reviewer: str, task: sqlite3.Row, builder: str) -> None:
    """Refuse to assign a reviewer who could not give a verdict on this builder's work."""
    reason = reviewer_refusal(db, reviewer, task, builder=builder)
    if reason is not None:
        raise refused(reason)


def check_past_builders(db: sqlite3.Connection, reviewer: str, task: sqlite3.Row) -> None:
    """Refuse to name a reviewer who held this task's claim or whom a holder started.

    Needs no current builder, so it also covers a task that waits for its next one.
    """
    reason = db.execute(
        f"""SELECT CASE WHEN {_held_claim(":reviewer", ":task")} THEN 'same_builder'
            WHEN {started_by_builder(":reviewer", "NULL", ":task")} THEN 'builder_helper' END""",
        {"reviewer": reviewer, "task": task["id"]},
    ).fetchone()[0]
    if reason is not None:
        raise refused(reason)


# One pass over the task's own events; each matching event is one keyed claim lookup.
# Without a connection it matches a builder's event on any stored one.
BUILDER_CONNECTION_SQL = """
    SELECT 1 FROM events e JOIN tasks t ON t.id=e.thread_id
    WHERE e.thread_id=:task AND e.connection=coalesce(:connection, e.connection) AND (e.author=t.builder
        OR EXISTS (SELECT 1 FROM claims held WHERE held.agent=e.author AND held.task_id=t.id))
    LIMIT 1
"""


def shared_connection(db: sqlite3.Connection, task: sqlite3.Row, connection: str | None) -> bool:
    """Report whether a builder of this task wrote on it from the connection that carried a review."""
    return connection is not None and db.execute(
        BUILDER_CONNECTION_SQL, {"task": task["id"], "connection": connection},
    ).fetchone() is not None


def connection_evidence(db: sqlite3.Connection, task: sqlite3.Row, connection: str | None) -> str:
    """Name what the stored connections show about a review that ``shared_connection`` did not refuse.

    A builder that wrote only outside MCP leaves nothing to compare, so that stays ``unknown``.
    """
    if connection is None:
        return "unknown"
    compared = db.execute(BUILDER_CONNECTION_SQL, {"task": task["id"], "connection": None}).fetchone()
    return "unknown" if compared is None else "none_shared"


def require_reviewer(db: sqlite3.Connection, actor: str, task: sqlite3.Row) -> None:
    """Allow the assigned reviewer or any pool member who may review this task's work."""
    if actor not in (reviewer_pool(db, task) or (task["reviewer"],)):
        raise NotAllowed("Identity cannot perform this action")
    reason = reviewer_refusal(db, actor, task)
    if reason is not None:
        raise refused(reason)


def ready(db: sqlite3.Connection, actor: str, channel: str | None, limit: int) -> Iterator[sqlite3.Row]:
    """Yield eligible tasks in assignment order, applying the limit after overlap checks."""
    rows = db.execute(
        f"""
        SELECT t.*, 'task' AS kind, (SELECT data FROM events WHERE thread_id=t.id AND type='task.create'
             ORDER BY id LIMIT 1) AS brief_event
        FROM tasks t {_JOINS}
        WHERE t.state='ready' AND (:channel IS NULL OR t.channel=:channel) AND ({_refusal(db)}) IS NULL
        ORDER BY (t.builder IS NULL), t.id
    """,
        {"actor": actor, "channel": channel, "first": True},
    )
    reserved: dict[str, _Reservations] = {}
    for row in rows:
        if row["owned_files"] != "[]":
            task_channel = row["channel"]
            index = reserved.get(task_channel)
            if index is None:
                index = reserved[task_channel] = _reservations(db, task_channel, reservations_only=True)
            keys = index.keys_by_task.get(row["id"])
            if keys is None:
                keys = _keys(json.loads(row["owned_files"]))
            if index.overlaps(keys, exclude=row["id"]):
                continue
        yield row
        limit -= 1
        if limit <= 0:
            return


_MAX_OWNED_PATH_BYTES = 1024
_MAX_OWNED_PATH_COMPONENTS = 64


def _path_bytes(value: str) -> int:
    return len(value.encode("utf-8", errors="surrogatepass"))


def _relative(value: str) -> PurePosixPath | None:
    path = PurePosixPath(value)
    if not value or path.is_absolute() or ".." in path.parts or "\0" in value:
        return None
    return path


def paths(values: Sequence[str]) -> list[str]:
    """Validate new ownership and preserve the submitted case for display."""
    normalized = []
    for value in values:
        if _path_bytes(value) > _MAX_OWNED_PATH_BYTES:
            raise TooLarge(f"Owned path exceeds {_MAX_OWNED_PATH_BYTES:,} bytes", limit=_MAX_OWNED_PATH_BYTES)
        path = _relative(value)
        if path is None:
            raise InvalidInput("Expected a repository-relative owned path")
        if len(path.parts) > _MAX_OWNED_PATH_COMPONENTS:
            raise TooLarge(
                f"Owned path exceeds {_MAX_OWNED_PATH_COMPONENTS} components", limit=_MAX_OWNED_PATH_COMPONENTS,
            )
        normalized.append(str(path))
    return normalized


def grant_path(value: str) -> str:
    """Validate the literal repository path accepted by a builder's self-grant."""
    _check_text(value, limit=_MAX_OWNED_PATH_BYTES)
    if (
        value != value.strip()
        or not value.isprintable()
        or any(char in "*?[]\\" or category(char) == "Cf" for char in value)
        or PureWindowsPath(value).drive
        or any(forbidden_path_part(part) for part in value.split("/"))
    ):
        raise InvalidInput("Expected one literal repository-relative owned path")
    return paths((value,))[0]


_PathKey = tuple[str, ...]
_Keys = tuple[set[_PathKey], set[str]]


def _keys(values: Sequence[str]) -> _Keys:
    relative: set[_PathKey] = set()
    opaque: set[str] = set()
    for value in values:
        path = _relative(value) if _path_bytes(value) <= _MAX_OWNED_PATH_BYTES else None
        if path is None or len(path.parts) > _MAX_OWNED_PATH_COMPONENTS:
            opaque.add(value)
        else:
            relative.add(tuple(normalize("NFD", normalize("NFD", part).casefold()) for part in path.parts))
    return relative, opaque


def _has_other(owners: set[int] | None, exclude: int | None) -> bool:
    if not owners:
        return False
    return len(owners) > 1 or exclude not in owners


class _PathNode:
    def __init__(self) -> None:
        self.children: dict[str, _PathNode] = {}
        self.exact: set[int] = set()
        self.subtree: set[int] = set()


class _Reservations:
    def __init__(self) -> None:
        self.root = _PathNode()
        self.opaque: dict[str, set[int]] = {}
        self.keys_by_task: dict[int, _Keys] = {}

    def add(self, task: int, keys: _Keys) -> None:
        self.keys_by_task[task] = keys
        relative, opaque = keys
        for path in relative:
            node = self.root
            node.subtree.add(task)
            for component in path:
                child = node.children.get(component)
                if child is None:
                    child = node.children[component] = _PathNode()
                node = child
                node.subtree.add(task)
            node.exact.add(task)
        for text in opaque:
            self.opaque.setdefault(text, set()).add(task)

    def _path_owners(self, path: _PathKey, exclude: int | None) -> set[int] | None:
        node = self.root
        for component in path:
            if _has_other(node.exact, exclude):
                return node.exact
            child = node.children.get(component)
            if child is None:
                return None
            node = child
        return node.subtree if _has_other(node.subtree, exclude) else None

    def overlaps(self, keys: _Keys, *, exclude: int | None) -> bool:
        return self.overlapping_tasks(keys, exclude=exclude) is not None

    def overlapping_tasks(self, keys: _Keys, *, exclude: int | None) -> set[int] | None:
        relative, opaque = keys
        for path in relative:
            if (owners := self._path_owners(path, exclude)) is not None:
                return owners
        for text in opaque:
            owners = self.opaque.get(text)
            if _has_other(owners, exclude):
                return owners
        return None


def _reservations(
    db: sqlite3.Connection, channel: str, *, exclude: int | None = None, reservations_only: bool,
) -> _Reservations:
    # Non-ready work reserves its files even when paused before the first claim.
    rows = db.execute(
        """
        SELECT id, owned_files FROM tasks AS t
        WHERE channel = :channel AND id IS NOT :exclude
          AND state != 'backlog' AND state NOT IN (SELECT value FROM json_each(:closed))
          AND owned_files != '[]'
          AND (NOT :reservations_only OR state != 'ready' OR EXISTS (
              SELECT 1 FROM claims WHERE task_id = t.id AND superseded = 0
          ))
        """,
        {
            "channel": channel, "exclude": exclude, "closed": closed_states_json(),
            "reservations_only": reservations_only,
        },
    )
    index = _Reservations()
    for row in rows:
        index.add(row["id"], _keys(json.loads(row["owned_files"])))
    return index


def check_files(
    db: sqlite3.Connection,
    channel: str,
    owned: Sequence[str],
    *,
    exclude: int | None = None,
    reservations_only: bool = False,
) -> None:
    """Reject an owned path that overlaps another relevant task in the channel."""
    if not owned:
        return
    owners = _reservations(
        db, channel, exclude=exclude, reservations_only=reservations_only,
    ).overlapping_tasks(_keys(owned), exclude=exclude)
    if owners is not None:
        task_id = f"T{min(owner for owner in owners if owner != exclude)}"
        raise FilesOverlap(f"Owned path overlaps {task_id}", task_id=task_id)
