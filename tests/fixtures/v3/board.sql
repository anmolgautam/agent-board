-- Generated with the Store at 41e358b. Credentials are synthetic.
CREATE TABLE action_results (
    agent TEXT NOT NULL REFERENCES agents(name),
    cause INTEGER NOT NULL REFERENCES events(id),
    action TEXT NOT NULL,
    result_event_id INTEGER NOT NULL REFERENCES events(id),
    PRIMARY KEY (agent, cause, action)
);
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
CREATE TABLE claims (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    agent TEXT NOT NULL REFERENCES agents(name),
    worktree TEXT NOT NULL,
    lease_until REAL,
    superseded INTEGER NOT NULL DEFAULT 0 CHECK (superseded IN (0, 1))
);
CREATE TABLE coordinators (
    channel TEXT PRIMARY KEY NOT NULL,
    agent TEXT NOT NULL REFERENCES agents(name)
);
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
CREATE TABLE events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER REFERENCES tasks(id),
    type TEXT NOT NULL CHECK ((task_id IS NULL) = (type = 'coordinator.replaced')),
    author TEXT REFERENCES agents(name),
    state TEXT NOT NULL,
    created_at REAL NOT NULL,
    cause INTEGER REFERENCES events(id),
    data TEXT NOT NULL
);
CREATE TABLE inbox (
    agent TEXT NOT NULL REFERENCES agents(name),
    event_id INTEGER NOT NULL REFERENCES events(id),
    acked_at REAL,
    handover INTEGER NOT NULL DEFAULT 0 CHECK (handover IN (0, 1)),
    PRIMARY KEY (agent, event_id)
);
CREATE TABLE questions (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    asker TEXT NOT NULL REFERENCES agents(name),
    target TEXT NOT NULL,
    question TEXT NOT NULL,
    ask_event_id INTEGER REFERENCES events(id),
    answer_event_id INTEGER REFERENCES events(id)
);
CREATE TABLE sessions (
    name TEXT NOT NULL REFERENCES agents(name) CHECK (name != 'owner'),
    handle TEXT NOT NULL,
    secret_hash TEXT NOT NULL UNIQUE,
    ended_at REAL,
    end_reason TEXT,
    PRIMARY KEY(name, handle)
);
CREATE TABLE tasks (
    id INTEGER PRIMARY KEY,
    channel TEXT NOT NULL,
    builder TEXT REFERENCES agents(name),
    reviewer TEXT REFERENCES agents(name),
    worktree TEXT,
    owned_files TEXT NOT NULL,
    state TEXT NOT NULL,
    resume_state TEXT,
    review_commit TEXT,
    merged_commit TEXT,
    review_request_id INTEGER REFERENCES events(id)
);
CREATE TABLE verdicts (
    request_id INTEGER PRIMARY KEY REFERENCES events(id),
    event_id INTEGER NOT NULL UNIQUE REFERENCES events(id),
    commit_sha TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('pass', 'findings'))
);
CREATE UNIQUE INDEX one_live_session ON sessions(name) WHERE ended_at IS NULL;
CREATE INDEX tasks_ready ON tasks(builder, channel, id) WHERE state = 'ready';
CREATE INDEX tasks_by_channel ON tasks(channel, id);
CREATE UNIQUE INDEX claims_current ON claims(task_id) WHERE superseded = 0;
CREATE INDEX claims_by_agent ON claims(agent, task_id);
CREATE INDEX claims_due ON claims(lease_until) WHERE superseded = 0;
CREATE INDEX events_by_task ON events(task_id, id);
CREATE INDEX thread_posters ON events(task_id, author)
    WHERE type IN ('task.create', 'post');
CREATE INDEX inbox_unacked ON inbox(agent, event_id) WHERE acked_at IS NULL;
CREATE INDEX inbox_recipients ON inbox(event_id, agent);
CREATE UNIQUE INDEX decisions_open ON decisions(task_id) WHERE answer_event_id IS NULL;
CREATE INDEX decisions_open_by_event
    ON decisions(ask_event_id) WHERE answer_event_id IS NULL;
CREATE INDEX questions_open ON questions(task_id, id) WHERE answer_event_id IS NULL;
PRAGMA user_version = 3;
-- WAL rows
BEGIN;
INSERT INTO "action_results" VALUES('foreign',12,'takeover',14);
INSERT INTO "action_results" VALUES('reviewer',17,'verdict',18);
INSERT INTO "action_results" VALUES('reviewer',24,'verdict',25);
INSERT INTO "action_results" VALUES('chief',25,'task.done',26);
INSERT INTO "action_results" VALUES('chief',29,'decision.ask',30);
INSERT INTO "action_results" VALUES('reviewer',33,'verdict',34);
INSERT INTO "agents" VALUES('owner','owner','["owner-only"]',NULL,'f16d05ec6b29248d2c61adb1e9263f78e4f7bace1b955014a2d17872cfe4064d');
INSERT INTO "agents" VALUES('chief','claude','["A"]',NULL,NULL);
INSERT INTO "agents" VALUES('helper','codex','["A", "B"]','chief',NULL);
INSERT INTO "agents" VALUES('nested','cursor','["A"]','helper',NULL);
INSERT INTO "agents" VALUES('lead','codex','["A"]',NULL,NULL);
INSERT INTO "agents" VALUES('foreign','codex','["B"]',NULL,NULL);
INSERT INTO "agents" VALUES('reviewer','claude','["A"]',NULL,NULL);
INSERT INTO "agents" VALUES('old-chief','claude','["A"]',NULL,NULL);
INSERT INTO "claims" VALUES(1,3,'foreign','/fixture/T3',NULL,0);
INSERT INTO "claims" VALUES(2,4,'lead','/fixture/T4',NULL,1);
INSERT INTO "claims" VALUES(3,4,'foreign','/fixture/replacement',1301.0,0);
INSERT INTO "claims" VALUES(4,5,'lead','/fixture/T5',1301.0,0);
INSERT INTO "claims" VALUES(5,6,'lead','/fixture/T6',NULL,0);
INSERT INTO "claims" VALUES(6,7,'lead','/fixture/T7',NULL,0);
INSERT INTO "claims" VALUES(7,8,'chief','/fixture/T8',NULL,0);
INSERT INTO "claims" VALUES(8,9,'lead','/fixture/T9',NULL,0);
INSERT INTO "coordinators" VALUES('A','chief');
INSERT INTO "decisions" VALUES(1,8,'Owner question?','A','["A", "B"]',30,NULL,NULL);
INSERT INTO "events" VALUES(1,NULL,'coordinator.replaced','chief','',100.0,NULL,'{"channel": "A", "previous": "old-chief", "coordinator": "chief"}');
INSERT INTO "events" VALUES(2,1,'task.create','chief','ready',100.0,NULL,'{"text": "Migration fixture", "owned_files": [], "builder": null, "reviewer": "reviewer"}');
INSERT INTO "events" VALUES(3,2,'task.create','chief','ready',100.0,NULL,'{"text": "Migration fixture", "owned_files": [], "builder": "foreign", "reviewer": "reviewer"}');
INSERT INTO "events" VALUES(4,2,'question.ask','foreign','ready',100.0,NULL,'{"question_id": "Q-1", "target": "lead", "question": "Named recipient?"}');
INSERT INTO "events" VALUES(5,2,'question.answer','lead','ready',100.0,4,'{"question_id": "Q-1", "answer": "Answered"}');
INSERT INTO "events" VALUES(6,1,'question.ask','lead','ready',100.0,NULL,'{"question_id": "Q-2", "target": "coordinator", "question": "Role recipient?"}');
INSERT INTO "events" VALUES(7,3,'task.create','chief','ready',100.0,NULL,'{"text": "Migration fixture", "owned_files": [], "builder": "foreign", "reviewer": "reviewer"}');
INSERT INTO "events" VALUES(8,3,'claim','foreign','building',100.0,NULL,'{"claim_id": "c-1", "agent": "foreign", "worktree": "/fixture/T3", "lease_until": 700}');
INSERT INTO "events" VALUES(9,4,'task.create','chief','ready',100.0,NULL,'{"text": "Migration fixture", "owned_files": [], "builder": "lead", "reviewer": "reviewer"}');
INSERT INTO "events" VALUES(10,4,'claim','lead','building',100.0,NULL,'{"claim_id": "c-2", "agent": "lead", "worktree": "/fixture/T4", "lease_until": 700}');
INSERT INTO "events" VALUES(11,3,'state.stale',NULL,'stale',701.0,NULL,'{"claim_id": "c-1", "agent": "foreign", "worktree": "/fixture/T3", "lease_until": 700.0}');
INSERT INTO "events" VALUES(12,4,'state.stale',NULL,'stale',701.0,NULL,'{"claim_id": "c-2", "agent": "lead", "worktree": "/fixture/T4", "lease_until": 700.0}');
INSERT INTO "events" VALUES(13,4,'claim.lost',NULL,'stale',701.0,NULL,'{"claim_id": "c-2", "replacement_agent": "foreign", "replacement_worktree": "/fixture/replacement"}');
INSERT INTO "events" VALUES(14,4,'takeover','foreign','building',701.0,12,'{"claim_id": "c-3", "agent": "foreign", "worktree": "/fixture/replacement", "lease_until": 1301}');
INSERT INTO "events" VALUES(15,5,'task.create','chief','ready',701.0,NULL,'{"text": "Migration fixture", "owned_files": [], "builder": "lead", "reviewer": "reviewer"}');
INSERT INTO "events" VALUES(16,5,'claim','lead','building',701.0,NULL,'{"claim_id": "c-4", "agent": "lead", "worktree": "/fixture/T5", "lease_until": 1301}');
INSERT INTO "events" VALUES(17,5,'review.request','lead','in_review',701.0,NULL,'{"commit": "abcdef0"}');
INSERT INTO "events" VALUES(18,5,'verdict','reviewer','fixing',701.0,17,'{"commit": "abcdef0", "result": "findings", "text": "Reviewed"}');
INSERT INTO "events" VALUES(19,6,'task.create','chief','ready',701.0,NULL,'{"text": "Migration fixture", "owned_files": [], "builder": "lead", "reviewer": "reviewer"}');
INSERT INTO "events" VALUES(20,6,'claim','lead','building',701.0,NULL,'{"claim_id": "c-5", "agent": "lead", "worktree": "/fixture/T6", "lease_until": 1301}');
INSERT INTO "events" VALUES(21,6,'review.request','lead','in_review',701.0,NULL,'{"commit": "abcdef0"}');
INSERT INTO "events" VALUES(22,7,'task.create','chief','ready',701.0,NULL,'{"text": "Migration fixture", "owned_files": [], "builder": "lead", "reviewer": "reviewer"}');
INSERT INTO "events" VALUES(23,7,'claim','lead','building',701.0,NULL,'{"claim_id": "c-6", "agent": "lead", "worktree": "/fixture/T7", "lease_until": 1301}');
INSERT INTO "events" VALUES(24,7,'review.request','lead','in_review',701.0,NULL,'{"commit": "abcdef0"}');
INSERT INTO "events" VALUES(25,7,'verdict','reviewer','passed_review',701.0,24,'{"commit": "abcdef0", "result": "pass", "text": "Reviewed"}');
INSERT INTO "events" VALUES(26,7,'task.done','chief','done',701.0,25,'{"text": "merged", "merged_commit": "abcdef1"}');
INSERT INTO "events" VALUES(27,8,'task.create','chief','ready',701.0,NULL,'{"text": "Migration fixture", "owned_files": [], "builder": "chief", "reviewer": "lead"}');
INSERT INTO "events" VALUES(28,8,'claim','chief','building',701.0,NULL,'{"claim_id": "c-7", "agent": "chief", "worktree": "/fixture/T8", "lease_until": 1301}');
INSERT INTO "events" VALUES(29,8,'post','chief','building',701.0,NULL,'{"text": "Please decide"}');
INSERT INTO "events" VALUES(30,8,'decision.ask','chief','blocked_owner',701.0,29,'{"decision_id": "D-1", "question": "Owner question?", "recommendation": "A", "options": ["A", "B"]}');
INSERT INTO "events" VALUES(31,9,'task.create','chief','ready',701.0,NULL,'{"text": "Migration fixture", "owned_files": [], "builder": "lead", "reviewer": "reviewer"}');
INSERT INTO "events" VALUES(32,9,'claim','lead','building',701.0,NULL,'{"claim_id": "c-8", "agent": "lead", "worktree": "/fixture/T9", "lease_until": 1301}');
INSERT INTO "events" VALUES(33,9,'review.request','lead','in_review',701.0,NULL,'{"commit": "abcdef0"}');
INSERT INTO "events" VALUES(34,9,'verdict','reviewer','passed_review',701.0,33,'{"commit": "abcdef0", "result": "pass", "text": "Reviewed"}');
INSERT INTO "events" VALUES(35,NULL,'coordinator.replaced','old-chief','',701.0,NULL,'{"channel": "A", "previous": "chief", "coordinator": "old-chief"}');
INSERT INTO "events" VALUES(36,NULL,'coordinator.replaced','chief','',701.0,NULL,'{"channel": "A", "previous": "old-chief", "coordinator": "chief"}');
INSERT INTO "inbox" VALUES('old-chief',1,NULL,0);
INSERT INTO "inbox" VALUES('helper',2,NULL,0);
INSERT INTO "inbox" VALUES('lead',2,NULL,0);
INSERT INTO "inbox" VALUES('nested',2,NULL,0);
INSERT INTO "inbox" VALUES('old-chief',2,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',2,NULL,0);
INSERT INTO "inbox" VALUES('foreign',3,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',3,NULL,0);
INSERT INTO "inbox" VALUES('lead',4,NULL,0);
INSERT INTO "inbox" VALUES('foreign',5,NULL,0);
INSERT INTO "inbox" VALUES('chief',6,NULL,0);
INSERT INTO "inbox" VALUES('foreign',7,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',7,NULL,0);
INSERT INTO "inbox" VALUES('chief',8,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',8,NULL,0);
INSERT INTO "inbox" VALUES('lead',9,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',9,NULL,0);
INSERT INTO "inbox" VALUES('chief',10,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',10,NULL,0);
INSERT INTO "inbox" VALUES('chief',11,NULL,0);
INSERT INTO "inbox" VALUES('foreign',11,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',11,NULL,0);
INSERT INTO "inbox" VALUES('chief',12,NULL,0);
INSERT INTO "inbox" VALUES('lead',12,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',12,NULL,0);
INSERT INTO "inbox" VALUES('chief',13,NULL,0);
INSERT INTO "inbox" VALUES('lead',13,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',13,NULL,0);
INSERT INTO "inbox" VALUES('chief',14,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',14,NULL,0);
INSERT INTO "inbox" VALUES('lead',15,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',15,NULL,0);
INSERT INTO "inbox" VALUES('chief',16,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',16,NULL,0);
INSERT INTO "inbox" VALUES('chief',17,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',17,NULL,0);
INSERT INTO "inbox" VALUES('chief',18,NULL,0);
INSERT INTO "inbox" VALUES('lead',18,NULL,0);
INSERT INTO "inbox" VALUES('lead',19,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',19,NULL,0);
INSERT INTO "inbox" VALUES('chief',20,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',20,NULL,0);
INSERT INTO "inbox" VALUES('chief',21,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',21,NULL,0);
INSERT INTO "inbox" VALUES('lead',22,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',22,NULL,0);
INSERT INTO "inbox" VALUES('chief',23,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',23,NULL,0);
INSERT INTO "inbox" VALUES('chief',24,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',24,NULL,0);
INSERT INTO "inbox" VALUES('chief',25,NULL,0);
INSERT INTO "inbox" VALUES('lead',25,NULL,0);
INSERT INTO "inbox" VALUES('lead',26,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',26,NULL,0);
INSERT INTO "inbox" VALUES('lead',27,NULL,0);
INSERT INTO "inbox" VALUES('lead',28,NULL,0);
INSERT INTO "inbox" VALUES('lead',29,NULL,0);
INSERT INTO "inbox" VALUES('lead',30,NULL,0);
INSERT INTO "inbox" VALUES('lead',31,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',31,NULL,0);
INSERT INTO "inbox" VALUES('chief',32,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',32,NULL,0);
INSERT INTO "inbox" VALUES('chief',33,NULL,0);
INSERT INTO "inbox" VALUES('reviewer',33,NULL,0);
INSERT INTO "inbox" VALUES('chief',34,NULL,0);
INSERT INTO "inbox" VALUES('lead',34,701.0,0);
INSERT INTO "inbox" VALUES('old-chief',30,NULL,1);
INSERT INTO "inbox" VALUES('old-chief',6,NULL,1);
INSERT INTO "inbox" VALUES('chief',35,NULL,0);
INSERT INTO "inbox" VALUES('chief',30,NULL,1);
INSERT INTO "inbox" VALUES('old-chief',36,NULL,0);
INSERT INTO "questions" VALUES(1,2,'foreign','lead','Named recipient?',4,5);
INSERT INTO "questions" VALUES(2,1,'lead','coordinator','Role recipient?',6,NULL);
INSERT INTO "sessions" VALUES('chief','test','72cd6e8422c407fb6d098690f1130b7ded7ec2f7f5e1d30bd9d521f015363793',NULL,NULL);
INSERT INTO "sessions" VALUES('helper','test','648aa5c579fb30f38af744d97d6ec840c7a91277a499a0d780f3e7314eca090b',NULL,NULL);
INSERT INTO "sessions" VALUES('nested','test','f849d67325facf04177bc663b2dc544051831c589ef581d412f2eba44834e77c',NULL,NULL);
INSERT INTO "sessions" VALUES('lead','test','9f4fb68f3e1dac82202f9aa581ce0bbf1f765df0e9ac3c8c57e20f685abab8ed',NULL,NULL);
INSERT INTO "sessions" VALUES('foreign','test','75877bb41d393b5fb8455ce60ecd8dda001d06316496b14dfa7f895656eeca4a',NULL,NULL);
INSERT INTO "sessions" VALUES('reviewer','test','4bb06f8e4e3a7715d201d573d0aa423762e55dabd61a2c02278fa56cc6d294e0',NULL,NULL);
INSERT INTO "sessions" VALUES('old-chief','test','e802086ad6a1e16b78352ad7296d2aabd835b1b16dbe951e1135b97c68e29d81',NULL,NULL);
INSERT INTO "tasks" VALUES(1,'A',NULL,'reviewer',NULL,'[]','ready',NULL,NULL,NULL,NULL);
INSERT INTO "tasks" VALUES(2,'A','foreign','reviewer',NULL,'[]','ready',NULL,NULL,NULL,NULL);
INSERT INTO "tasks" VALUES(3,'A','foreign','reviewer','/fixture/T3','[]','stale','building',NULL,NULL,NULL);
INSERT INTO "tasks" VALUES(4,'A','foreign','reviewer','/fixture/replacement','[]','building',NULL,NULL,NULL,NULL);
INSERT INTO "tasks" VALUES(5,'A','lead','reviewer','/fixture/T5','[]','fixing',NULL,'abcdef0',NULL,17);
INSERT INTO "tasks" VALUES(6,'A','lead','reviewer','/fixture/T6','[]','in_review',NULL,'abcdef0',NULL,21);
INSERT INTO "tasks" VALUES(7,'A','lead','reviewer','/fixture/T7','[]','done',NULL,'abcdef0','abcdef1',24);
INSERT INTO "tasks" VALUES(8,'A','chief','lead','/fixture/T8','[]','blocked_owner','building',NULL,NULL,NULL);
INSERT INTO "tasks" VALUES(9,'A','lead','reviewer','/fixture/T9','[]','passed_review',NULL,'abcdef0',NULL,33);
INSERT INTO "verdicts" VALUES(17,18,'abcdef0','findings');
INSERT INTO "verdicts" VALUES(24,25,'abcdef0','pass');
INSERT INTO "verdicts" VALUES(33,34,'abcdef0','pass');
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('events',36);
COMMIT;
