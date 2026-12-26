# 04: Ingest and commit REST API with server-side verification

**What to build:** Expose `POST /cards/{id}/ingest` (persists **Source** + new `source_messages`, extracts atomic **Facts**, verifies **Evidence Spans**, embeds + judges, returns stateless proposals) and `POST /cards/{id}/commit` (re-verifies **Evidence Span** offsets server-side, stores embeddings, and writes accepted **Facts** applying `kill`, `keepBoth`, `conflict`, `confirm`, and `unrelated` rules atomically).

**Blocked by:** 02: Conservative Groq judgment engine, 03: Cards and conflict resolution REST API

**Status:** done

- [x] `POST /cards/{id}/ingest` accepts either raw text or a public GitHub issue/PR URL, returns `404` if card missing, skips already-imported GitHub message IDs, and returns stateless proposals including `sourceId`, `sourceMessageId`, `date`, `evidenceQuote`, `evidenceStart`, `evidenceEnd`, `evidenceVerified`, `judgment`, `targetFactId`, `targetClaim`, `targetDateLabel`, and `reason`.
- [x] `POST /cards/{id}/commit` re-runs `verify_evidence_span` server-side against stored `source_message.body` so forged offsets cannot be committed as verified.
- [x] Commit applies `kill` (`keepBoth = false`) by marking target `dead` (`killed_by_fact_id = new`, `killed_at = now()`, `resolved_by = 'ai'`) and new `live` (`replaces_fact_id = target`).
- [x] Commit applies `kill` (`keepBoth = true`) by leaving both `live` with no `conflict_group_id`.
- [x] Commit applies `conflict` by setting both new and target **Facts** to `status = 'conflict'` with a shared `conflict_group_id` (reusing target's existing group if already in conflict).
- [x] Commit executes inside one Postgres transaction and returns the updated **Card** payload.
- [x] Integration tests cover raw ingest, idempotent GitHub re-ingest, forged-offset re-verification, `kill`, `keepBoth`, `conflict` (new and existing group), `confirm`, and `unrelated`.
