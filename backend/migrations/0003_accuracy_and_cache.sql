-- Additive Wave 3 migration: covering indexes, GitHub authority/edit tracking,
-- hybrid full-text search, ADR 0006 embedding model isolation, confirm provenance,
-- persistent embedding cache, and immutable facts audit log.
-- Intentionally excludes fact_kills until held_out eval proves multi-target kills needed.

CREATE INDEX IF NOT EXISTS facts_card_id_date_created_idx
    ON facts (card_id, date DESC, created_at DESC);

CREATE INDEX IF NOT EXISTS facts_card_id_status_date_created_idx
    ON facts (card_id, status, date DESC, created_at DESC);

CREATE INDEX IF NOT EXISTS facts_card_id_lane_idx
    ON facts (card_id, lane);

CREATE INDEX IF NOT EXISTS sources_card_id_date_created_idx
    ON sources (card_id, date DESC, created_at DESC);

ALTER TABLE source_messages
    ADD COLUMN IF NOT EXISTS html_url text,
    ADD COLUMN IF NOT EXISTS author_association text,
    ADD COLUMN IF NOT EXISTS review_state text,
    ADD COLUMN IF NOT EXISTS diff_context text,
    ADD COLUMN IF NOT EXISTS content_hash text;

ALTER TABLE sources
    ADD COLUMN IF NOT EXISTS external_etag text,
    ADD COLUMN IF NOT EXISTS pr_merged boolean,
    ADD COLUMN IF NOT EXISTS pr_draft boolean,
    ADD COLUMN IF NOT EXISTS merged_by text,
    ADD COLUMN IF NOT EXISTS closed_at timestamptz;

ALTER TABLE facts
    ADD COLUMN IF NOT EXISTS tsv tsvector GENERATED ALWAYS AS (
        to_tsvector('english', coalesce(claim, '') || ' ' || coalesce(evidence_quote, ''))
    ) STORED,
    ADD COLUMN IF NOT EXISTS embedding_model text,
    ADD COLUMN IF NOT EXISTS embedding_dim integer,
    ADD COLUMN IF NOT EXISTS confirms_fact_id uuid REFERENCES facts(id),
    ADD COLUMN IF NOT EXISTS confirmed_count integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS last_confirmed_at timestamptz,
    ADD COLUMN IF NOT EXISTS confidence real;

CREATE INDEX IF NOT EXISTS facts_tsv_gin_idx
    ON facts USING gin (tsv);

CREATE INDEX IF NOT EXISTS facts_card_id_embedding_model_idx
    ON facts (card_id, embedding_model, embedding_dim)
    WHERE embedding IS NOT NULL;

CREATE TABLE IF NOT EXISTS embedding_cache (
    text_hash text NOT NULL,
    model text NOT NULL,
    dim integer NOT NULL,
    embedding vector NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (text_hash, model, dim)
);

CREATE TABLE IF NOT EXISTS facts_audit (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    fact_id uuid NOT NULL REFERENCES facts(id) ON DELETE CASCADE,
    card_id uuid NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    event_type text NOT NULL,
    actor text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS facts_audit_card_id_created_idx
    ON facts_audit (card_id, created_at DESC);

CREATE INDEX IF NOT EXISTS facts_audit_fact_id_created_idx
    ON facts_audit (fact_id, created_at DESC);
