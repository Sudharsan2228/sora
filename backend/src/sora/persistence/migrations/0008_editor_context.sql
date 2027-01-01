CREATE TABLE IF NOT EXISTS editor_contexts (
    conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
    context_json TEXT NOT NULL
);
