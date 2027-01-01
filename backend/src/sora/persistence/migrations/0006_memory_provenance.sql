ALTER TABLE memories ADD COLUMN source TEXT NOT NULL DEFAULT 'user';
ALTER TABLE memories ADD COLUMN confidence REAL NOT NULL DEFAULT 1.0;
ALTER TABLE memories ADD COLUMN approval_state TEXT NOT NULL DEFAULT 'approved';
ALTER TABLE memories ADD COLUMN embedding_dimension INTEGER;

UPDATE memories SET source = 'task' WHERE kind = 'episode';
UPDATE memories SET embedding_dimension = json_array_length(embedding_json)
WHERE embedding_json IS NOT NULL AND json_valid(embedding_json);

CREATE INDEX memories_vector_scope ON memories (embedding_model, embedding_dimension, scope)
WHERE sensitivity = 'normal' AND approval_state = 'approved';
