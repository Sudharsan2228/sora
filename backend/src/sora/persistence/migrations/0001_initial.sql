CREATE TABLE conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    mode_override TEXT CHECK (mode_override IN ('casual', 'focus', 'supportive', 'excited', 'explanation')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'complete' CHECK (status IN ('complete', 'error')),
    route TEXT CHECK (route IN ('converse', 'task')),
    mode TEXT CHECK (mode IN ('casual', 'focus', 'supportive', 'excited', 'explanation')),
    delivery_json TEXT,
    error_json TEXT,
    client_message_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (conversation_id, client_message_id)
);

CREATE INDEX idx_messages_conversation_created
    ON messages (conversation_id, created_at);

CREATE INDEX idx_messages_turn
    ON messages (turn_id);

CREATE TABLE events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    conversation_id TEXT,
    turn_id TEXT,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX idx_events_conversation_seq
    ON events (conversation_id, seq);
