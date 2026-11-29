-- =====================================================================
-- PK Fashion Sentiment - PostgreSQL schema
-- Idempotent: safe to run on every start (`python -m app.cli init-db`).
-- =====================================================================

-- ---------------------------------------------------------------------
-- Core entities
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS brands (
    id                  SERIAL PRIMARY KEY,
    slug                TEXT NOT NULL UNIQUE,
    name                TEXT NOT NULL,
    aliases             TEXT[] NOT NULL DEFAULT '{}',
    website             TEXT,
    youtube_handle      TEXT,
    youtube_channel_id  TEXT,
    uploads_playlist_id TEXT,
    active              BOOLEAN NOT NULL DEFAULT TRUE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Catalog products scraped from brand websites, plus one "General / <category>"
-- row per brand+category (is_general = TRUE) for videos that match no product.
CREATE TABLE IF NOT EXISTS products (
    id                   BIGSERIAL PRIMARY KEY,
    brand_id             INT NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
    external_id          TEXT NOT NULL,            -- shopify:<id> | url:<url> | general:<category> | demo:<n>
    name                 TEXT NOT NULL,
    category             TEXT NOT NULL DEFAULT 'other',
    collection           TEXT,
    price_pkr            NUMERIC(12,2),
    compare_at_price_pkr NUMERIC(12,2),
    currency             TEXT NOT NULL DEFAULT 'PKR',
    url                  TEXT,
    sku                  TEXT,
    in_stock             BOOLEAN,
    is_general           BOOLEAN NOT NULL DEFAULT FALSE,
    source               TEXT NOT NULL DEFAULT 'catalog',   -- catalog | general | demo
    first_seen_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (brand_id, external_id)
);
CREATE INDEX IF NOT EXISTS ix_products_brand          ON products (brand_id);
CREATE INDEX IF NOT EXISTS ix_products_brand_category ON products (brand_id, category);

CREATE TABLE IF NOT EXISTS videos (
    video_id            TEXT PRIMARY KEY,
    brand_id            INT NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
    title               TEXT NOT NULL DEFAULT '',
    description         TEXT NOT NULL DEFAULT '',
    tags                TEXT[] NOT NULL DEFAULT '{}',
    channel_id          TEXT,
    channel_name        TEXT,
    published_at        TIMESTAMPTZ,
    view_count          BIGINT,
    like_count          BIGINT,
    comment_count       BIGINT,
    is_official         BOOLEAN NOT NULL DEFAULT FALSE,
    discovered_via      TEXT,                      -- 'uploads' or 'search:<query>'
    product_id          BIGINT REFERENCES products(id) ON DELETE SET NULL,
    item_category       TEXT,
    match_confidence    REAL,
    match_method        TEXT,                      -- code | fuzzy | general | ambiguous
    matched_at          TIMESTAMPTZ,
    extracted_price_pkr NUMERIC(12,2),
    comments_status     TEXT NOT NULL DEFAULT 'pending',  -- pending | in_progress | done | disabled | gone | error
    comments_fetched_at TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_videos_brand        ON videos (brand_id);
CREATE INDEX IF NOT EXISTS ix_videos_product      ON videos (product_id);
CREATE INDEX IF NOT EXISTS ix_videos_published_at ON videos (published_at);

-- brand_id / product_id are denormalised from videos so item-level queries
-- never need to join videos (critical at millions of rows).
CREATE TABLE IF NOT EXISTS comments (
    comment_id        TEXT PRIMARY KEY,
    video_id          TEXT NOT NULL REFERENCES videos(video_id) ON DELETE CASCADE,
    brand_id          INT NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
    product_id        BIGINT REFERENCES products(id) ON DELETE SET NULL,
    parent_id         TEXT,
    is_reply          BOOLEAN NOT NULL DEFAULT FALSE,
    author            TEXT,
    author_channel_id TEXT,
    comment_text      TEXT NOT NULL,
    clean_text        TEXT,
    language          TEXT,                        -- english | urdu | roman_urdu | mixed | unknown
    is_spam           BOOLEAN NOT NULL DEFAULT FALSE,
    needs_scoring     BOOLEAN NOT NULL DEFAULT TRUE,
    like_count        INT NOT NULL DEFAULT 0,
    reply_count       INT NOT NULL DEFAULT 0,
    published_at      TIMESTAMPTZ,
    updated_at_yt     TIMESTAMPTZ,
    fetched_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    tsv               TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', coalesce(comment_text, ''))) STORED
);
CREATE INDEX IF NOT EXISTS ix_comments_video         ON comments (video_id);
CREATE INDEX IF NOT EXISTS ix_comments_brand_pub     ON comments (brand_id, published_at DESC);
CREATE INDEX IF NOT EXISTS ix_comments_product_pub   ON comments (product_id, published_at DESC);
CREATE INDEX IF NOT EXISTS ix_comments_brand_likes   ON comments (brand_id, like_count DESC);
CREATE INDEX IF NOT EXISTS ix_comments_product_likes ON comments (product_id, like_count DESC);
CREATE INDEX IF NOT EXISTS ix_comments_published_at  ON comments (published_at);
CREATE INDEX IF NOT EXISTS ix_comments_language      ON comments (language);
CREATE INDEX IF NOT EXISTS ix_comments_tsv           ON comments USING GIN (tsv);
CREATE INDEX IF NOT EXISTS ix_comments_needs_scoring ON comments (comment_id) WHERE needs_scoring;

CREATE TABLE IF NOT EXISTS sentiment (
    comment_id     TEXT PRIMARY KEY REFERENCES comments(comment_id) ON DELETE CASCADE,
    label          TEXT NOT NULL CHECK (label IN ('positive', 'neutral', 'negative')),
    score          REAL NOT NULL,      -- polarity mapped to 0..1: 0 = very negative, 0.5 = neutral, 1 = very positive
    confidence     REAL NOT NULL,      -- probability of the predicted label
    prob_negative  REAL NOT NULL,
    prob_neutral   REAL NOT NULL,
    prob_positive  REAL NOT NULL,
    aspects        TEXT[] NOT NULL DEFAULT '{}',
    model_name     TEXT NOT NULL,
    scored_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_sentiment_label   ON sentiment (label);
CREATE INDEX IF NOT EXISTS ix_sentiment_aspects ON sentiment USING GIN (aspects);

-- ---------------------------------------------------------------------
-- Collection bookkeeping
-- ---------------------------------------------------------------------
-- One row per resumable unit of work. page_token is the YouTube
-- nextPageToken to resume from; meta holds mode flags (incremental, order...).
CREATE TABLE IF NOT EXISTS collection_progress (
    id             BIGSERIAL PRIMARY KEY,
    task_type      TEXT NOT NULL,          -- uploads | search | comments | catalog
    task_key       TEXT NOT NULL,          -- brand slug, 'slug|query', video_id ...
    brand_id       INT REFERENCES brands(id) ON DELETE CASCADE,
    status         TEXT NOT NULL DEFAULT 'pending',   -- pending | in_progress | done | error
    page_token     TEXT,
    pages_fetched  INT NOT NULL DEFAULT 0,
    items_fetched  BIGINT NOT NULL DEFAULT 0,
    attempts       INT NOT NULL DEFAULT 0,
    last_error     TEXT,
    meta           JSONB NOT NULL DEFAULT '{}',
    last_run_at    TIMESTAMPTZ,
    completed_at   TIMESTAMPTZ,
    next_run_after TIMESTAMPTZ,
    UNIQUE (task_type, task_key)
);
CREATE INDEX IF NOT EXISTS ix_progress_status ON collection_progress (task_type, status, next_run_after);

-- Daily quota usage per API key (key stored only as a sha256 prefix).
-- YouTube quota days follow America/Los_Angeles midnight.
CREATE TABLE IF NOT EXISTS api_quota_usage (
    key_id      TEXT NOT NULL,
    usage_date  DATE NOT NULL,
    units_used  INT NOT NULL DEFAULT 0,
    requests    INT NOT NULL DEFAULT 0,
    exhausted   BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (key_id, usage_date)
);

CREATE TABLE IF NOT EXISTS run_log (
    id          BIGSERIAL PRIMARY KEY,
    job         TEXT NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    status      TEXT NOT NULL DEFAULT 'running',  -- running | ok | partial | failed
    stats       JSONB NOT NULL DEFAULT '{}',
    error       TEXT
);

-- Hand labels for evaluation / fine-tuning.
CREATE TABLE IF NOT EXISTS labels (
    comment_id  TEXT PRIMARY KEY REFERENCES comments(comment_id) ON DELETE CASCADE,
    label       TEXT NOT NULL CHECK (label IN ('positive', 'neutral', 'negative')),
    split       TEXT NOT NULL CHECK (split IN ('train', 'test')),
    labeler     TEXT,
    labeled_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------
-- Pre-aggregated summaries (refreshed after every pipeline run).
-- The website only reads these, never counts raw comments.
-- ---------------------------------------------------------------------
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_item_summary AS
SELECT c.brand_id,
       c.product_id,
       count(*)                                        AS total_comments,
       count(s.comment_id)                             AS scored_comments,
       count(*) FILTER (WHERE s.label = 'positive')    AS positive,
       count(*) FILTER (WHERE s.label = 'neutral')     AS neutral,
       count(*) FILTER (WHERE s.label = 'negative')    AS negative,
       avg(s.score)::REAL                              AS avg_score,
       count(*) FILTER (WHERE c.language = 'english')    AS lang_english,
       count(*) FILTER (WHERE c.language = 'urdu')       AS lang_urdu,
       count(*) FILTER (WHERE c.language = 'roman_urdu') AS lang_roman_urdu,
       count(*) FILTER (WHERE c.language = 'mixed')      AS lang_mixed,
       count(*) FILTER (WHERE c.is_reply)              AS replies,
       count(DISTINCT c.video_id)                      AS video_count,
       min(c.published_at)                             AS first_comment_at,
       max(c.published_at)                             AS last_comment_at
FROM comments c
LEFT JOIN sentiment s ON s.comment_id = c.comment_id
WHERE NOT c.is_spam AND c.product_id IS NOT NULL
GROUP BY c.brand_id, c.product_id;
CREATE UNIQUE INDEX IF NOT EXISTS ux_mv_item_summary      ON mv_item_summary (product_id);
CREATE INDEX        IF NOT EXISTS ix_mv_item_summary_brand ON mv_item_summary (brand_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS mv_brand_summary AS
SELECT c.brand_id,
       count(*)                                        AS total_comments,
       count(s.comment_id)                             AS scored_comments,
       count(*) FILTER (WHERE s.label = 'positive')    AS positive,
       count(*) FILTER (WHERE s.label = 'neutral')     AS neutral,
       count(*) FILTER (WHERE s.label = 'negative')    AS negative,
       avg(s.score)::REAL                              AS avg_score,
       count(*) FILTER (WHERE c.language = 'english')    AS lang_english,
       count(*) FILTER (WHERE c.language = 'urdu')       AS lang_urdu,
       count(*) FILTER (WHERE c.language = 'roman_urdu') AS lang_roman_urdu,
       count(*) FILTER (WHERE c.language = 'mixed')      AS lang_mixed,
       count(*) FILTER (WHERE c.is_reply)              AS replies,
       count(DISTINCT c.video_id)                      AS video_count,
       min(c.published_at)                             AS first_comment_at,
       max(c.published_at)                             AS last_comment_at
FROM comments c
LEFT JOIN sentiment s ON s.comment_id = c.comment_id
WHERE NOT c.is_spam
GROUP BY c.brand_id;
CREATE UNIQUE INDEX IF NOT EXISTS ux_mv_brand_summary ON mv_brand_summary (brand_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS mv_item_monthly AS
SELECT c.brand_id,
       c.product_id,
       date_trunc('month', c.published_at)::DATE       AS month,
       count(*)                                        AS total_comments,
       count(*) FILTER (WHERE s.label = 'positive')    AS positive,
       count(*) FILTER (WHERE s.label = 'neutral')     AS neutral,
       count(*) FILTER (WHERE s.label = 'negative')    AS negative,
       avg(s.score)::REAL                              AS avg_score
FROM comments c
LEFT JOIN sentiment s ON s.comment_id = c.comment_id
WHERE NOT c.is_spam AND c.product_id IS NOT NULL AND c.published_at IS NOT NULL
GROUP BY c.brand_id, c.product_id, date_trunc('month', c.published_at)::DATE;
CREATE UNIQUE INDEX IF NOT EXISTS ux_mv_item_monthly ON mv_item_monthly (product_id, month);

CREATE MATERIALIZED VIEW IF NOT EXISTS mv_brand_monthly AS
SELECT c.brand_id,
       date_trunc('month', c.published_at)::DATE       AS month,
       count(*)                                        AS total_comments,
       count(*) FILTER (WHERE s.label = 'positive')    AS positive,
       count(*) FILTER (WHERE s.label = 'neutral')     AS neutral,
       count(*) FILTER (WHERE s.label = 'negative')    AS negative,
       avg(s.score)::REAL                              AS avg_score
FROM comments c
LEFT JOIN sentiment s ON s.comment_id = c.comment_id
WHERE NOT c.is_spam AND c.published_at IS NOT NULL
GROUP BY c.brand_id, date_trunc('month', c.published_at)::DATE;
CREATE UNIQUE INDEX IF NOT EXISTS ux_mv_brand_monthly ON mv_brand_monthly (brand_id, month);

CREATE MATERIALIZED VIEW IF NOT EXISTS mv_item_aspects AS
SELECT c.brand_id,
       c.product_id,
       a.aspect,
       count(*)                                        AS total,
       count(*) FILTER (WHERE s.label = 'positive')    AS positive,
       count(*) FILTER (WHERE s.label = 'neutral')     AS neutral,
       count(*) FILTER (WHERE s.label = 'negative')    AS negative
FROM comments c
JOIN sentiment s ON s.comment_id = c.comment_id
CROSS JOIN LATERAL unnest(s.aspects) AS a(aspect)
WHERE NOT c.is_spam AND c.product_id IS NOT NULL
GROUP BY c.brand_id, c.product_id, a.aspect;
CREATE UNIQUE INDEX IF NOT EXISTS ux_mv_item_aspects ON mv_item_aspects (product_id, aspect);

CREATE MATERIALIZED VIEW IF NOT EXISTS mv_brand_aspects AS
SELECT c.brand_id,
       a.aspect,
       count(*)                                        AS total,
       count(*) FILTER (WHERE s.label = 'positive')    AS positive,
       count(*) FILTER (WHERE s.label = 'neutral')     AS neutral,
       count(*) FILTER (WHERE s.label = 'negative')    AS negative
FROM comments c
JOIN sentiment s ON s.comment_id = c.comment_id
CROSS JOIN LATERAL unnest(s.aspects) AS a(aspect)
WHERE NOT c.is_spam
GROUP BY c.brand_id, a.aspect;
CREATE UNIQUE INDEX IF NOT EXISTS ux_mv_brand_aspects ON mv_brand_aspects (brand_id, aspect);

-- ---------------------------------------------------------------------
-- Flat dataset view (one row per comment, exactly the export columns)
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_comment_dataset AS
SELECT b.name                                            AS brand,
       b.slug                                            AS brand_slug,
       coalesce(p.name, 'General / Other')               AS item,
       coalesce(p.category, v.item_category, 'other')    AS item_category,
       coalesce(p.price_pkr, v.extracted_price_pkr)      AS price,
       CASE
           WHEN p.price_pkr IS NOT NULL THEN p.url
           WHEN v.extracted_price_pkr IS NOT NULL
               THEN 'https://www.youtube.com/watch?v=' || v.video_id || ' (video title/description)'
       END                                               AS price_source,
       v.match_confidence,
       v.video_id,
       v.title                                           AS video_title,
       v.channel_name,
       v.published_at                                    AS video_published_at,
       v.view_count,
       c.comment_id,
       c.comment_text,
       c.author,
       c.like_count,
       c.published_at,
       c.is_reply,
       c.language,
       s.label                                           AS sentiment,
       s.score                                           AS sentiment_score,
       s.confidence                                      AS sentiment_confidence,
       array_to_string(s.aspects, '|')                   AS aspects
FROM comments c
JOIN videos v   ON v.video_id = c.video_id
JOIN brands b   ON b.id = c.brand_id
LEFT JOIN products p  ON p.id = c.product_id
LEFT JOIN sentiment s ON s.comment_id = c.comment_id
WHERE NOT c.is_spam;

-- ---------------------------------------------------------------------
-- Ad publisher: Cloudflare R2 video -> YouTube channel
-- ---------------------------------------------------------------------
-- The one YouTube channel the publisher uploads to. The refresh token is
-- stored encrypted (Fernet, key derived from PUBLISHER_SECRET_KEY).
CREATE TABLE IF NOT EXISTS publisher_youtube_account (
    id                 SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    channel_id         TEXT NOT NULL,
    channel_title      TEXT,
    channel_thumbnail  TEXT,
    channel_custom_url TEXT,
    refresh_token_enc  TEXT NOT NULL,
    scopes             TEXT,
    needs_reauth       BOOLEAN NOT NULL DEFAULT FALSE,
    connected_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One-time OAuth "state" values (CSRF protection for the Google redirect).
CREATE TABLE IF NOT EXISTS publisher_oauth_states (
    state       TEXT PRIMARY KEY,
    expires_at  TIMESTAMPTZ NOT NULL
);

-- Upload queue and history. The video comes either from the admin's computer
-- (source 'local': the browser sends it to the server in chunks, status
-- 'receiving', then it is queued) or from Cloudflare R2 (source 'r2', optional).
-- A runner thread claims queued rows, sends the file to YouTube in chunks and
-- checkpoints bytes_sent.
CREATE TABLE IF NOT EXISTS ad_uploads (
    id                       BIGSERIAL PRIMARY KEY,
    source                   TEXT NOT NULL DEFAULT 'local' CHECK (source IN ('local', 'r2')),
    file_name                TEXT,              -- original file name (local) or object key (r2)
    received_bytes           BIGINT NOT NULL DEFAULT 0,   -- local only: bytes the server has so far
    r2_key                   TEXT,
    r2_etag                  TEXT,
    size_bytes               BIGINT NOT NULL CHECK (size_bytes > 0),
    content_type             TEXT NOT NULL,
    title                    TEXT NOT NULL,
    description              TEXT NOT NULL DEFAULT '',
    tags                     TEXT[] NOT NULL DEFAULT '{}',
    category_id              TEXT NOT NULL DEFAULT '22',
    privacy_status           TEXT NOT NULL DEFAULT 'private'
                             CHECK (privacy_status IN ('private', 'unlisted', 'public')),
    publish_at               TIMESTAMPTZ,
    made_for_kids            BOOLEAN NOT NULL DEFAULT FALSE,
    contains_synthetic_media BOOLEAN NOT NULL DEFAULT FALSE,
    notify_subscribers       BOOLEAN NOT NULL DEFAULT TRUE,
    status                   TEXT NOT NULL DEFAULT 'queued'
                             CHECK (status IN ('receiving', 'queued', 'uploading', 'done', 'failed', 'cancelled')),
    bytes_sent               BIGINT NOT NULL DEFAULT 0,
    upload_url_enc           TEXT,              -- encrypted YouTube resumable-session URI
    attempts                 INT NOT NULL DEFAULT 0,
    cancel_requested         BOOLEAN NOT NULL DEFAULT FALSE,
    youtube_video_id         TEXT,
    channel_id               TEXT,
    error                    TEXT,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at               TIMESTAMPTZ,
    heartbeat_at             TIMESTAMPTZ,
    finished_at              TIMESTAMPTZ
);
-- Upgrade a table created by the first (R2-only) version of the publisher. No-ops on a fresh database.
ALTER TABLE ad_uploads ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'r2'
    CHECK (source IN ('local', 'r2'));
ALTER TABLE ad_uploads ALTER COLUMN source SET DEFAULT 'local';
ALTER TABLE ad_uploads ADD COLUMN IF NOT EXISTS file_name TEXT;
ALTER TABLE ad_uploads ADD COLUMN IF NOT EXISTS received_bytes BIGINT NOT NULL DEFAULT 0;
ALTER TABLE ad_uploads ALTER COLUMN r2_key DROP NOT NULL;
ALTER TABLE ad_uploads ALTER COLUMN r2_etag DROP NOT NULL;
ALTER TABLE ad_uploads DROP CONSTRAINT IF EXISTS ad_uploads_status_check;
ALTER TABLE ad_uploads ADD CONSTRAINT ad_uploads_status_check
    CHECK (status IN ('receiving', 'queued', 'uploading', 'done', 'failed', 'cancelled'));

CREATE INDEX IF NOT EXISTS ix_ad_uploads_created ON ad_uploads (created_at DESC);
CREATE INDEX IF NOT EXISTS ix_ad_uploads_key     ON ad_uploads (r2_key, created_at DESC);
-- The same file can never be in the queue twice at once.
CREATE UNIQUE INDEX IF NOT EXISTS ux_ad_uploads_active ON ad_uploads (r2_key)
    WHERE status IN ('queued', 'uploading');
