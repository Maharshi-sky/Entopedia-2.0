-- Research papers from OpenAlex, with an AI review per paper, and a log of refresh runs.
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS openalex_id VARCHAR(64);
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS publisher VARCHAR(255);
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS published_date DATE;
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS open_access BOOLEAN;
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS cited_by INTEGER;
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS search_query TEXT;
-- Filled by the AI review: NULL relevance = not reviewed yet.
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS summary TEXT;
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS insight TEXT;
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS theme VARCHAR(64);
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS relevance SMALLINT;
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS ai_model VARCHAR(100);
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ;
ALTER TABLE research_papers ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT NOW();

CREATE UNIQUE INDEX IF NOT EXISTS idx_research_papers_openalex ON research_papers (openalex_id);
CREATE INDEX IF NOT EXISTS idx_research_papers_listing ON research_papers (relevance, published_date DESC);

CREATE TABLE IF NOT EXISTS paper_refresh_runs (
    id SERIAL PRIMARY KEY,
    status VARCHAR(20) NOT NULL DEFAULT 'running',  -- running | done | failed
    started_by UUID,
    years INTEGER,
    found INTEGER,
    saved INTEGER,
    reviewed INTEGER,
    kept INTEGER,
    pending INTEGER,
    note TEXT,
    error TEXT,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ
);
