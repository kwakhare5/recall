ALTER TABLE facts
    ADD COLUMN IF NOT EXISTS killed_reason text;

ALTER TABLE facts
    ADD COLUMN IF NOT EXISTS killed_on_date date;

CREATE INDEX IF NOT EXISTS facts_card_id_status_idx
    ON facts (card_id, status);

CREATE INDEX IF NOT EXISTS facts_conflict_group_id_idx
    ON facts (conflict_group_id)
    WHERE conflict_group_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS source_messages_source_id_idx
    ON source_messages (source_id);

CREATE INDEX IF NOT EXISTS facts_embedding_hnsw_cosine_idx
    ON facts USING hnsw (embedding vector_cosine_ops)
    WHERE embedding IS NOT NULL;
