# 01: Gemini embeddings and Card-scoped candidate lookup

**What to build:** Add a Gemini embedding client (`gemini-embedding-001`, configurable `EMBEDDING_DIM`) and a `pgvector` similarity lookup that finds up to 5 related `live` or `conflict` **Facts** in the same **Card** (across all **Lanes**, cosine similarity >= `0.35`, skipping `dead` **Facts**). Also add optional `JUDGMENT_MODEL` to runtime config falling back to `EXTRACTION_MODEL`.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] `load_settings()` reads optional `JUDGMENT_MODEL` (falls back to `EXTRACTION_MODEL` when unset).
- [x] Embedding client calls Gemini `embedContent` with `outputDimensionality = embedding_dim` and returns a validated float vector of the exact configured length.
- [x] Candidate lookup queries `pgvector` cosine similarity restricted to `card_id = %s` and `status IN ('live', 'conflict')` and `embedding IS NOT NULL`, ignoring `lane` labels, capped at top `5` with similarity >= `0.35`.
- [x] Tests verify scoping (same **Card**, excludes `dead`, includes different **Lane** labels, filters below threshold) against live Postgres inside a rolled-back transaction, plus embedding client shape/error handling via `httpx.MockTransport`.
