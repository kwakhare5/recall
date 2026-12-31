# TASKS.md — Project Phases & Checklist

The whole project broken into 5 ordered phases. Work through one phase at a time and verify each item before checking it off.

---

## Current Phase
**v2 Hardening (`feat/recall-v2-hardening`, local only)** — Waves 1–2 (`01`–`07`), `code-review` fixes, migration `0003` (Option A rolled-back test), Ticket `10` (GitHub authority/`ETag`/edit helper), and real Neon race test done. Remaining: `prune-tests`, Eval v2 upgrade, Tickets `11`–`12` (zero LLM quota), quota-gated `08`/`13`, then Wave 4 follow-up spec.

---

## Phase 1 — Frontend & docs *(done)*
- [x] Landing page (`/`), interactive workspace (`/app` with mock data), `GLOSSARY.md`, `DESIGN.md`, and ADRs `0001`–`0005`.
  - _Verification:_ `cd frontend; npm run lint; npm run build` passed (commit `2b9a730`).

## Phase 2 — Backend core & Neon DB *(done)*
- [x] **2.1 Scaffold:** `backend/` with `uv`, config loader (fails loud on missing env), `GET /health`, and `pytest`.
- [x] **2.2 Database:** Neon Postgres + `pgvector` schema (`cards`, `sources`, `source_messages`, `facts` with `vector(1536)`) and numbered SQL migration runner.
- [x] **2.3 Ingest:** Idempotent GitHub REST fetcher (`source_url` + `external_message_id` dedup) and raw text **Source** ingest.
- [x] **2.4 Extract & verify:** Groq extraction client (env-only `EXTRACTION_MODEL`, no hardcoded default) and verbatim **Evidence Span** offset verifier (`source_message.body`, `unverified` on miss).
  - _Verification:_ `cd backend; uv run pytest -v` → `16 passed, 1 warning in 8.76s` (live Neon Postgres + `pgvector` verified).

## Phase 3 — Judgment engine & frontend wiring *(done)*
- [x] **3.1 Embeddings & lookup:** Gemini embeddings (`gemini-embedding-001`, `1536` dims) + `pgvector` nearest-neighbor search scoped to the same **Card**.
- [x] **3.2 Judgment:** `kill` / `confirm` / `conflict` / `unrelated` rules (never guess; unsure → **Conflict** showing both).
- [x] **3.3 Wire API & UI:** `GET /cards`, `POST /cards`, `GET /cards/{id}`, `POST /cards/{id}/ingest`, `POST /cards/{id}/commit`, `POST /conflicts/{group_id}/resolve` connected to `/app` (replacing mock data).
  - _Verification:_ `cd backend; uv run pytest -v` → `31 passed, 1 warning in 20.26s`; `cd frontend; npm run lint; npm run build` passed.

## Phase 4 — Public GitHub eval (proof) *(in progress)*
- [x] **4.1 Pilot set (verified):** Collected 20 real public GitHub issue/PR threads (`eval/data/threads/`), fixed all 19 quote formatting mismatches, and verified **20/20** answer keys (`355/355` = `100%` verbatim-verified, `0` validation errors, commit `9b59af7`).
- [x] **4.1b Review spot-check:** Pilot set verified (`20 verified, 0 draft, 0 invalid`).
- [x] **4.2 Full set & held-out split:** Expanded to **36 frozen threads**, fixed all `11` draft quote mismatches, and verified **36/36** answer keys (`423/423` verbatim quotes, `0` validation errors).
- [x] **4.3 Benchmark:** Completed **36-thread baseline (`cheap` vs. `Recall`, `gemini-3.5-flash-lite`, zero tuning)**. On **34 matched threads** (semantic; `2` Recall threads returned invalid JSON): `cheap` `36/375 (10%)` live kept / `1/375 (0%)` wrong kills / `55/55 (100%)` unverified quotes; `Recall` **`230/375 (61%)` live kept / `9/375 (2%)` wrong kills / `33/456 (7%)` unverified quotes**.

## Phase 6 — v2 Hardening, Eval v2 & Accuracy *(in progress on `feat/recall-v2-hardening`)*
- [x] **Waves 1–2 (Tickets `01`–`07` + `code-review` fixes):** correctness, `409` guards, inline proof offsets & GitHub deep-links, full lineage SVG arrowheads, replacement-chain timeline, eval parity + Hungarian matcher, workflow split, keep-alive HTTP, gzip/`ETag`, bulk `UNNEST` + `pgvector` HNSW guard, server-filled `author`/`date`, cache-first embeds, batched judge.
- [x] **Ticket `09` (Option A) & `10`:** `0003_accuracy_and_cache.sql` verified rolled-back on Neon, persistent DB cache helpers, GitHub `/pulls/{n}`/`ETag`/`304`/`content_hash`/edit helper, and real 2-connection Neon race test.
- [ ] **Targeted `prune-tests`:** replace the 5 `_FakeCursor` tests in `backend/tests/test_api_ingest_commit.py` and SQL-text assertions with real rolled-back Neon tests.
- [ ] **Eval v2 dataset (zero LLM):** fetch 20–25 reversal/conflict-heavy PR/long threads + 5–8 multi-thread **Card** cases as `draft` (target `held_out`: ≥40 dead facts, ≥15 conflict groups).
- [ ] **Tickets `11`–`12` code (zero LLM):** wire `0003` columns, `confirm` provenance, `facts_audit`, ADR 0006 `embedding_model` lock, and flag-gated prompt/retrieval levers (`existing_lanes`, sliding window, diff context, quote repair, `ENABLE_HYBRID_RRF`, `FRONTIER_MODEL`).
- [ ] **Apply `0003` live + Tickets `08` & `13` (quota-gated):** clean `train` baseline, `held_out` + frontier ceiling, multi-target `fact_kills` gate, update `/` table.
- [ ] **Wave 4 follow-up spec:** API auth, rate limits, signed proposal tokens, `GET /search`, undo/edit/manual-kill UI, TanStack Query + URL sync, SSE progress, `Server-Timing`/cost ledger.
