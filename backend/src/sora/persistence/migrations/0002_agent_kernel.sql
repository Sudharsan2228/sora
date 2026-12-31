-- Phase 2: Agent Intelligence & Safety Kernel.
-- Adds task/plan/step persistence, tool calls, observations, verification,
-- checkpoints, approvals, audit hash chain, skills and task timelines.

ALTER TABLE events ADD COLUMN task_id TEXT;

CREATE INDEX idx_events_task_seq ON events (task_id, seq);

CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL,
    objective TEXT NOT NULL,
    status TEXT NOT NULL,
    mode TEXT CHECK (mode IN ('casual', 'focus', 'supportive', 'excited', 'explanation')),
    budgets_json TEXT NOT NULL,
    model_calls_used INTEGER NOT NULL DEFAULT 0,
    tool_calls_used INTEGER NOT NULL DEFAULT 0,
    replans_used INTEGER NOT NULL DEFAULT 0,
    paused_reason TEXT,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE INDEX idx_tasks_conversation ON tasks (conversation_id, created_at);
CREATE INDEX idx_tasks_status ON tasks (status);

CREATE TABLE plans (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    status TEXT NOT NULL,
    rationale TEXT,
    supersedes_plan_id TEXT REFERENCES plans (id),
    created_at TEXT NOT NULL,
    UNIQUE (task_id, version)
);

CREATE INDEX idx_plans_task ON plans (task_id, version);

CREATE TABLE steps (
    id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL REFERENCES plans (id) ON DELETE CASCADE,
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    step_key TEXT NOT NULL,
    title TEXT NOT NULL,
    skill_slug TEXT NOT NULL,
    skill_version TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    expected_outcome_json TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL,
    timeout_seconds REAL NOT NULL,
    idempotency_key TEXT NOT NULL,
    idempotent INTEGER NOT NULL DEFAULT 1,
    failure_class TEXT,
    last_error_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (plan_id, step_key)
);

CREATE INDEX idx_steps_task ON steps (task_id);
CREATE INDEX idx_steps_plan ON steps (plan_id, position);

CREATE TABLE step_dependencies (
    step_id TEXT NOT NULL REFERENCES steps (id) ON DELETE CASCADE,
    depends_on_step_id TEXT NOT NULL REFERENCES steps (id) ON DELETE CASCADE,
    PRIMARY KEY (step_id, depends_on_step_id)
);

CREATE TABLE tool_calls (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    step_id TEXT NOT NULL REFERENCES steps (id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL,
    skill_slug TEXT NOT NULL,
    skill_version TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    policy_decision TEXT NOT NULL,
    status TEXT NOT NULL,
    exit_code INTEGER,
    output_summary TEXT,
    error_json TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    duration_ms INTEGER
);

CREATE INDEX idx_tool_calls_task ON tool_calls (task_id);
CREATE INDEX idx_tool_calls_step ON tool_calls (step_id);

CREATE TABLE observations (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    step_id TEXT,
    tool_call_id TEXT,
    source TEXT NOT NULL,
    observation_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    summary TEXT,
    artifact_ref TEXT,
    payload_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX idx_observations_step ON observations (step_id);

CREATE TABLE verifications (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    step_id TEXT NOT NULL REFERENCES steps (id) ON DELETE CASCADE,
    tool_call_id TEXT,
    verdict TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    verifier TEXT NOT NULL,
    verifier_version TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX idx_verifications_step ON verifications (step_id);

CREATE TABLE checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL,
    state_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (task_id, sequence)
);

CREATE TABLE task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    event_seq INTEGER NOT NULL REFERENCES events (seq) ON DELETE CASCADE,
    type TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX idx_task_events_task ON task_events (task_id, event_seq);

CREATE TABLE artifacts (
    id TEXT PRIMARY KEY,
    task_id TEXT,
    step_id TEXT,
    path TEXT NOT NULL,
    kind TEXT NOT NULL,
    sha256 TEXT,
    size_bytes INTEGER,
    retention TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE approvals (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    step_id TEXT NOT NULL REFERENCES steps (id) ON DELETE CASCADE,
    action_hash TEXT NOT NULL,
    capability TEXT NOT NULL,
    risk TEXT NOT NULL,
    request_json TEXT NOT NULL,
    status TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    decided_at TEXT,
    decision_channel TEXT,
    decided_by TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX idx_approvals_task ON approvals (task_id);
CREATE INDEX idx_approvals_status ON approvals (status);

CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    task_id TEXT,
    step_id TEXT,
    skill_slug TEXT,
    capability TEXT,
    arguments_hash TEXT,
    policy_decision TEXT,
    approval_id TEXT,
    result TEXT,
    details_json TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    record_hash TEXT NOT NULL
);

CREATE TABLE skills (
    slug TEXT NOT NULL,
    version TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    approval_metadata_json TEXT,
    registered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (slug, version)
);
