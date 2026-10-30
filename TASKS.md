# TASKS.md — Active Implementation Checklist

Tracks the strictly ordered sequence of phases. Work through one phase item at a time and run verification before checking it off.

---

## Current Phase
**Phase 2 — Backend core & Neon DB:** FastAPI service, Neon Postgres + `pgvector` schema, idempotent GitHub REST fetcher, and OpenRouter extraction with verbatim **Evidence Span** verification.

---

## Phases
- [x] **Phase 1:** Frontend landing page (`/`), interactive workspace (`/app`), domain docs, and ADRs `0001`–`0005`.
  - _Verification:_ `cd frontend; npm run lint; npm run build` passed (commit `2b9a730`).
- [ ] **Phase 2.1:** Scaffold `backend/` with `uv`, FastAPI health endpoint (`GET /health`), config loader (fails loud on missing env), and `.env.example`.
  - _Verification:_ `cd backend; uv run pytest` passes health and missing-env tests.
- [ ] **Phase 2.2:** Add Neon Postgres + `pgvector` schema (`cards`, `sources`, `source_messages`, `facts` with `embedding`, `killed_by_fact_id`, `conflict_group_id`, `evidence_verified`).
  - _Verification:_ Apply migration against `DATABASE_URL` and confirm tables exist with `vector` extension enabled.
- [ ] **Phase 2.3:** Implement idempotent GitHub REST fetcher (`source_url` + message ID deduplication) and raw text **Source** ingest endpoint.
  - _Verification:_ `cd backend; uv run pytest` verifies URL parsing, comment deduplication on re-import, and raw **Source** persistence.
- [ ] **Phase 2.4:** Implement OpenRouter extraction client (DeepSeek Flash default) and verbatim **Evidence Span** offset verifier (`unverified` flag on non-match).
  - _Verification:_ `cd backend; uv run pytest` verifies exact offset matching and `unverified` fallback on hallucinated quotes.
- [ ] **Phase 3:** Add **Judgment** engine (`kill` / `confirm` / `conflict` / `unrelated`) using `pgvector` lookup and wire `/app` to real API endpoints.
- [ ] **Phase 4:** Build `eval/` harness on real public GitHub threads (20 first, then 100), hand-label live/dead/conflict, and compare cheap vs. frontier vs. Recall.
- [ ] **Phase 5:** Ship read-only agent API (`GET /cards/{id}/live` + optional MCP tool) and publish real eval numbers on `/`.
