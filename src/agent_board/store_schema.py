"""Versioned SQLite DDL for fresh boards and migration steps."""

from . import store_directed_index
from .store_identity import IDENTITY_SCHEMA
from .store_wake_drains import WAKE_READ_DRAINS_DDL

SCHEMA_VERSION = 19

# Freeze the v4 definitions. Later migrations extend them through new DDL.

MEMBER_INDEX = "CREATE INDEX team_members_by_team ON team_members(channel,team,agent)"

BOARD_CONTROL_TABLE = """CREATE TABLE board_control (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    channel TEXT NOT NULL REFERENCES channels(channel)
)"""

THREAD_TABLE_V4 = """CREATE TABLE threads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL REFERENCES channels(channel),
    kind TEXT NOT NULL CHECK(kind IN ('task', 'room')),
    name TEXT,
    CHECK ((kind = 'room') = (name IS NOT NULL)),
    UNIQUE(channel, name),
    UNIQUE(id, channel)
)"""

CHANNEL_TABLES = (
    """CREATE TABLE channels (
    channel TEXT PRIMARY KEY NOT NULL,
    lead TEXT REFERENCES agents(name),
    generation INTEGER NOT NULL DEFAULT 0,
    git_dir TEXT,
    repo TEXT,
    branch TEXT
)""",
    BOARD_CONTROL_TABLE,
    """CREATE TABLE teams (
    channel TEXT NOT NULL REFERENCES channels(channel),
    name TEXT NOT NULL,
    coordinator TEXT REFERENCES agents(name),
    generation INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(channel, name)
)""",
    """CREATE TABLE team_members (
    channel TEXT NOT NULL,
    agent TEXT NOT NULL REFERENCES agents(name),
    team TEXT NOT NULL,
    PRIMARY KEY(channel, agent),
    FOREIGN KEY(channel, team) REFERENCES teams(channel, name)
)""",
    MEMBER_INDEX,
    THREAD_TABLE_V4,
)

TASK_TABLE = """
CREATE TABLE {table} (
    id INTEGER PRIMARY KEY REFERENCES threads(id),
    channel TEXT NOT NULL,
    builder TEXT REFERENCES agents(name),
    reviewer TEXT REFERENCES agents(name),
    worktree TEXT,
    owned_files TEXT NOT NULL,
    state TEXT NOT NULL,
    resume_state TEXT,
    review_commit TEXT,
    merged_commit TEXT,
    review_request_id INTEGER REFERENCES events(id),
    team TEXT,
    task_group TEXT,
    brief_path TEXT,
    FOREIGN KEY(channel, team) REFERENCES teams(channel, name),
    FOREIGN KEY(id, channel) REFERENCES threads(id, channel)
);
"""

EVENT_TABLE = """
CREATE TABLE {table} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL REFERENCES threads(id),
    type TEXT NOT NULL,
    author TEXT REFERENCES agents(name),
    state TEXT NOT NULL,
    created_at REAL NOT NULL,
    cause INTEGER REFERENCES events(id),
    data TEXT NOT NULL
);
"""

QUESTION_TABLE = """
CREATE TABLE {table} (
    id INTEGER PRIMARY KEY,
    thread_id INTEGER NOT NULL REFERENCES threads(id),
    asker TEXT NOT NULL REFERENCES agents(name),
    target TEXT NOT NULL,
    question TEXT NOT NULL,
    ask_event_id INTEGER REFERENCES events(id),
    answer_event_id INTEGER REFERENCES events(id),
    route TEXT NOT NULL CHECK (route IN ('lead', 'team', 'agent')),
    route_name TEXT,
    CHECK ((route = 'lead') = (route_name IS NULL))
);
"""

THREAD_INDEXES = (
    """CREATE INDEX IF NOT EXISTS tasks_ready ON tasks(builder, channel, id) WHERE state = 'ready'""",
    """CREATE INDEX IF NOT EXISTS tasks_by_channel ON tasks(channel, id)""",
    """CREATE INDEX IF NOT EXISTS events_by_thread ON events(thread_id, id)""",
    """CREATE INDEX IF NOT EXISTS thread_posters ON events(thread_id, author)
    WHERE type IN ('task.create', 'post')""",
    """CREATE INDEX IF NOT EXISTS questions_open ON questions(thread_id, id) WHERE answer_event_id IS NULL""",
)

WORK_TABLES = (
    """CREATE TABLE IF NOT EXISTS claims (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    agent TEXT NOT NULL REFERENCES agents(name),
    worktree TEXT NOT NULL,
    lease_until REAL,
    superseded INTEGER NOT NULL DEFAULT 0 CHECK (superseded IN (0, 1))
)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS claims_current ON claims(task_id) WHERE superseded = 0""",
    """CREATE INDEX IF NOT EXISTS claims_by_agent ON claims(agent, task_id)""",
    """CREATE INDEX IF NOT EXISTS claims_due ON claims(lease_until) WHERE superseded = 0""",
    """CREATE TABLE IF NOT EXISTS inbox (
    agent TEXT NOT NULL REFERENCES agents(name),
    event_id INTEGER NOT NULL REFERENCES events(id),
    acked_at REAL,
    handover INTEGER NOT NULL DEFAULT 0 CHECK (handover IN (0, 1)),
    PRIMARY KEY (agent, event_id)
)""",
    """CREATE INDEX IF NOT EXISTS inbox_unacked ON inbox(agent, event_id) WHERE acked_at IS NULL""",
    """CREATE INDEX IF NOT EXISTS inbox_recipients ON inbox(event_id, agent)""",
    """CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    question TEXT NOT NULL,
    recommendation TEXT NOT NULL,
    options TEXT NOT NULL,
    ask_event_id INTEGER REFERENCES events(id),
    answer TEXT,
    answer_event_id INTEGER REFERENCES events(id)
)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS decisions_open ON decisions(task_id) WHERE answer_event_id IS NULL""",
    """CREATE INDEX IF NOT EXISTS decisions_open_by_event
    ON decisions(ask_event_id) WHERE answer_event_id IS NULL""",
    """CREATE TABLE IF NOT EXISTS verdicts (
    request_id INTEGER PRIMARY KEY REFERENCES events(id),
    event_id INTEGER NOT NULL UNIQUE REFERENCES events(id),
    commit_sha TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('pass', 'findings')),
    findings TEXT NOT NULL DEFAULT '[]'
)""",
    """CREATE TABLE IF NOT EXISTS action_results (
    agent TEXT NOT NULL REFERENCES agents(name),
    cause INTEGER NOT NULL REFERENCES events(id),
    action TEXT NOT NULL,
    result_event_id INTEGER NOT NULL REFERENCES events(id),
    PRIMARY KEY (agent, cause, action)
)""",
)

SCHEMA_V4 = (
    *IDENTITY_SCHEMA,
    *CHANNEL_TABLES,
    TASK_TABLE.format(table="tasks"),
    EVENT_TABLE.format(table="events"),
    QUESTION_TABLE.format(table="questions"),
    *THREAD_INDEXES,
    *WORK_TABLES,
)

WAKE_TARGET_TABLE = """CREATE TABLE wake_targets (
    agent TEXT PRIMARY KEY REFERENCES agents(name),
    method TEXT NOT NULL CHECK (method IN ({methods})),
    thread_uuid TEXT UNIQUE,
    state TEXT NOT NULL CHECK (state IN ('pending','approved','verified','stale','off','failed')),
    session_handle TEXT,
    approved_by TEXT REFERENCES agents(name),
    nonce_hash TEXT,
    nonce_until REAL,
    set_at REAL NOT NULL,
    CHECK (({bound_method}) = (thread_uuid IS NOT NULL))
)"""

WAKE_TARGET_V5 = WAKE_TARGET_TABLE.format(
    methods="'codex_queue','parent','none'", bound_method="method = 'codex_queue'",
)
WAKE_TARGET_V12 = WAKE_TARGET_TABLE.format(
    methods="'codex_queue','claude_channel','parent','none'",
    bound_method="method IN ('codex_queue','claude_channel')",
)
WAKE_TARGET_V19 = WAKE_TARGET_TABLE.format(
    methods="'codex_queue','claude_channel','opencode_session','parent','none'",
    bound_method="method IN ('codex_queue','claude_channel','opencode_session')",
)

V5_TABLES = (
    """CREATE TABLE pickups (
    id INTEGER PRIMARY KEY,
    request_id INTEGER NOT NULL REFERENCES events(id),
    thread_id INTEGER NOT NULL REFERENCES threads(id),
    kind TEXT NOT NULL CHECK (kind IN ('review','question','decision','assignment')),
    slot INTEGER NOT NULL DEFAULT 0,
    key TEXT NOT NULL,
    target TEXT REFERENCES agents(name),
    armed_at REAL NOT NULL,
    paused_at REAL,
    paused_s REAL NOT NULL DEFAULT 0,
    stage INTEGER NOT NULL DEFAULT 0 CHECK (stage BETWEEN 0 AND 3),
    next_due REAL,
    wake_due REAL,
    pickup_event_id INTEGER REFERENCES events(id),
    closed_at REAL,
    closed_reason TEXT CHECK (closed_reason IN ('picked','answered','superseded','done','retargeted')),
    CHECK ((closed_at IS NULL) = (closed_reason IS NULL))
)""",
    "CREATE UNIQUE INDEX pickups_one_open ON pickups(request_id, slot) WHERE closed_at IS NULL",
    "CREATE INDEX pickups_due ON pickups(next_due, id) WHERE closed_at IS NULL AND paused_at IS NULL",
    "CREATE INDEX pickups_open_thread ON pickups(thread_id) WHERE closed_at IS NULL",
    "CREATE INDEX pickups_owner ON pickups(armed_at, id) WHERE closed_at IS NULL AND stage = 3",
    """CREATE TABLE pickup_nudges (
    pickup_id INTEGER NOT NULL REFERENCES pickups(id),
    stage INTEGER NOT NULL,
    event_id INTEGER NOT NULL UNIQUE REFERENCES events(id),
    PRIMARY KEY (pickup_id, stage)
)""",
    """CREATE TABLE parent_copies (
    parent TEXT NOT NULL REFERENCES agents(name),
    event_id INTEGER NOT NULL REFERENCES events(id),
    for_agent TEXT NOT NULL REFERENCES agents(name),
    PRIMARY KEY (parent, event_id, for_agent)
)""",
    WAKE_TARGET_V5,
    """CREATE TABLE wake_attempts (
    id INTEGER PRIMARY KEY,
    pickup_id INTEGER REFERENCES pickups(id),
    stage TEXT NOT NULL CHECK (stage IN ('W','1','H') AND (stage = 'H') = (pickup_id IS NULL)),
    agent TEXT NOT NULL REFERENCES agents(name),
    at REAL NOT NULL,
    exit_code INTEGER,
    state TEXT NOT NULL CHECK (state IN ('reserved','dispatching','sent','failed','timeout',
        'rate_limited','unavailable','cancelled','ambiguous','skipped_late')),
    UNIQUE (pickup_id, stage)
)""",
    "CREATE INDEX wake_by_agent ON wake_attempts(agent, at)",
    "CREATE INDEX wake_by_time ON wake_attempts(at)",
)

SCHEMA_V5 = (*SCHEMA_V4, *V5_TABLES)

EVENT_BOARD_TRIGGERS = (
    """CREATE TRIGGER events_insert_board AFTER INSERT ON events
    BEGIN
        INSERT INTO event_boards(event_id, board)
        VALUES (NEW.id, (SELECT channel FROM threads WHERE id=NEW.thread_id));
    END""",
    """CREATE TRIGGER threads_immutable_channel BEFORE UPDATE OF channel ON threads
    WHEN NEW.channel IS NOT OLD.channel
    BEGIN
        SELECT RAISE(ABORT, 'immutable_thread_channel');
    END""",
    """CREATE TRIGGER events_immutable_thread BEFORE UPDATE OF thread_id ON events
    WHEN NEW.thread_id IS NOT OLD.thread_id
    BEGIN
        SELECT RAISE(ABORT, 'immutable_event_thread');
    END""",
)

V6_TABLES = (
    """CREATE TABLE event_boards (
    event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
    board TEXT NOT NULL REFERENCES channels(channel)
)""",
    "CREATE INDEX events_by_board ON event_boards(board, event_id)",
    *EVENT_BOARD_TRIGGERS,
    "CREATE INDEX tasks_by_state ON tasks(state, id)",
    "CREATE INDEX tasks_by_channel_state ON tasks(channel, state, id)",
    "CREATE INDEX questions_open_by_event ON questions(ask_event_id) WHERE answer_event_id IS NULL",
)

SCHEMA_V6 = (*SCHEMA_V5, *V6_TABLES)


# Only rooms have a thread name. A document title lives in docs.
THREAD_TABLE_V7 = """CREATE TABLE "{table}" (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL REFERENCES channels(channel),
    kind TEXT NOT NULL CHECK(kind IN ('task', 'room', 'doc')),
    name TEXT,
    CHECK ((kind = 'room') = (name IS NOT NULL)),
    UNIQUE(channel, name),
    UNIQUE(id, channel)
)"""

V7_TABLES = (
    # REPLACE deletes the old row, bypassing the v6 UPDATE guard.
    """CREATE TRIGGER threads_guard_replacement BEFORE INSERT ON threads
    WHEN EXISTS (SELECT 1 FROM threads WHERE id=NEW.id AND channel IS NOT NEW.channel)
    BEGIN
        SELECT RAISE(ABORT, 'immutable_thread_channel');
    END""",
    """CREATE TABLE docs (
    thread_id INTEGER PRIMARY KEY, channel TEXT NOT NULL, title TEXT NOT NULL, space TEXT,
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','in_review','approved','superseded')),
    current_version INTEGER NOT NULL, review_version INTEGER, approved_version INTEGER,
    approval_decision INTEGER REFERENCES decisions(id), superseded_by INTEGER REFERENCES docs(thread_id),
    reviewer TEXT REFERENCES agents(name), review_request_id INTEGER REFERENCES events(id),
    open_comments INTEGER NOT NULL DEFAULT 0 CHECK(open_comments>=0),
    UNIQUE(thread_id,channel), FOREIGN KEY(thread_id,channel) REFERENCES threads(id,channel)
)""",
    "CREATE INDEX docs_board ON docs(channel,thread_id)",
    "CREATE INDEX docs_status ON docs(channel,status,thread_id)",
    "CREATE INDEX docs_owner_status ON docs(status,thread_id)",
    "CREATE INDEX doc_review_requests ON events(thread_id,json_extract(data,'$.version'),id) WHERE type='doc.review.request'",
    """CREATE TABLE doc_versions (
    doc_id INTEGER NOT NULL, channel TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0),
    base_version INTEGER, author TEXT NOT NULL REFERENCES agents(name),
    reason TEXT NOT NULL CHECK(length(CAST(reason AS BLOB))<=200), cause TEXT,
    created_at REAL NOT NULL, body TEXT NOT NULL CHECK(length(CAST(body AS BLOB))<=262144),
    sha256 TEXT NOT NULL CHECK(length(sha256)=64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
    source TEXT NOT NULL CHECK(source IN ('upload','repo','restore')), repo TEXT, path TEXT, commit_sha TEXT,
    source_author TEXT REFERENCES agents(name),
    event_id INTEGER NOT NULL REFERENCES events(id),
    CHECK ((source='restore') = (source_author IS NOT NULL)),
    PRIMARY KEY(doc_id,version), FOREIGN KEY(doc_id,channel) REFERENCES docs(thread_id,channel)
)""",
    "CREATE INDEX doc_versions_by_author ON doc_versions(doc_id, author, version)",
    "CREATE INDEX doc_versions_by_source_author ON doc_versions(doc_id, source_author, version) WHERE source_author IS NOT NULL",
    """CREATE TRIGGER doc_versions_no_update BEFORE UPDATE ON doc_versions
    BEGIN
        SELECT RAISE(ABORT, 'immutable_doc_version');
    END""",
    """CREATE TRIGGER doc_versions_no_delete BEFORE DELETE ON doc_versions
    BEGIN
        SELECT RAISE(ABORT, 'immutable_doc_version');
    END""",
    # REPLACE can delete a version via either unique key without firing a DELETE trigger.
    """CREATE TRIGGER doc_versions_no_replace BEFORE INSERT ON doc_versions
    WHEN EXISTS (SELECT 1 FROM doc_versions WHERE doc_id=NEW.doc_id AND version=NEW.version)
      OR EXISTS (SELECT 1 FROM doc_versions WHERE rowid=NEW.rowid)
    BEGIN
        SELECT RAISE(ABORT, 'immutable_doc_version');
    END""",
    """CREATE TABLE doc_comments (
    id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL, channel TEXT NOT NULL, version INTEGER NOT NULL,
    anchor TEXT, quote TEXT, quote_sha256 TEXT, parent_id INTEGER, author TEXT NOT NULL REFERENCES agents(name),
    event_id INTEGER NOT NULL REFERENCES events(id), status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','resolved')),
    resolved_by TEXT REFERENCES agents(name), resolved_at REAL,
    UNIQUE(id,doc_id), FOREIGN KEY(parent_id,doc_id) REFERENCES doc_comments(id,doc_id),
    FOREIGN KEY(doc_id,version) REFERENCES doc_versions(doc_id,version),
    FOREIGN KEY(doc_id,channel) REFERENCES docs(thread_id,channel)
)""",
    "CREATE INDEX doc_comments_top ON doc_comments(doc_id,id) WHERE parent_id IS NULL AND status='open'",
    "CREATE INDEX doc_comments_replies ON doc_comments(parent_id,id) WHERE parent_id IS NOT NULL",
)

SCHEMA_V7 = (
    *(THREAD_TABLE_V7.format(table="threads") if ddl == THREAD_TABLE_V4 else ddl for ddl in SCHEMA_V6),
    *V7_TABLES,
)

V8_INDEXES = (
    "CREATE INDEX docs_channel_space ON docs(channel,space,thread_id)",
    "CREATE INDEX docs_space ON docs(space,thread_id)",
    "CREATE INDEX doc_roots ON doc_comments(doc_id,id) WHERE parent_id IS NULL",
    "CREATE INDEX doc_roots_status ON doc_comments(doc_id,status,id) WHERE parent_id IS NULL",
    "CREATE INDEX doc_roots_anchor ON doc_comments(doc_id,version,anchor,quote_sha256,id,status) WHERE parent_id IS NULL",
)

SCHEMA_V8 = (*SCHEMA_V7, *V8_INDEXES)
AGENTS_V9 = """CREATE TABLE IF NOT EXISTS agents (
    name TEXT PRIMARY KEY NOT NULL CHECK (
        instr(name, char(0)) = 0 AND length(name) BETWEEN 1 AND 32 AND name NOT GLOB '*[^a-z0-9-]*'
        AND name NOT LIKE '-%' AND name NOT LIKE '%-' AND name != 'coordinator'
    ),
    kind TEXT NOT NULL CHECK (kind IN ('owner','claude','codex','cursor','opencode','other')
        AND (kind = 'owner') = (name = 'owner')),
    channels TEXT NOT NULL,
    joined_by TEXT REFERENCES agents(name),
    owner_hash TEXT CHECK ((name = 'owner') = (owner_hash IS NOT NULL)),
    tool_name TEXT CHECK (tool_name IS NULL OR (kind = 'other' AND typeof(tool_name) = 'text'
        AND instr(tool_name, char(0)) = 0 AND length(tool_name) BETWEEN 1 AND 40
        AND tool_name NOT GLOB '*[^A-Za-z0-9 .-]*'))
)"""
SCHEMA_V9 = (AGENTS_V9, *SCHEMA_V8[1:])

V10_SLOTS = (
    """CREATE TABLE slot_tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        agent TEXT NOT NULL REFERENCES agents(name),
        room INTEGER NOT NULL REFERENCES threads(id),
        ttl INTEGER NOT NULL CHECK (ttl > 0),
        held INTEGER NOT NULL CHECK (held IN (0,1)),
        expires_at REAL NOT NULL,
        UNIQUE(name,agent)
    )""",
    "CREATE UNIQUE INDEX slot_holder ON slot_tickets(name) WHERE held=1",
    "CREATE INDEX slot_fifo ON slot_tickets(name,id)",
    "CREATE INDEX slot_expiry ON slot_tickets(expires_at)",
    """CREATE TABLE slot_requests (
        ticket INTEGER PRIMARY KEY REFERENCES slot_tickets(id) ON DELETE CASCADE,
        wait_until REAL NOT NULL,
        attempt TEXT
    )""",
    """CREATE INDEX slot_holder_history ON events(json_extract(data,'$.slot'),json_extract(data,'$.holder'),id DESC)
       WHERE type IN ('slot.take','slot.release','slot.expire')""",
    "CREATE INDEX slot_agent_tickets ON slot_tickets(agent)",
)
SCHEMA_V10 = (*SCHEMA_V9, *V10_SLOTS)
SCHEMA_V11 = (*SCHEMA_V10, *store_directed_index.DDL)
SCHEMA_V12 = tuple(WAKE_TARGET_V12 if ddl == WAKE_TARGET_V5 else ddl for ddl in SCHEMA_V11)

ATTACHMENT_TABLES = (
    """CREATE TABLE attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE RESTRICT,
    ordinal INTEGER NOT NULL CHECK (typeof(ordinal) = 'integer' AND ordinal BETWEEN 1 AND 5),
    filename TEXT NOT NULL CHECK (typeof(filename) = 'text' AND length(CAST(filename AS BLOB)) BETWEEN 1 AND 120),
    media_type TEXT NOT NULL CHECK (media_type IN (
        'image/png', 'image/jpeg', 'image/webp', 'image/gif',
        'application/pdf', 'text/markdown', 'text/plain',
        'application/json', 'text/csv', 'text/x-diff'
    )),
    byte_size INTEGER NOT NULL CHECK (typeof(byte_size) = 'integer' AND byte_size BETWEEN 1 AND 10000000),
    sha256 BLOB NOT NULL CHECK (typeof(sha256) = 'blob' AND length(sha256) = 32),
    pruned_at REAL,
    UNIQUE (event_id, ordinal)
)""",
    """CREATE INDEX attachments_live_digest
    ON attachments(sha256) WHERE pruned_at IS NULL""",
    """CREATE TABLE attachment_board_usage (
    channel TEXT PRIMARY KEY NOT NULL REFERENCES channels(channel) ON DELETE RESTRICT,
    live_bytes INTEGER NOT NULL CHECK (typeof(live_bytes) = 'integer' AND live_bytes >= 0),
    live_count INTEGER NOT NULL CHECK (typeof(live_count) = 'integer' AND live_count >= 0)
)""",
)
SCHEMA_V13 = (*SCHEMA_V12, *ATTACHMENT_TABLES)

# v14: provenance columns stay unchecked so a later transport needs no events rebuild; the
# writer validates the value. Rows written before v14 read as 'unknown'.
PROVENANCE_COLUMNS = (
    "ALTER TABLE events ADD COLUMN via TEXT NOT NULL DEFAULT 'unknown'",
    "ALTER TABLE events ADD COLUMN connection TEXT",
)
V14_TABLES = (
    """CREATE TABLE connections (
    id TEXT PRIMARY KEY NOT NULL CHECK (length(id) = 14 AND id GLOB 'c-*' AND substr(id, 3) NOT GLOB '*[^0-9a-f]*'),
    secret_hash TEXT NOT NULL CHECK (length(secret_hash) = 64),
    opened_at REAL NOT NULL,
    last_used REAL NOT NULL
)""",
    "CREATE INDEX connections_by_use ON connections(last_used)",
    """CREATE TABLE op_keys (
    actor TEXT NOT NULL,
    op TEXT NOT NULL CHECK (op IN ('post','ask','join','resume')),
    key TEXT NOT NULL CHECK (length(key) BETWEEN 1 AND 64),
    digest TEXT NOT NULL CHECK (length(digest) = 64),
    event_id INTEGER REFERENCES events(id),
    result_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (actor, op, key)
)""",
    "CREATE INDEX op_keys_by_age ON op_keys(created_at)",
)
SCHEMA_V14 = (*SCHEMA_V13, *PROVENANCE_COLUMNS, *V14_TABLES)

CHANNEL_V15_COLUMNS = (
    "ALTER TABLE channels ADD COLUMN repo_id TEXT "
    "CHECK (repo_id IS NULL OR (typeof(repo_id) = 'text' AND length(repo_id) = 32 AND repo_id NOT GLOB '*[^0-9a-f]*'))",
)

# Generation zero is unverified. Keep the floor on rebind so an old receipt can never name the next binding.
WAKE_TARGET_V15_COLUMNS = (
    "ALTER TABLE wake_targets ADD COLUMN generation INTEGER NOT NULL DEFAULT 0 "
    "CHECK (typeof(generation) = 'integer' AND generation >= 0)",
    "ALTER TABLE wake_targets ADD COLUMN generation_floor INTEGER NOT NULL DEFAULT 0 "
    "CHECK (typeof(generation_floor) = 'integer' AND generation_floor >= 0 AND generation IN (0,generation_floor))",
    "ALTER TABLE wake_targets ADD COLUMN channel TEXT REFERENCES channels(channel)",
    "ALTER TABLE wake_targets ADD COLUMN repo_id TEXT "
    "CHECK (repo_id IS NULL OR (typeof(repo_id) = 'text' AND length(repo_id) = 32 AND repo_id NOT GLOB '*[^0-9a-f]*'))",
    "ALTER TABLE wake_targets ADD COLUMN expires_at REAL "
    "CHECK (expires_at IS NULL OR (typeof(expires_at) = 'real' AND expires_at >= 0)) "
    "CHECK (generation = 0 OR (channel IS NOT NULL AND repo_id IS NOT NULL AND expires_at IS NOT NULL))",
)

# Future wake_targets rebuilds must account for the incoming wake_dispatch foreign key.
V15_TABLES = (
    """CREATE TRIGGER channels_repo_id_insert AFTER INSERT ON channels
    WHEN NEW.git_dir IS NOT NULL AND NEW.repo_id IS NULL
    BEGIN
        UPDATE channels SET repo_id=lower(hex(randomblob(16))) WHERE channel=NEW.channel;
    END""",
    """CREATE TRIGGER channels_repo_id_attach AFTER UPDATE OF git_dir ON channels
    WHEN NEW.git_dir IS NOT NULL AND NEW.repo_id IS NULL
    BEGIN
        UPDATE channels SET repo_id=lower(hex(randomblob(16))) WHERE channel=NEW.channel;
    END""",
    """CREATE TRIGGER channels_repo_id_stable BEFORE UPDATE OF repo_id ON channels
    WHEN OLD.repo_id IS NOT NULL AND NEW.repo_id IS NOT OLD.repo_id
    BEGIN
        SELECT RAISE(ABORT, 'channel repository id cannot change');
    END""",
    """CREATE TABLE wake_dispatch (
    agent TEXT NOT NULL REFERENCES wake_targets(agent) ON DELETE CASCADE,
    generation INTEGER NOT NULL CHECK (typeof(generation) = 'integer' AND generation > 0),
    newest_event_id INTEGER REFERENCES events(id),
    notified_event_id INTEGER REFERENCES events(id),
    received_event_id INTEGER REFERENCES events(id),
    state TEXT NOT NULL CHECK (state IN ('idle','queued','dispatching','sent','uncertain',
        'deferred','needs_permission','failed','expired','revoked')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (typeof(attempt_count) = 'integer' AND attempt_count >= 0),
    retry_at REAL CHECK (retry_at IS NULL OR (typeof(retry_at) = 'real' AND retry_at >= 0)),
    lease_until REAL CHECK (lease_until IS NULL OR (typeof(lease_until) = 'real' AND lease_until >= 0)),
    sent_at REAL,
    received_at REAL,
    PRIMARY KEY (agent, generation),
    CHECK (notified_event_id IS NULL OR (newest_event_id IS NOT NULL AND notified_event_id <= newest_event_id)),
    CHECK (received_event_id IS NULL OR (newest_event_id IS NOT NULL AND received_event_id <= newest_event_id)),
    CHECK (state NOT IN ('queued','deferred') OR retry_at IS NOT NULL),
    CHECK (state <> 'dispatching' OR lease_until IS NOT NULL)
)""",
    "CREATE INDEX wake_dispatch_due ON wake_dispatch(state,retry_at)",
    "CREATE UNIQUE INDEX wake_dispatch_active_binding ON wake_dispatch(agent) WHERE state NOT IN ('expired','revoked','failed')",
    """CREATE TRIGGER wake_target_generation_floor BEFORE UPDATE OF generation,generation_floor ON wake_targets
    WHEN NEW.generation_floor < OLD.generation_floor
        OR (NEW.generation = 0 AND NEW.generation_floor <> OLD.generation_floor)
        OR (NEW.generation <> OLD.generation AND NEW.generation > 0
            AND (OLD.generation <> 0 OR NEW.generation <> OLD.generation_floor + 1))
        OR (NEW.generation = 0 AND OLD.generation > 0
            AND (NEW.channel IS NOT NULL OR NEW.repo_id IS NOT NULL OR NEW.expires_at IS NOT NULL))
    BEGIN
        SELECT RAISE(ABORT, 'wake generation must advance or be cleared with its binding');
    END""",
    """CREATE TRIGGER wake_target_generation_update AFTER UPDATE OF generation ON wake_targets
    WHEN OLD.generation > 0 AND NEW.generation <> OLD.generation
    BEGIN
        UPDATE wake_dispatch SET state='expired', retry_at=NULL, lease_until=NULL
            WHERE agent=OLD.agent AND generation=OLD.generation AND state NOT IN ('expired','revoked','failed');
    END""",
    """CREATE TRIGGER wake_target_rebind AFTER UPDATE OF method,thread_uuid,session_handle ON wake_targets
    WHEN OLD.generation > 0 AND (NEW.method IS NOT OLD.method
        OR NEW.thread_uuid IS NOT OLD.thread_uuid OR NEW.session_handle IS NOT OLD.session_handle)
    BEGIN
        UPDATE wake_targets SET generation=0, channel=NULL, repo_id=NULL, expires_at=NULL WHERE agent=NEW.agent;
    END""",
    """CREATE TABLE wake_dispatch_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL,
    generation INTEGER NOT NULL,
    event_id INTEGER NOT NULL REFERENCES events(id),
    at REAL NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('dispatching','sent','failed','uncertain','needs_permission','deferred','cancelled')),
    FOREIGN KEY (agent, generation) REFERENCES wake_dispatch(agent, generation) ON DELETE CASCADE
)""",
    "CREATE INDEX wake_dispatch_attempts_by_binding ON wake_dispatch_attempts(agent,generation,at)",
    "CREATE INDEX wake_dispatch_attempts_by_age ON wake_dispatch_attempts(at)",
    """CREATE TABLE wake_dispatch_pauses (
    thread_id INTEGER NOT NULL REFERENCES threads(id),
    agent_low TEXT NOT NULL REFERENCES agents(name),
    agent_high TEXT NOT NULL REFERENCES agents(name),
    window_started_at REAL NOT NULL,
    send_count INTEGER NOT NULL CHECK (typeof(send_count) = 'integer' AND send_count >= 0),
    last_sender TEXT NOT NULL CHECK (last_sender IN (agent_low,agent_high)),
    last_state_event_id INTEGER REFERENCES events(id),
    paused_at REAL,
    PRIMARY KEY (thread_id, agent_low, agent_high),
    CHECK (agent_low < agent_high)
)""",
)

SCHEMA_V15 = (*SCHEMA_V14, *CHANNEL_V15_COLUMNS, *WAKE_TARGET_V15_COLUMNS, *V15_TABLES)

V16_TABLES = (
    *WAKE_READ_DRAINS_DDL,
    """CREATE TABLE wake_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL,
    generation INTEGER NOT NULL,
    through_event_id INTEGER NOT NULL REFERENCES events(id),
    open_count INTEGER NOT NULL CHECK (typeof(open_count)='integer' AND open_count>0),
    baseline_at REAL NOT NULL,
    ended_at REAL CHECK (ended_at IS NULL OR typeof(ended_at)='real'),
    due_at REAL NOT NULL,
    sent_at REAL CHECK (sent_at IS NULL OR typeof(sent_at)='real'),
    transport_retries INTEGER NOT NULL DEFAULT 0 CHECK (typeof(transport_retries)='integer' AND transport_retries BETWEEN 0 AND 2),
    step INTEGER NOT NULL CHECK (typeof(step)='integer' AND step BETWEEN 0 AND 3),
    state TEXT NOT NULL CHECK (state IN ('queued','sent','settled','cancelled')),
    CHECK (state<>'sent' OR sent_at IS NOT NULL),
    FOREIGN KEY (agent,generation) REFERENCES wake_dispatch(agent,generation) ON DELETE CASCADE
)""",
    "CREATE UNIQUE INDEX wake_reminders_binding ON wake_reminders(agent,generation,id)",
    "CREATE INDEX wake_reminders_active_due ON wake_reminders(due_at) WHERE state IN ('queued','sent')",
    """CREATE TRIGGER wake_reminders_retire AFTER UPDATE OF state ON wake_dispatch
    WHEN NEW.state IN ('expired','revoked','failed') AND OLD.state<>NEW.state
    BEGIN
        UPDATE wake_reminders SET state='cancelled' WHERE agent=NEW.agent AND generation=NEW.generation
          AND state IN ('queued','sent');
    END""",
    "CREATE INDEX wake_reminder_prune ON wake_reminders(ended_at) WHERE state IN ('settled','cancelled')",
    "CREATE INDEX wake_pickup_hold ON pickups(request_id,target,closed_at) WHERE closed_reason='picked'",
    "CREATE INDEX wake_reminders_due ON wake_reminders(due_at) WHERE state='queued'",
    "CREATE UNIQUE INDEX wake_reminders_active ON wake_reminders(agent,generation) WHERE state IN ('queued','sent')",
    """CREATE TABLE wake_older_pass (
    agent TEXT NOT NULL,
    generation INTEGER NOT NULL,
    after_event_id INTEGER REFERENCES events(id),
    through_event_id INTEGER NOT NULL REFERENCES events(id),
    PRIMARY KEY (agent,generation),
    CHECK (after_event_id IS NULL OR after_event_id <= through_event_id),
    FOREIGN KEY (agent,generation) REFERENCES wake_dispatch(agent,generation) ON DELETE CASCADE
)""",
    # Charges belong to the agent even after the binding and its attempt history are removed.
    """CREATE TABLE wake_budget_charges (
    id INTEGER PRIMARY KEY,
    agent TEXT NOT NULL REFERENCES agents(name),
    at REAL NOT NULL,
    channel_taken INTEGER NOT NULL DEFAULT 0 CHECK (channel_taken IN (0,1)),
    dispatch_attempt_id INTEGER UNIQUE REFERENCES wake_dispatch_attempts(id) ON DELETE SET NULL,
    legacy_attempt_id INTEGER UNIQUE REFERENCES wake_attempts(id) ON DELETE SET NULL,
    CHECK (dispatch_attempt_id IS NULL OR legacy_attempt_id IS NULL)
)""",
    """CREATE TRIGGER wake_charge_source BEFORE INSERT ON wake_budget_charges
    WHEN NOT EXISTS (SELECT 1 FROM wake_dispatch_attempts WHERE id=NEW.dispatch_attempt_id AND agent=NEW.agent)
     AND NOT EXISTS (SELECT 1 FROM wake_attempts WHERE id=NEW.legacy_attempt_id AND agent=NEW.agent)
    BEGIN
        SELECT RAISE(ABORT,'charge requires its attempt');
    END""",
    """CREATE TRIGGER wake_charge_keep_source BEFORE UPDATE ON wake_budget_charges
    WHEN NEW.agent<>OLD.agent
      OR (NEW.dispatch_attempt_id IS NOT OLD.dispatch_attempt_id AND
          (NEW.dispatch_attempt_id IS NOT NULL OR EXISTS (SELECT 1 FROM wake_dispatch_attempts WHERE id=OLD.dispatch_attempt_id)))
      OR (NEW.legacy_attempt_id IS NOT OLD.legacy_attempt_id AND
          (NEW.legacy_attempt_id IS NOT NULL OR EXISTS (SELECT 1 FROM wake_attempts WHERE id=OLD.legacy_attempt_id)))
    BEGIN
        SELECT RAISE(ABORT,'charge attribution is immutable');
    END""",
    "CREATE INDEX wake_budget_by_agent ON wake_budget_charges(agent,at)",
    "CREATE INDEX wake_budget_by_age ON wake_budget_charges(at)",
    # The composite foreign key fences the grant to the attempt's exact binding.
    "CREATE UNIQUE INDEX wake_attempt_binding_key ON wake_dispatch_attempts(agent,generation,id)",
    """CREATE TABLE wake_reminder_sends (
    agent TEXT NOT NULL,
    generation INTEGER NOT NULL,
    reminder_id INTEGER NOT NULL,
    attempt_id INTEGER PRIMARY KEY,
    read_at REAL CHECK (read_at IS NULL OR typeof(read_at)='real'),
    FOREIGN KEY (agent,generation,reminder_id) REFERENCES wake_reminders(agent,generation,id) ON DELETE CASCADE,
    FOREIGN KEY (agent,generation,attempt_id) REFERENCES wake_dispatch_attempts(agent,generation,id) ON DELETE CASCADE
)""",
    "CREATE INDEX wake_reminder_sends_by_notice ON wake_reminder_sends(reminder_id,agent,generation)",
    """CREATE TABLE wake_grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL,
    generation INTEGER NOT NULL,
    attempt_id INTEGER NOT NULL,
    granted_at REAL NOT NULL CHECK (typeof(granted_at)='real'),
    expires_at REAL NOT NULL CHECK (expires_at > granted_at AND expires_at <= granted_at + 20),
    emitting_at REAL CHECK (emitting_at IS NULL OR (emitting_at >= granted_at AND emitting_at < expires_at)),
    UNIQUE (agent,generation),
    FOREIGN KEY (agent,generation,attempt_id) REFERENCES wake_dispatch_attempts(agent,generation,id) ON DELETE CASCADE
)""",
    """CREATE TRIGGER wake_grants_retire AFTER UPDATE OF state ON wake_dispatch
    WHEN NEW.state IN ('expired','revoked','failed') AND OLD.state<>NEW.state
    BEGIN
        DELETE FROM wake_grants WHERE agent=NEW.agent AND generation=NEW.generation;
    END""",
    "CREATE INDEX wake_grants_expiry ON wake_grants(expires_at)",
)

SCHEMA_V16 = (*SCHEMA_V15, *V16_TABLES)
V17_COLUMNS = (
    "ALTER TABLE wake_dispatch_attempts ADD COLUMN native_item_id TEXT",
    "ALTER TABLE wake_dispatch_attempts ADD COLUMN coordinator_notice_id INTEGER REFERENCES events(id)",
)
SCHEMA_V17 = (*SCHEMA_V16, *V17_COLUMNS)
# When a host permission prompt was reported and not yet cleared. It outlives the bounded hold.
V18_COLUMNS = (
    "ALTER TABLE wake_dispatch ADD COLUMN permission_reported_at REAL "
    "CHECK (permission_reported_at IS NULL OR (typeof(permission_reported_at) = 'real' AND permission_reported_at >= 0))",
)
SCHEMA_V18 = (*SCHEMA_V17, *V18_COLUMNS)
# The one chat that an OpenCode agent belongs to. It is empty for every other tool and for an agent from before this column.
V19_COLUMNS = (
    "ALTER TABLE agents ADD COLUMN opencode_chat TEXT "
    "CHECK (opencode_chat IS NULL OR (kind = 'opencode' AND typeof(opencode_chat) = 'text'))",
)
SCHEMA_V19 = (*(WAKE_TARGET_V19 if ddl == WAKE_TARGET_V12 else ddl for ddl in SCHEMA_V18), *V19_COLUMNS)
SCHEMA = SCHEMA_V19
