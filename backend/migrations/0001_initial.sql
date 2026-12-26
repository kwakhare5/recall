CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS cards (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    subtitle text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS sources (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    card_id uuid NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('github_pr', 'github_issue', 'call_note', 'slack', 'email')),
    title text NOT NULL,
    author text NOT NULL,
    date date NOT NULL,
    url text,
    body text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS sources_card_id_url_uidx
    ON sources (card_id, url)
    WHERE url IS NOT NULL;

CREATE TABLE IF NOT EXISTS source_messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id uuid NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    external_message_id text NOT NULL,
    author text NOT NULL,
    posted_at timestamptz NOT NULL,
    body text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_id, external_message_id)
);

CREATE TABLE IF NOT EXISTS facts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    card_id uuid NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    source_id uuid NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    source_message_id uuid NOT NULL REFERENCES source_messages(id) ON DELETE CASCADE,
    claim text NOT NULL,
    lane text NOT NULL,
    author text NOT NULL,
    date date NOT NULL,
    status text NOT NULL CHECK (status IN ('live', 'dead', 'conflict')),
    evidence_quote text NOT NULL,
    evidence_start integer,
    evidence_end integer,
    evidence_verified boolean NOT NULL,
    replaces_fact_id uuid REFERENCES facts(id),
    killed_by_fact_id uuid REFERENCES facts(id),
    killed_at timestamptz,
    resolved_by text CHECK (resolved_by IS NULL OR resolved_by IN ('ai', 'human')),
    conflict_group_id uuid,
    embedding vector(1536),
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT facts_evidence_offsets_check CHECK (
        (evidence_verified = false AND evidence_start IS NULL AND evidence_end IS NULL)
        OR (
            evidence_verified = true
            AND evidence_start IS NOT NULL
            AND evidence_end IS NOT NULL
            AND evidence_start >= 0
            AND evidence_end >= evidence_start
        )
    )
);
