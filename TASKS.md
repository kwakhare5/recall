# TASKS.md — Project Phases & Checklist

The whole project broken into 5 ordered phases. Work through one phase at a time and verify each item before checking it off.

---

## Current Phase
**Waves 1–3 complete on `main` (deployed to Vercel + Render)** — All zero-LLM code, Tickets `09`–`12` hooks, review bug fixes, Eval v2 draft corpus, and obsolete scratch cleanup are done. Only `main` remains. Next: wait for **Gemini API quota reset** (Eval v2 labeling, Tickets `08`/`13`, `/` table update), or say `"go on Wave 4"` to build `.scratch/wave4-safety-and-polish/`.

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

## Phase 6 — v2 Hardening, Eval v2 & Accuracy *(shipped on `main`; quota-gated evals remaining)*
- [x] **Waves 1–2 (Tickets `01`–`07` + `code-review` fixes):** correctness, `409` guards, inline proof offsets & GitHub deep-links, full lineage SVG arrowheads, replacement-chain timeline, eval parity + Hungarian matcher, workflow split, keep-alive HTTP, gzip/`ETag`, bulk `UNNEST` + `pgvector` HNSW guard, server-filled `author`/`date`, cache-first embeds, batched judge.
- [x] **Ticket `09` & `10`:** `0003_accuracy_and_cache.sql` live on Neon, DB embedding cache wired into API + workflow + direct `commit_accepted_proposals`, GitHub `/pulls/{n}`/`ETag`/`304`/`since` conditional GETs, versioned edit snapshots (`:edit:<hash8>` preserving old proof offsets), and real 2-connection Neon race test.
- [x] **Targeted `prune-tests` (`2b8e3c5`):** replaced the 5 `_FakeCursor` tests in `backend/tests/test_api_ingest_commit.py` with real rolled-back Neon Postgres tests.
- [x] **Eval v2 zero-LLM drafts (`e2534cb`) + clutter cleanup:** fetched 24 longer threads (16 PRs / 8 issues) + 7 multi-thread **Card** cases under `eval/data/v2/` (`review_status: "draft"`); removed 20 obsolete `.scratch/` probes and `eval/results/pilot-*` folders (`eval/data/threads/` retained for `cards.json`).
- [x] **Tickets `11`–`12` code + review bug fixes:** wired `existing_lanes`, sliding-window `context_only` (including DB `prior_messages` on incremental re-imports), PR diff context, intra-message dedup, 1-shot quote repair, `0003` columns, `confirm` provenance, `facts_audit`, ADR 0006 `embedding_model`/`embedding_dim` scoping (with `NULL` backward-compat), batched OR-based hybrid RRF (`ENABLE_HYBRID_RRF`), rich judge context + consistent prompts, finite confidence clamp, 0-new-comment PR metadata refresh, and opt-in `FRONTIER_MODEL`.
- [x] **Merged & deployed to `main`:** deleted all 8 merged feature branches; Vercel and Render auto-deploy on `main` (Wave 3 accuracy flags stay OFF until `held_out` proof).
- [ ] **Quota-gated (wait for Gemini API quota reset):** label 24 Eval v2 draft threads + 7 multi-thread **Card** cases; Ticket `08` clean `train` baseline + single-lever ablations; Ticket `13` `held_out` + frontier ceiling, multi-target `fact_kills` gate, and update `/` table.
- [ ] **Wave 4 (drafted, waiting for `"go on Wave 4"`):** `.scratch/wave4-safety-and-polish/spec.md` + Tickets `01`–`06` (shared `RECALL_API_KEY` + Next.js proxy, in-memory rate limit, HMAC `proposalToken`, `GET /search`, append-only manual kill/edit/undo, SSE streaming ingest, `Server-Timing`/JSON logs + migration `0004` `ingest_runs` ledger, TanStack Query + URL sync + Playwright E2E).
