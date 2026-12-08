-- Brought over from the MongoDB version of Entopedia (2026-12):
--   1. Product Library: the fields read from Amazon listings and pack photos, and who added / edited a product.
--   2. Ingredients Watch: every active ingredient in the library, checked against six official registers
--      (India, EU, UK, US, Brazil, Australia), with patents per region.
--   3. Registration Radar: new registrations, renewals and cancellations in the US, Brazil and Australia registers,
--      competitors' filings picked out, and a bell notification for each new competitor filing.
-- Only adds columns, tables and indexes; existing rows are not changed.

-- 1. Product Library ---------------------------------------------------------------------------------------------
ALTER TABLE competitor_products
    ADD COLUMN IF NOT EXISTS sub_brand VARCHAR(255),
    ADD COLUMN IF NOT EXISTS parent_company VARCHAR(255),
    ADD COLUMN IF NOT EXISTS actives JSONB,                 -- [{"name", "strength"}]
    ADD COLUMN IF NOT EXISTS mrp NUMERIC,
    ADD COLUMN IF NOT EXISTS listing_claims TEXT[],
    ADD COLUMN IF NOT EXISTS claim_footnotes TEXT[],
    ADD COLUMN IF NOT EXISTS other_ingredients TEXT[],
    ADD COLUMN IF NOT EXISTS images TEXT[],
    ADD COLUMN IF NOT EXISTS net_quantity VARCHAR(100),
    ADD COLUMN IF NOT EXISTS asin VARCHAR(10),
    ADD COLUMN IF NOT EXISTS manufacturer VARCHAR(255),
    ADD COLUMN IF NOT EXISTS marketed_by VARCHAR(255),
    ADD COLUMN IF NOT EXISTS registration_no VARCHAR(120),
    ADD COLUMN IF NOT EXISTS warnings TEXT[],
    ADD COLUMN IF NOT EXISTS directions TEXT,
    ADD COLUMN IF NOT EXISTS source VARCHAR(20),            -- amazon | photos | manual
    ADD COLUMN IF NOT EXISTS read_by JSONB,                 -- {"model", "images_read"}
    ADD COLUMN IF NOT EXISTS created_by UUID,
    ADD COLUMN IF NOT EXISTS updated_by UUID;

CREATE INDEX IF NOT EXISTS idx_competitor_products_asin ON competitor_products (asin) WHERE asin IS NOT NULL;

-- 2. Ingredients Watch -------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS reg_ingredients (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    key VARCHAR(200) NOT NULL UNIQUE,                       -- the normalised name
    name VARCHAR(200) NOT NULL,
    aliases TEXT[] NOT NULL DEFAULT '{}',                   -- names added by hand
    ai_aliases TEXT[],                                      -- names the AI suggested (NULL: not asked yet)
    cas TEXT[] NOT NULL DEFAULT '{}',
    kind VARCHAR(40),
    origin VARCHAR(20) NOT NULL DEFAULT 'manual',           -- product_library | manual
    brands TEXT[] NOT NULL DEFAULT '{}',
    product_count INTEGER NOT NULL DEFAULT 0,
    tracked BOOLEAN NOT NULL DEFAULT TRUE,
    added_by UUID,
    edited_by UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS reg_ingredient_findings (
    id VARCHAR(80) PRIMARY KEY,                             -- "<ingredient id>:<country>"
    ingredient_id UUID NOT NULL REFERENCES reg_ingredients (id) ON DELETE CASCADE,
    country VARCHAR(4) NOT NULL,
    status VARCHAR(20) NOT NULL,
    label VARCHAR(40),
    summary TEXT,
    household BOOLEAN,
    matched TEXT[] NOT NULL DEFAULT '{}',
    details JSONB,
    evidence JSONB,
    formulations JSONB,
    strength JSONB,
    documents JSONB,
    previous_status VARCHAR(20),
    changed_at TIMESTAMPTZ,
    checked_at TIMESTAMPTZ,
    run_id INTEGER,
    UNIQUE (ingredient_id, country)
);
CREATE INDEX IF NOT EXISTS idx_reg_findings_country ON reg_ingredient_findings (country, status);

CREATE TABLE IF NOT EXISTS reg_ingredient_patents (
    ingredient_id UUID PRIMARY KEY REFERENCES reg_ingredients (id) ON DELETE CASCADE,
    ingredient VARCHAR(200),
    terms TEXT[],
    regions JSONB,
    worldwide JSONB,
    verdict TEXT,
    checked_at TIMESTAMPTZ,
    error TEXT,
    error_at TIMESTAMPTZ
);

-- One row per check; progress per country in `countries`.
CREATE TABLE IF NOT EXISTS reg_ingredient_runs (
    id SERIAL PRIMARY KEY,
    status VARCHAR(20) NOT NULL,                            -- running | done | partial | failed
    started_by UUID,
    countries JSONB NOT NULL DEFAULT '{}',
    patents JSONB,
    ingredients INTEGER,
    added INTEGER,
    changes JSONB NOT NULL DEFAULT '[]',
    notified INTEGER,
    error TEXT,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_reg_ingredient_runs_one_running ON reg_ingredient_runs (status) WHERE status = 'running';

-- 3. Registration Radar ------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS reg_radar_filings (
    id VARCHAR(200) PRIMARY KEY,                            -- "<country>:<registration number>"
    country VARCHAR(4) NOT NULL,
    reg_no VARCHAR(200),
    product TEXT,
    company TEXT,
    competitor_group VARCHAR(80),                           -- returned by the API as "group"
    category TEXT,
    format TEXT,
    household BOOLEAN,
    actives JSONB NOT NULL DEFAULT '[]',
    other_names TEXT[] NOT NULL DEFAULT '{}',
    url TEXT,
    expires TEXT,
    filed_year INTEGER,
    status VARCHAR(40),
    event VARCHAR(20) NOT NULL,                             -- new | renewal | cancelled | transferred | removed
    event_label VARCHAR(60),
    event_date VARCHAR(10),                                 -- YYYY-MM-DD
    date_basis TEXT,
    reason TEXT,
    previous_event VARCHAR(20),
    previous_event_date VARCHAR(10),
    baseline BOOLEAN NOT NULL DEFAULT FALSE,
    found_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    found_run INTEGER,
    checked_at TIMESTAMPTZ,
    run_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_reg_radar_filings_date ON reg_radar_filings (event_date DESC);
CREATE INDEX IF NOT EXISTS idx_reg_radar_filings_country ON reg_radar_filings (country, event_date DESC);

-- What each country's register held at the last check (to find products that appeared or disappeared).
CREATE TABLE IF NOT EXISTS reg_radar_snapshots (
    country VARCHAR(4) PRIMARY KEY,
    items JSONB NOT NULL DEFAULT '[]',
    documents JSONB NOT NULL DEFAULT '[]',
    taken_at TIMESTAMPTZ,
    run_id INTEGER
);

CREATE TABLE IF NOT EXISTS reg_radar_runs (
    id SERIAL PRIMARY KEY,
    status VARCHAR(20) NOT NULL,
    started_by UUID,
    countries JSONB NOT NULL DEFAULT '{}',
    patents JSONB,
    ingredients INTEGER,
    added INTEGER,
    changes JSONB NOT NULL DEFAULT '[]',
    notified INTEGER,
    error TEXT,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_reg_radar_runs_one_running ON reg_radar_runs (status) WHERE status = 'running';

-- One bell notification per user per competitor filing and event.
CREATE UNIQUE INDEX IF NOT EXISTS idx_notifications_one_per_filing
    ON notifications (user_id, (data->>'filing_key')) WHERE type = 'competitor_registration';
