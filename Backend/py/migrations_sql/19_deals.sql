-- Deals & Investments: deals found in Google News and read by the AI, one row per deal.
CREATE TABLE IF NOT EXISTS deals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    deal_key VARCHAR(300) NOT NULL UNIQUE,      -- type|company|YYYY-MM, so outlets reporting one deal give one row
    deal_date DATE NOT NULL,
    deal_type VARCHAR(20) NOT NULL,             -- Funding | Acquisition | Investment | IPO
    company VARCHAR(255) NOT NULL,              -- the company acquired, funded or listing
    counterparties TEXT[] NOT NULL DEFAULT '{}',-- acquirer or investors
    headline TEXT NOT NULL,
    summary TEXT,
    amount NUMERIC,                             -- NULL = not disclosed
    currency VARCHAR(3),                        -- USD (amount in millions) | INR (amount in crore)
    stake_percent NUMERIC,
    stage VARCHAR(100),
    segment VARCHAR(60) NOT NULL,
    region VARCHAR(100),
    sources JSONB NOT NULL DEFAULT '[]',        -- [{source, url, published}] every outlet that reported it
    dismissed BOOLEAN NOT NULL DEFAULT FALSE,   -- an admin marked it not relevant
    ai_model VARCHAR(100),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_deals_date ON deals (deal_date DESC) WHERE NOT dismissed;

-- Every article the AI has read, deal or not, so it is never sent to the AI twice.
CREATE TABLE IF NOT EXISTS deal_articles (
    url TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source VARCHAR(255),
    published TIMESTAMPTZ,
    query TEXT,
    deal_id UUID REFERENCES deals(id) ON DELETE SET NULL,
    verdict VARCHAR(30),                        -- deal | not_a_deal | out_of_scope
    checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS deal_refresh_runs (
    id SERIAL PRIMARY KEY,
    status VARCHAR(20) NOT NULL DEFAULT 'running',  -- running | done | failed
    started_by UUID,
    years INTEGER,
    found INTEGER,
    checked INTEGER,
    deals_new INTEGER,
    deals_updated INTEGER,
    note TEXT,
    error TEXT,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    heartbeat_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_deal_runs_one_running ON deal_refresh_runs ((true)) WHERE status = 'running';
