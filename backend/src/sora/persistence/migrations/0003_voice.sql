-- Phase 3: Voice MVP & Real-Time Personality.
-- Profiles stay external JSON files on disk; SQLite only indexes them plus
-- persisted worker settings and voice session history.

CREATE TABLE voice_profiles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    engine TEXT NOT NULL,
    language TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 0,
    source_path TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    valid INTEGER NOT NULL DEFAULT 1,
    validation_error_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX idx_voice_profiles_active ON voice_profiles (active);

CREATE TABLE voice_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE voice_sessions (
    id TEXT PRIMARY KEY,
    conversation_id TEXT,
    profile_id TEXT,
    state TEXT NOT NULL,
    activation TEXT NOT NULL,
    ptt_active INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    metadata_json TEXT
);

CREATE INDEX idx_voice_sessions_started ON voice_sessions (started_at);
