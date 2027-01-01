CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('preference', 'fact', 'episode')),
    label TEXT NOT NULL,
    label_key TEXT NOT NULL,
    value TEXT NOT NULL,
    source_id TEXT,
    sensitivity TEXT NOT NULL CHECK (sensitivity IN ('normal', 'private')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    embedding_model TEXT,
    embedding_json TEXT,
    UNIQUE (scope, kind, label_key)
);

CREATE INDEX IF NOT EXISTS memories_scope_updated ON memories (scope, updated_at DESC);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_search USING fts5(label, value, content='memories', content_rowid='rowid');

CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memory_search(rowid, label, value) VALUES (new.rowid, new.label, new.value);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memory_search(memory_search, rowid, label, value)
    VALUES ('delete', old.rowid, old.label, old.value);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF label, value ON memories BEGIN
    INSERT INTO memory_search(memory_search, rowid, label, value)
    VALUES ('delete', old.rowid, old.label, old.value);
    INSERT INTO memory_search(rowid, label, value) VALUES (new.rowid, new.label, new.value);
END;
CREATE TRIGGER IF NOT EXISTS memories_conversation_delete AFTER DELETE ON conversations BEGIN
    DELETE FROM memories WHERE scope = old.id;
END;
