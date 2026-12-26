# 04: OpenRouter extraction client and verbatim Evidence Span verifier

**What to build:** An extraction client using OpenRouter (configured via `EXTRACTION_MODEL` with no hardcoded default model slug) that turns newly ingested `source_messages` into atomic candidate **Facts**, paired with a pure-Python **Evidence Span** verifier that checks each quote verbatim against its exact `source_message.body` and flags mismatches as `unverified`.

**Blocked by:** 02 (Neon Postgres + pgvector schema and migration runner), 03 (Idempotent GitHub REST fetcher and raw text ingest)

**Status:** ready-for-agent

- [ ] OpenRouter extraction client requests strict JSON atomic **Facts** (`claim`, `lane`, `author`, `date`, `evidence_quote`, `source_message_id`) from new `source_messages` only.
- [ ] No extraction model name is hardcoded; calling extraction when `EXTRACTION_MODEL` is unset raises a clear configuration error.
- [ ] Verifier searches strictly inside the exact target `source_message.body` (never a concatenated thread) and returns `(start, end, True)` on exact substring match or `(None, None, False)` on any mismatch.
- [ ] Tests cover exact substring offset matching, `unverified` fallback on altered or hallucinated quotes, missing `EXTRACTION_MODEL` error, and OpenRouter JSON parsing using an HTTP boundary fake.
