-- Saved deliverables: a title to list them by, and an index for the newest-first list.
ALTER TABLE deliverables ADD COLUMN IF NOT EXISTS title VARCHAR(255);
CREATE INDEX IF NOT EXISTS idx_deliverables_created_at ON deliverables (created_at DESC);
