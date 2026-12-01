-- Deals: admin edits and hand-added deals. An edited deal keeps the admin's values when later refreshes
-- report it again (they still add sources).
ALTER TABLE deals ADD COLUMN IF NOT EXISTS manual BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE deals ADD COLUMN IF NOT EXISTS edited_by UUID;
ALTER TABLE deals ADD COLUMN IF NOT EXISTS edited_at TIMESTAMPTZ;

-- In-app notifications (the bell): newest unread first, and one competitor-deal alert per user per deal.
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications (user_id, read, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_notifications_one_per_deal
    ON notifications (user_id, (data->>'deal_id')) WHERE type = 'competitor_deal';
