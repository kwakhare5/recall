-- Additive Wave 4 migration: ingest_runs cost and timing ledger.
-- Strictly additive; stores token counts, model names, durations, and optional
-- estimated USD cost only (never raw prompts, bodies, headers, or secrets).

CREATE TABLE IF NOT EXISTS ingest_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    card_id uuid NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    source_id uuid REFERENCES sources(id) ON DELETE SET NULL,
    models text[] NOT NULL DEFAULT '{}'::text[],
    prompt_tokens integer NOT NULL DEFAULT 0,
    completion_tokens integer NOT NULL DEFAULT 0,
    estimated_usd numeric(12, 6),
    duration_ms integer NOT NULL DEFAULT 0,
    facts_extracted integer NOT NULL DEFAULT 0,
    facts_verified integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ingest_runs_card_id_created_idx
    ON ingest_runs (card_id, created_at DESC);
