ALTER TABLE tasks ADD COLUMN workflow_ref TEXT;

CREATE TABLE IF NOT EXISTS workflows (
    slug TEXT NOT NULL,
    version INTEGER NOT NULL,
    spec_json TEXT NOT NULL,
    review_hash TEXT NOT NULL,
    source_path TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('candidate', 'enabled', 'disabled')),
    created_at TEXT NOT NULL,
    approved_at TEXT,
    PRIMARY KEY (slug, version)
);

CREATE UNIQUE INDEX IF NOT EXISTS workflows_one_enabled ON workflows(slug) WHERE status = 'enabled';
