-- Deals: where a deal stands, so planned, delayed or cancelled deals are not added to the totals.
ALTER TABLE deals ADD COLUMN IF NOT EXISTS status VARCHAR(20);      -- completed | announced | planned | delayed | cancelled
ALTER TABLE deals ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ;   -- date of the article the status came from (the newest wins)
