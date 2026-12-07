-- Generated from ba357f3: initialize a fresh Store, then export its SQLite schema.
-- Recreate from that source if needed. Never edit this fixture by hand.
CREATE TABLE agents (
    name TEXT PRIMARY KEY NOT NULL CHECK (
        instr(name, char(0)) = 0 AND length(name) BETWEEN 1 AND 32 AND name NOT GLOB '*[^a-z0-9-]*'
        AND name NOT LIKE '-%' AND name NOT LIKE '%-' AND name != 'coordinator'
    ),
    kind TEXT NOT NULL CHECK (kind IN ('owner','claude','codex','cursor','opencode')
        AND (kind = 'owner') = (name = 'owner')),
    channels TEXT NOT NULL,
    joined_by TEXT REFERENCES agents(name),
    owner_hash TEXT CHECK ((name = 'owner') = (owner_hash IS NOT NULL))
);
CREATE TABLE sessions (
    name TEXT NOT NULL REFERENCES agents(name) CHECK (name != 'owner'),
    handle TEXT NOT NULL,
    secret_hash TEXT NOT NULL UNIQUE,
    ended_at REAL,
    end_reason TEXT,
    last_seen REAL,
    PRIMARY KEY(name, handle)
);
CREATE UNIQUE INDEX one_live_session ON sessions(name) WHERE ended_at IS NULL;
CREATE TABLE channels (
    channel TEXT PRIMARY KEY NOT NULL,
    lead TEXT REFERENCES agents(name),
    generation INTEGER NOT NULL DEFAULT 0,
    git_dir TEXT,
    repo TEXT,
    branch TEXT
);
CREATE TABLE board_control (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    channel TEXT NOT NULL REFERENCES channels(channel)
);
CREATE TABLE teams (
    channel TEXT NOT NULL REFERENCES channels(channel),
    name TEXT NOT NULL,
    coordinator TEXT REFERENCES agents(name),
    generation INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(channel, name)
);
CREATE TABLE team_members (
    channel TEXT NOT NULL,
    agent TEXT NOT NULL REFERENCES agents(name),
    team TEXT NOT NULL,
    PRIMARY KEY(channel, agent),
    FOREIGN KEY(channel, team) REFERENCES teams(channel, name)
);
CREATE INDEX team_members_by_team ON team_members(channel,team,agent);
CREATE TABLE threads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL REFERENCES channels(channel),
    kind TEXT NOT NULL CHECK(kind IN ('task', 'room')),
    name TEXT,
    CHECK ((kind = 'room') = (name IS NOT NULL)),
    UNIQUE(channel, name),
    UNIQUE(id, channel)
);
CREATE TABLE tasks (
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
CREATE TABLE events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL REFERENCES threads(id),
    type TEXT NOT NULL,
    author TEXT REFERENCES agents(name),
    state TEXT NOT NULL,
    created_at REAL NOT NULL,
    cause INTEGER REFERENCES events(id),
    data TEXT NOT NULL
);
CREATE TABLE questions (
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
CREATE INDEX tasks_ready ON tasks(builder, channel, id) WHERE state = 'ready';
CREATE INDEX tasks_by_channel ON tasks(channel, id);
CREATE INDEX events_by_thread ON events(thread_id, id);
CREATE INDEX thread_posters ON events(thread_id, author)
    WHERE type IN ('task.create', 'post');
CREATE INDEX questions_open ON questions(thread_id, id) WHERE answer_event_id IS NULL;
CREATE TABLE claims (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    agent TEXT NOT NULL REFERENCES agents(name),
    worktree TEXT NOT NULL,
    lease_until REAL,
    superseded INTEGER NOT NULL DEFAULT 0 CHECK (superseded IN (0, 1))
);
CREATE UNIQUE INDEX claims_current ON claims(task_id) WHERE superseded = 0;
CREATE INDEX claims_by_agent ON claims(agent, task_id);
CREATE INDEX claims_due ON claims(lease_until) WHERE superseded = 0;
CREATE TABLE inbox (
    agent TEXT NOT NULL REFERENCES agents(name),
    event_id INTEGER NOT NULL REFERENCES events(id),
    acked_at REAL,
    handover INTEGER NOT NULL DEFAULT 0 CHECK (handover IN (0, 1)),
    PRIMARY KEY (agent, event_id)
);
CREATE INDEX inbox_unacked ON inbox(agent, event_id) WHERE acked_at IS NULL;
CREATE INDEX inbox_recipients ON inbox(event_id, agent);
CREATE TABLE decisions (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    question TEXT NOT NULL,
    recommendation TEXT NOT NULL,
    options TEXT NOT NULL,
    ask_event_id INTEGER REFERENCES events(id),
    answer TEXT,
    answer_event_id INTEGER REFERENCES events(id)
);
CREATE UNIQUE INDEX decisions_open ON decisions(task_id) WHERE answer_event_id IS NULL;
CREATE INDEX decisions_open_by_event
    ON decisions(ask_event_id) WHERE answer_event_id IS NULL;
CREATE TABLE verdicts (
    request_id INTEGER PRIMARY KEY REFERENCES events(id),
    event_id INTEGER NOT NULL UNIQUE REFERENCES events(id),
    commit_sha TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('pass', 'findings')),
    findings TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE action_results (
    agent TEXT NOT NULL REFERENCES agents(name),
    cause INTEGER NOT NULL REFERENCES events(id),
    action TEXT NOT NULL,
    result_event_id INTEGER NOT NULL REFERENCES events(id),
    PRIMARY KEY (agent, cause, action)
);
PRAGMA user_version = 4;
