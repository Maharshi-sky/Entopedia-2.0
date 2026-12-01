-- Research papers: runs are either a search (OpenAlex + AI review) or a background AI review of waiting papers.
ALTER TABLE paper_refresh_runs ADD COLUMN IF NOT EXISTS kind VARCHAR(20) NOT NULL DEFAULT 'search';
-- Only one run at a time, even with several API workers.
CREATE UNIQUE INDEX IF NOT EXISTS idx_paper_runs_one_running ON paper_refresh_runs ((true)) WHERE status = 'running';
-- Updated after every batch, so a long run is not mistaken for one the API lost on a restart.
ALTER TABLE paper_refresh_runs ADD COLUMN IF NOT EXISTS heartbeat_at TIMESTAMPTZ;
