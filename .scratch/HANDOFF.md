# Handoff — Recall

## Current state (2026-12-31)
- Active local branch: **`feat/recall-v2-hardening`** (unmerged to `main` `88e0e16`; **not** pushed or deployed).
- Branches cleaned: deleted 7 merged local branches (`feat/sas-01`–`06`, `feat/speed-accuracy-slim`). Only `main` and `feat/recall-v2-hardening` remain.
- Live Neon Postgres: **migrations `0001`, `0002`, and `0003_accuracy_and_cache.sql` are all already applied live** (`2026-12-31 07:24 UTC`), with `0` cards, `0` sources, and `0` facts (no backfill needed).
- Docs synced: `GLOSSARY.md` (`Dead` covers human retractions), `AGENTS.md`, `ARCHITECTURE.md`, `TASKS.md`, `JOURNAL.md`, `backend/.env.example`.

## Completed on `feat/recall-v2-hardening`
- **Waves 1–2 (`01`–`07` + review fixes `a99fb05`):** correctness, `409` guards, proof offsets/deep-links, lineage arrowheads, timeline chains, eval parity + Hungarian matcher, workflow split, keep-alive HTTP, gzip/`ETag`, bulk `UNNEST` + HNSW guard, parallel extract, batched judge.
- **Ticket `09` & `10` (`96f1a21`):** `0003_accuracy_and_cache.sql` (live on Neon), DB embedding cache helpers, GitHub `/pulls/{n}`/`ETag`/`304`/`content_hash`/edit helper, 2-connection Neon race test.
- **Part A (zero LLM quota):**
  - `2b8e3c5`: pruned 5 `_FakeCursor` tests in `backend/tests/test_api_ingest_commit.py` to rolled-back Neon Postgres.
  - `e2534cb`: fetched Eval v2 zero-LLM drafts (`eval/data/v2/` — 24 threads: 16 PRs / 8 issues, 13 merged PRs, 738 diff-hunk msgs, 52–91 msgs/thread, median 82) + 7 multi-thread **Card** cases in `eval/data/v2/cards.json`.
  - `f83ff3b`: Ticket `11` code (`existing_lanes`, `EXTRACT_CONTEXT_WINDOW=0`, PR `path`/`diff_hunk`/`source_title`, intra-message dedup, `ENABLE_QUOTE_REPAIR=false`).
  - `1f85e4d`: Ticket `12` code (`has_v3_schema`, `0003` columns, `confirm` provenance, `facts_audit`, ADR 0006 model/dim scoping, exact `f.lane = %s`, rich judge context + sibling conflicts, `ENABLE_HYBRID_RRF=false`, `RRF_LANE_BOOST=0.0`, opt-in `FRONTIER_MODEL`).
  - `d2e02dd`: updated `Dead` in `GLOSSARY.md` + fixed 3 legacy fake test cursors for `to_regclass`.
  - **Code-review bug fix commit (latest on branch):** `NULL`-safe ADR 0006 filter in `lookup.py`, batched OR-based `to_tsquery` FTS (`_fts_neighbors_batch`), synced `BATCH_SYSTEM_PROMPT` + standalone `FRONTIER_SYSTEM_PROMPT`, `math.isfinite` confidence clamp (`engine.py` + `commit.py`), 0-new-comment PR metadata refresh (`api/ingest.py`), `AGENTS.md` + `backend/.env.example` drift fixed.

## Remaining work

### A. Ready now (zero LLM quota — needs user go)
1. **Merge & deploy `feat/recall-v2-hardening` → `main`:** keep Wave 3 accuracy flags off (`EXTRACT_CONTEXT_WINDOW=0`, `ENABLE_QUOTE_REPAIR=false`, `ENABLE_HYBRID_RRF=false`, `FRONTIER_MODEL` unset) until `held_out` proof passes.
2. **Minor remaining Ticket `09`–`11` wiring gaps:**
   - Wire `if_none_match`, `since`, and `detect_edited_messages` in `backend/app/api/ingest.py` and `backend/app/ingest/service.py`.
   - Load and pass `prior_messages` on incremental re-imports in `backend/app/ingest/workflow.py`.
   - Use DB `embedding_cache` inside direct `commit_accepted_proposals` (`backend/app/ingest/commit.py`) when `precomputed_embeddings` is omitted.
3. **Wave 4 (drafted, waiting for `"go"`):** `.scratch/wave4-safety-and-polish/spec.md` + Tickets `01`–`06` (shared `RECALL_API_KEY` + Next.js server-side proxy, in-memory rate limit, HMAC-SHA256 `proposalToken`, cross-card `GET /search`, append-only manual kill/edit/undo, SSE `POST /cards/{id}/ingest/stream`, structured JSON logs + `Server-Timing` + migration `0004` `ingest_runs` ledger, `@tanstack/react-query`, `?card=&view=&fact=` URL sync, Playwright E2E).

### B. Blocked on Gemini API quota reset
4. **Label Eval v2 drafts:** draft & verify `facts` for the 24 threads + 7 multi-thread **Card** cases in `eval/data/v2/`.
5. **Ticket `08`:** clean `23/23` `train` baseline + single-lever ablations for Ticket `11`/`12` flags.
6. **Ticket `13`:** `held_out` + `FRONTIER_MODEL` ceiling eval, multi-target `fact_kills` gate, and update `/` landing page eval table.

## Notes
- Wave 4 adds two frontend deps (`@tanstack/react-query`, `@playwright/test`) and additive migration `0004_ingest_runs.sql` (explicit user `"go"` required before building).
- Pre-existing `.scratch/` probe scripts/folders remain untouched.
