-- 22_news_topics.sql
--
-- Topic news: Google News searched by subject (mosquitoes, dengue, termites, entomology research…) as well
-- as by brand, globally, five years back (app/news/topics.py, app/news/backfill.py). Additive.
--
--   news.topic                the topic a story was found under; NULL for brand news. Topic stories are
--                             saved once per headline (story_key = md5('topic' | headline)), kind 'related'.
--   news_backfill_windows     one row per topic + country + month of the five-year backfill, so the
--                             backfill can stop and carry on where it was.

ALTER TABLE news ADD COLUMN IF NOT EXISTS topic VARCHAR(60);
CREATE INDEX IF NOT EXISTS idx_news_topic_published ON news (topic, published_date DESC) WHERE topic IS NOT NULL;

CREATE TABLE IF NOT EXISTS news_backfill_windows (
  id           SERIAL PRIMARY KEY,
  topic        VARCHAR(60) NOT NULL,
  country      VARCHAR(2)  NOT NULL,
  month        DATE        NOT NULL,              -- first day of the month searched
  status       VARCHAR(10) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'done', 'failed')),
  searches     INT,                               -- Google searches made (a busy month is split into parts)
  found        INT,                               -- headlines Google returned, duplicates removed
  kept         INT,                               -- headlines judged about the topic
  saved        INT,                               -- of those, new rows in news (the rest were saved already)
  error        TEXT,
  claimed_at   TIMESTAMPTZ,
  finished_at  TIMESTAMPTZ,
  UNIQUE (topic, country, month)
);

CREATE INDEX IF NOT EXISTS idx_news_backfill_windows_todo ON news_backfill_windows (status, month DESC);
