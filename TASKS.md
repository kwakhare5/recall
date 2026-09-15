# TASKS.md — Active Implementation Checklist

PURPOSE: Tracks the strictly ordered sequence of small, verifiable tasks.
The agent works through one task at a time and runs verification before checking it off.

RULES FOR THE AGENT:
1. Do NOT work on multiple tasks at once.
2. Pick the top unchecked task `[ ]`.
3. Write the code, run tests or feature verification.
4. Only mark `[x]` when verification or tests pass with exit code 0 and pasted output.
5. Ordered tasks only. No dates, week maps, or later backlog buckets.

---

## Current Milestone
**Goal:** Build Phase 2 (`backend/` core): FastAPI service, Neon Postgres + `pgvector` schema, idempotent GitHub REST fetcher, and OpenRouter extraction with verbatim **Evidence Span** verification.

---

## Ordered Tasks
- [ ] **Task 1:** Scaffold `backend/` with `uv`, FastAPI health endpoint (`GET /health`), config loader (fails loud on missing env), and `.env.example`.
  - _Verification:_ `cd backend; uv run pytest` passes health and missing-env tests.
- [ ] **Task 2:** Add Neon Postgres + `pgvector` schema (`cards`, `sources`, `source_messages`, `facts` with `embedding` column and `killed_by_fact_id` / `conflict_group_id` / `evidence_verified` fields).
  - _Verification:_ Apply migration against `DATABASE_URL` and confirm tables exist with `vector` extension enabled.
- [ ] **Task 3:** Implement idempotent GitHub REST fetcher (`source_url` + message ID deduplication) and raw text **Source** ingest endpoint.
  - _Verification:_ `cd backend; uv run pytest` verifies URL parsing, comment deduplication on re-import, and raw **Source** persistence.
- [ ] **Task 4:** Implement OpenRouter extraction client (DeepSeek Flash default) and verbatim **Evidence Span** offset verifier (`unverified` flag on non-match).
  - _Verification:_ `cd backend; uv run pytest` verifies exact offset matching and `unverified` fallback on hallucinated quotes.
